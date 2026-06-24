from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Dict, Iterable, List, Sequence

from enterprise_graphify.rag import expand_query_tokens
from enterprise_graphify.utils import tokenize

SCHEMA = """
CREATE TABLE IF NOT EXISTS chunks (
  id TEXT PRIMARY KEY,
  repo TEXT,
  type TEXT,
  chunk_type TEXT,
  file TEXT,
  start_line INTEGER,
  end_line INTEGER,
  text TEXT NOT NULL,
  tokens TEXT
);
CREATE INDEX IF NOT EXISTS idx_chunks_repo ON chunks(repo);
CREATE INDEX IF NOT EXISTS idx_chunks_file ON chunks(file);
"""


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA temp_store=MEMORY")
    return conn


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table','virtual table') AND name=? LIMIT 1",
        (table_name,),
    ).fetchone()
    return row is not None


def _table_row_count(conn: sqlite3.Connection, table_name: str) -> int:
    if not _table_exists(conn, table_name):
        return 0
    try:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0])
    except sqlite3.OperationalError:
        return 0


def _has_fts(conn: sqlite3.Connection) -> bool:
    try:
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(id UNINDEXED, text)")
        return True
    except sqlite3.OperationalError:
        return False


def _ensure_metadata_for_existing_db(conn: sqlite3.Connection) -> bool:
    """Return whether FTS should be used, and make old DBs readable.

    v3 introduced a metadata table. If the user has an older SQLite index or a
    half-created DB, impact analysis should not crash with `no such table:
    metadata`. It should either use the existing FTS table or fall back to the
    normal chunks table.
    """
    if not _table_exists(conn, "chunks"):
        raise RuntimeError(
            "Invalid or empty index database: missing table 'chunks'. "
            "Delete out/enterprise.index.sqlite and rebuild it using: "
            "python cli.py index-build --chunks out/enterprise.graph.chunks.jsonl --db out/enterprise.index.sqlite"
        )

    conn.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT)")

    metadata_row = conn.execute("SELECT value FROM metadata WHERE key='fts_enabled'").fetchone()
    if metadata_row is not None:
        return metadata_row[0] == "true"

    # Older DB compatibility: only enable FTS if an FTS table already exists
    # and has rows. Do not create a brand-new empty FTS table here; that would
    # return zero search results even though chunks exist.
    fts_enabled = _table_exists(conn, "chunks_fts") and _table_row_count(conn, "chunks_fts") > 0
    conn.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('fts_enabled', ?)", ("true" if fts_enabled else "false",))
    conn.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('chunk_count', ?)", (str(_table_row_count(conn, "chunks")),))
    conn.commit()
    return fts_enabled


def init_db(db_path: Path, reset: bool = False) -> sqlite3.Connection:
    conn = _connect(db_path)
    if reset:
        conn.executescript(
            """
            DROP TABLE IF EXISTS chunks_fts;
            DROP TABLE IF EXISTS chunks;
            DROP TABLE IF EXISTS metadata;
            """
        )
    conn.executescript(SCHEMA)
    fts_enabled = _has_fts(conn)
    conn.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('fts_enabled', ?)", ("true" if fts_enabled else "false",))
    conn.commit()
    return conn


def _iter_jsonl(paths: Sequence[Path]) -> Iterable[Dict]:
    for path in paths:
        if not path.exists():
            continue
        with path.open("r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue


def index_chunks(chunk_paths: Sequence[Path], db_path: Path, reset: bool = True, batch_size: int = 1000) -> Dict:
    conn = init_db(db_path, reset=reset)
    fts_enabled = conn.execute("SELECT value FROM metadata WHERE key='fts_enabled'").fetchone()[0] == "true"
    total = 0
    batch = []
    fts_batch = []
    for chunk in _iter_jsonl(chunk_paths):
        text = chunk.get("text") or ""
        if not text:
            continue
        tokens = chunk.get("tokens") or tokenize(text)
        row = (
            chunk.get("id"),
            chunk.get("repo"),
            chunk.get("type"),
            chunk.get("chunk_type"),
            chunk.get("file"),
            chunk.get("start_line"),
            chunk.get("end_line"),
            text,
            " ".join(tokens),
        )
        batch.append(row)
        fts_batch.append((chunk.get("id"), text))
        if len(batch) >= batch_size:
            _flush(conn, batch, fts_batch, fts_enabled)
            total += len(batch)
            batch.clear()
            fts_batch.clear()
    if batch:
        _flush(conn, batch, fts_batch, fts_enabled)
        total += len(batch)
    conn.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('chunk_count', ?)", (str(total),))
    conn.commit()
    conn.close()
    return {"db": str(db_path), "chunks_indexed": total, "fts_enabled": fts_enabled}


def _flush(conn: sqlite3.Connection, batch: List[tuple], fts_batch: List[tuple], fts_enabled: bool) -> None:
    conn.executemany(
        """
        INSERT OR REPLACE INTO chunks(id, repo, type, chunk_type, file, start_line, end_line, text, tokens)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        batch,
    )
    if fts_enabled:
        ids = [(row[0],) for row in fts_batch]
        conn.executemany("DELETE FROM chunks_fts WHERE id = ?", ids)
        conn.executemany("INSERT INTO chunks_fts(id, text) VALUES(?, ?)", fts_batch)
    conn.commit()


def _fts_query(requirement: str) -> str:
    terms = [t for t in expand_query_tokens(requirement) if len(t) >= 2]
    seen = []
    for t in terms:
        if t.isalnum() and t not in seen:
            seen.append(t)
    return " OR ".join(f'{t}*' for t in seen[:80]) or '"__no_match__"'


def get_index_status(db_path: Path) -> Dict:
    """Return safe status for diagnostics and analysis metadata."""
    if not db_path.exists() or db_path.stat().st_size == 0:
        return {"exists": False, "chunk_count": 0, "fts_enabled": False, "source": "missing_index"}
    conn = _connect(db_path)
    try:
        fts_enabled = _ensure_metadata_for_existing_db(conn)
        chunk_count = _table_row_count(conn, "chunks")
        source = "sqlite_fts_index" if fts_enabled else "sqlite_token_index"
        return {"exists": True, "chunk_count": chunk_count, "fts_enabled": fts_enabled, "source": source}
    finally:
        conn.close()


def search_chunks(db_path: Path, requirement: str, top_k: int = 50) -> List[Dict]:
    if not db_path.exists() or db_path.stat().st_size == 0:
        raise RuntimeError(
            f"Index database not found or empty: {db_path}. "
            "Build it first using: python cli.py index-build --chunks out/enterprise.graph.chunks.jsonl --db out/enterprise.index.sqlite"
        )

    conn = _connect(db_path)
    fts_enabled = _ensure_metadata_for_existing_db(conn)

    if fts_enabled:
        try:
            rows = conn.execute(
                """
                SELECT c.*, bm25(chunks_fts) AS score
                FROM chunks_fts
                JOIN chunks c ON c.id = chunks_fts.id
                WHERE chunks_fts MATCH ?
                ORDER BY score ASC
                LIMIT ?
                """,
                (_fts_query(requirement), top_k),
            ).fetchall()
            out = []
            for r in rows:
                chunk = dict(r)
                chunk["rag_score"] = round(abs(float(chunk.pop("score") or 0.0)), 4)
                chunk["matched_terms"] = [t for t in expand_query_tokens(requirement) if t in (chunk.get("tokens") or "").split()]
                out.append(chunk)
            conn.close()
            return out
        except sqlite3.OperationalError:
            # If an older/corrupt FTS table exists, continue safely with token
            # scoring instead of failing the whole impact run.
            pass

    query_terms = set(expand_query_tokens(requirement))
    scored = []
    for row in conn.execute("SELECT * FROM chunks"):
        tokens = set((row["tokens"] or "").split())
        matched = query_terms & tokens
        if not matched:
            continue
        chunk = dict(row)
        chunk["rag_score"] = float(len(matched))
        chunk["matched_terms"] = sorted(matched)
        scored.append(chunk)
    conn.close()
    scored.sort(key=lambda x: x["rag_score"], reverse=True)
    return scored[:top_k]

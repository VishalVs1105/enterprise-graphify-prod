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


def _has_fts(conn: sqlite3.Connection) -> bool:
    try:
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(id UNINDEXED, text)")
        return True
    except sqlite3.OperationalError:
        return False


def init_db(db_path: Path, reset: bool = False) -> sqlite3.Connection:
    conn = _connect(db_path)
    if reset:
        conn.executescript("DROP TABLE IF EXISTS chunks_fts; DROP TABLE IF EXISTS chunks;")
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
        conn.executemany("INSERT INTO chunks_fts(id, text) VALUES(?, ?)", fts_batch)
    conn.commit()


def _fts_query(requirement: str) -> str:
    terms = [t for t in expand_query_tokens(requirement) if len(t) >= 2]
    # FTS5 syntax: term* OR alias*. Prefix matching helps `onboard` find `onboarding`.
    seen = []
    for t in terms:
        if t.isalnum() and t not in seen:
            seen.append(t)
    return " OR ".join(f'{t}*' for t in seen[:80]) or '"__no_match__"'


def search_chunks(db_path: Path, requirement: str, top_k: int = 50) -> List[Dict]:
    conn = _connect(db_path)
    fts_row = conn.execute("SELECT value FROM metadata WHERE key='fts_enabled'").fetchone()
    fts_enabled = bool(fts_row and fts_row[0] == "true")
    if fts_enabled:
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

    # Fallback when SQLite was built without FTS5.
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

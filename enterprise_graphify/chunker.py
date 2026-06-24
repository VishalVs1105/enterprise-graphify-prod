from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from enterprise_graphify.models import Graph, Node
from enterprise_graphify.utils import iter_files, normalize_path, read_text, tokenize

SOURCE_SUFFIXES = [".java", ".ts", ".html", ".scss", ".css", ".sql", ".yml", ".yaml", ".properties", ".xml"]
SKIP_SOURCE_ENDINGS = (".spec.ts", ".test.ts", ".d.ts", ".map")


def node_to_chunk(node: Node) -> Dict:
    text = "\n".join([
        f"Label: {node.label}",
        f"Type: {node.type}",
        f"Repo: {node.repo}",
        f"File: {node.file or ''}",
        f"Start line: {node.start_line or ''}",
        f"End line: {node.end_line or ''}",
        f"Properties: {json.dumps(node.properties, ensure_ascii=False)}",
    ])
    return {
        "id": node.id,
        "chunk_type": "graph_node",
        "node_id": node.id,
        "repo": node.repo,
        "type": node.type,
        "file": node.file,
        "start_line": node.start_line,
        "end_line": node.end_line,
        "text": text,
        "tokens": tokenize(text),
    }


def source_to_chunks(repo_path: Path, repo_name: str, lines_per_chunk: int = 120, overlap: int = 30) -> Iterable[Dict]:
    """Create line-window source chunks for RAG without loading the whole repo in memory."""
    for path in iter_files(repo_path, SOURCE_SUFFIXES):
        if path.name.endswith(SKIP_SOURCE_ENDINGS):
            continue
        rel = normalize_path(repo_path, path)
        try:
            lines = read_text(path).splitlines()
        except OSError:
            continue
        if not lines:
            continue
        step = max(1, lines_per_chunk - overlap)
        for start in range(0, len(lines), step):
            block = lines[start:start + lines_per_chunk]
            if not block:
                continue
            start_line = start + 1
            end_line = start + len(block)
            text = "\n".join([
                f"Repo: {repo_name}",
                f"File: {rel}",
                f"Lines: {start_line}-{end_line}",
                "Code:",
                "\n".join(block),
            ])
            yield {
                "id": f"{repo_name}::{rel}::{start_line}-{end_line}",
                "chunk_type": "source_code",
                "repo": repo_name,
                "type": "SourceCode",
                "file": rel,
                "start_line": start_line,
                "end_line": end_line,
                "text": text,
                "tokens": tokenize(text),
            }
            if end_line >= len(lines):
                break


def build_chunks(graph: Graph, repo_path: Optional[Path] = None, lines_per_chunk: int = 120, overlap: int = 30) -> Iterable[Dict]:
    for node in graph.nodes:
        yield node_to_chunk(node)
    if repo_path is not None:
        yield from source_to_chunks(repo_path, graph.repo, lines_per_chunk=lines_per_chunk, overlap=overlap)


def write_chunks(graph: Graph, out_path: Path, repo_path: Optional[Path] = None, include_source: bool = True, lines_per_chunk: int = 120, overlap: int = 30) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as f:
        for chunk in build_chunks(graph, repo_path if include_source else None, lines_per_chunk, overlap):
            f.write(json.dumps(chunk, ensure_ascii=False) + "\n")


def merge_chunk_files(input_paths: List[Path], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    seen = set()
    with out_path.open("w", encoding="utf-8") as out:
        for path in input_paths:
            if not path.exists():
                continue
            with path.open("r", encoding="utf-8", errors="ignore") as src:
                for line in src:
                    if not line.strip():
                        continue
                    try:
                        chunk = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    chunk_id = chunk.get("id")
                    if chunk_id in seen:
                        continue
                    seen.add(chunk_id)
                    out.write(json.dumps(chunk, ensure_ascii=False) + "\n")

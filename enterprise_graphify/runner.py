from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from enterprise_graphify.chunker import merge_chunk_files, write_chunks
from enterprise_graphify.extractors.angular import AngularExtractor
from enterprise_graphify.extractors.java_spring import JavaSpringExtractor
from enterprise_graphify.impact import analyze_impact
from enterprise_graphify.index_store import get_index_status, search_chunks
from enterprise_graphify.merger import merge_graphs
from enterprise_graphify.models import Graph
from enterprise_graphify.utils import load_json, write_json


def graphify_repo(
    repo_path: Path,
    repo_name: str,
    repo_type: str,
    out_path: Path,
    include_source_chunks: bool = True,
    chunk_lines: int = 120,
) -> Graph:
    repo_path = repo_path.resolve()
    repo_type = repo_type.lower()
    if repo_type in {"spring", "java", "springboot", "spring-boot"}:
        graph = JavaSpringExtractor().extract_repo(repo_path, repo_name)
    elif repo_type in {"angular", "fe", "frontend"}:
        graph = AngularExtractor().extract_repo(repo_path, repo_name)
    else:
        raise ValueError("repo_type must be spring or angular")

    write_json(out_path, graph.model_dump())
    write_chunks(
        graph,
        out_path.with_suffix(".chunks.jsonl"),
        repo_path=repo_path,
        include_source=include_source_chunks,
        lines_per_chunk=chunk_lines,
    )
    return graph


def load_graph(path: Path) -> Graph:
    return Graph(**load_json(path))


def merge_graph_files(paths: List[Path], out_path: Path) -> Graph:
    graphs = [load_graph(p) for p in paths]
    merged = merge_graphs(graphs)
    write_json(out_path, merged.model_dump())

    chunk_inputs = [p.with_suffix(".chunks.jsonl") for p in paths]
    if any(p.exists() for p in chunk_inputs):
        merge_chunk_files(chunk_inputs, out_path.with_suffix(".chunks.jsonl"))
    else:
        write_chunks(merged, out_path.with_suffix(".chunks.jsonl"), include_source=False)
    return merged


def infer_chunk_path(graph_path: Path) -> Optional[Path]:
    p = graph_path.with_suffix(".chunks.jsonl")
    return p if p.exists() else None


def impact_from_graph(
    graph_path: Path,
    requirement: str,
    out_path: Path | None = None,
    chunk_paths: Optional[List[Path]] = None,
    index_db: Optional[Path] = None,
    top_k: int = 40,
    max_depth: int = 3,
) -> dict:
    graph = load_graph(graph_path)
    retrieved = None
    retrieval_source = None
    if index_db:
        retrieved = search_chunks(index_db, requirement, top_k=top_k)
        chunk_paths = []
        retrieval_source = get_index_status(index_db).get("source", "sqlite_index")
    elif chunk_paths is None:
        inferred = infer_chunk_path(graph_path)
        chunk_paths = [inferred] if inferred else []

    impact = analyze_impact(
        graph,
        requirement,
        max_depth=max_depth,
        chunk_paths=chunk_paths,
        top_k=top_k,
        retrieved_chunks=retrieved,
        retrieval_source=retrieval_source,
    )
    if out_path:
        write_json(out_path, impact)
    return impact

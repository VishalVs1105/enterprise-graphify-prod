from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from fastapi import FastAPI
from pydantic import BaseModel

from enterprise_graphify.copilot import build_copilot_pack
from enterprise_graphify.index_store import index_chunks, search_chunks
from enterprise_graphify.jira_client import create_issues_from_impact
from enterprise_graphify.runner import graphify_repo, impact_from_graph, merge_graph_files
from enterprise_graphify.utils import load_json

app = FastAPI(title="Enterprise Graphify API", version="1.0.0")


class GraphifyRequest(BaseModel):
    repo_name: str
    repo_type: str
    path: str
    out: str
    include_source_chunks: bool = True
    chunk_lines: int = 120


class MergeRequest(BaseModel):
    graphs: List[str]
    out: str


class IndexBuildRequest(BaseModel):
    chunks: List[str]
    db: str
    append: bool = False


class IndexSearchRequest(BaseModel):
    db: str
    query: str
    top_k: int = 10


class ImpactRequest(BaseModel):
    graph: str
    requirement: str
    out: Optional[str] = None
    chunks: Optional[List[str]] = None
    index_db: Optional[str] = None
    top_k: int = 60
    max_depth: int = 3


class CopilotPackRequest(BaseModel):
    impact_file: str
    out_dir: str
    graph: Optional[str] = None
    install_in_repo: Optional[str] = None


class JiraCreateRequest(BaseModel):
    impact_file: str
    project_key: Optional[str] = None
    issue_type: Optional[str] = None


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/graphify")
def graphify(req: GraphifyRequest):
    graph = graphify_repo(
        Path(req.path),
        req.repo_name,
        req.repo_type,
        Path(req.out),
        include_source_chunks=req.include_source_chunks,
        chunk_lines=req.chunk_lines,
    )
    return {"nodes": len(graph.nodes), "edges": len(graph.edges), "out": req.out, "chunks": str(Path(req.out).with_suffix(".chunks.jsonl"))}


@app.post("/merge")
def merge(req: MergeRequest):
    graph = merge_graph_files([Path(p) for p in req.graphs], Path(req.out))
    return {"nodes": len(graph.nodes), "edges": len(graph.edges), "out": req.out, "chunks": str(Path(req.out).with_suffix(".chunks.jsonl"))}


@app.post("/index/build")
def build_index(req: IndexBuildRequest):
    return index_chunks([Path(p) for p in req.chunks], Path(req.db), reset=not req.append)


@app.post("/index/search")
def search_index(req: IndexSearchRequest):
    return {"matches": search_chunks(Path(req.db), req.query, top_k=req.top_k)}


@app.post("/impact")
def impact(req: ImpactRequest):
    return impact_from_graph(
        Path(req.graph),
        req.requirement,
        Path(req.out) if req.out else None,
        chunk_paths=[Path(p) for p in req.chunks] if req.chunks else None,
        index_db=Path(req.index_db) if req.index_db else None,
        top_k=req.top_k,
        max_depth=req.max_depth,
    )


@app.post("/copilot/pack")
def copilot_pack(req: CopilotPackRequest):
    impact_data = load_json(Path(req.impact_file))
    return build_copilot_pack(
        impact_data,
        Path(req.out_dir),
        source_graph=Path(req.graph) if req.graph else None,
        install_in_repo=Path(req.install_in_repo) if req.install_in_repo else None,
    )


@app.post("/jira/create")
def jira_create(req: JiraCreateRequest):
    impact_data = load_json(Path(req.impact_file))
    created = create_issues_from_impact(impact_data, req.project_key, req.issue_type)
    return {"created": created}

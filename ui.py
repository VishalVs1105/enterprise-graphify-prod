from __future__ import annotations

from pathlib import Path

import streamlit as st

from enterprise_graphify.copilot import build_copilot_pack
from enterprise_graphify.index_store import index_chunks
from enterprise_graphify.runner import graphify_repo, impact_from_graph, merge_graph_files
from enterprise_graphify.utils import load_json

st.set_page_config(page_title="Enterprise Graphify", layout="wide")
st.title("Enterprise Graphify: Production Java/Angular Impact Analyzer")

with st.sidebar:
    st.header("Actions")
    action = st.radio("Choose", ["Graphify Repo", "Merge Graphs", "Build Index", "Analyze Requirement", "Copilot Pack"])

if action == "Graphify Repo":
    st.subheader("Graphify one repository")
    repo_name = st.text_input("Repo name", "user-service")
    repo_type = st.selectbox("Repo type", ["spring", "angular"])
    repo_path = st.text_input("Local repo path", "/path/to/repo")
    out = st.text_input("Output graph path", f"out/{repo_name}.graph.json")
    include_source_chunks = st.checkbox("Create source-code chunks", value=True)
    chunk_lines = st.number_input("Lines per source chunk", min_value=40, max_value=300, value=120, step=20)
    if st.button("Graphify"):
        graph = graphify_repo(Path(repo_path), repo_name, repo_type, Path(out), include_source_chunks=include_source_chunks, chunk_lines=int(chunk_lines))
        st.success(f"Created {out} and {Path(out).with_suffix('.chunks.jsonl')}")
        st.metric("Nodes", len(graph.nodes))
        st.metric("Edges", len(graph.edges))
        st.json(graph.model_dump())

elif action == "Merge Graphs":
    st.subheader("Merge multiple repo graphs")
    graph_paths = st.text_area("Graph paths, one per line", "out/user-service.graph.json\nout/web-app.graph.json")
    out = st.text_input("Enterprise output", "out/enterprise.graph.json")
    if st.button("Merge"):
        paths = [Path(x.strip()) for x in graph_paths.splitlines() if x.strip()]
        graph = merge_graph_files(paths, Path(out))
        st.success(f"Created {out} and {Path(out).with_suffix('.chunks.jsonl')}")
        st.metric("Nodes", len(graph.nodes))
        st.metric("Edges", len(graph.edges))
        st.json(graph.model_dump())

elif action == "Build Index":
    st.subheader("Build SQLite FTS index for enterprise-scale chunks")
    chunk_paths = st.text_area("Chunk paths, one per line", "out/enterprise.graph.chunks.jsonl")
    db = st.text_input("Index DB", "out/enterprise.index.sqlite")
    append = st.checkbox("Append/update instead of reset", value=False)
    if st.button("Build index"):
        result = index_chunks([Path(x.strip()) for x in chunk_paths.splitlines() if x.strip()], Path(db), reset=not append)
        st.success(f"Indexed {result['chunks_indexed']} chunks")
        st.json(result)

elif action == "Analyze Requirement":
    st.subheader("Requirement impact analysis")
    graph = st.text_input("Enterprise graph", "out/enterprise.graph.json")
    requirement = st.text_area("Requirement", "Add PAN validation during customer onboarding and show error in Angular UI")
    out = st.text_input("Impact output", "out/impact.json")
    index_db = st.text_input("Optional index DB for large repos", "out/enterprise.index.sqlite")
    use_index = st.checkbox("Use SQLite FTS index", value=True)
    max_depth = st.slider("Graph traversal depth", 1, 5, 3)
    top_k = st.slider("Top chunks", 5, 150, 60)
    if st.button("Analyze"):
        impact = impact_from_graph(Path(graph), requirement, Path(out), index_db=Path(index_db) if use_index else None, top_k=top_k, max_depth=max_depth)
        st.success(f"Impacted repos: {', '.join(impact['impacted_repositories'])}")
        st.metric("Chunks", impact["analysis_mode"]["retrieved_chunk_count"])
        st.metric("Jira stories", len(impact["jira_story_drafts"]))
        st.json(impact)

else:
    st.subheader("Generate Copilot-ready context pack")
    impact_file = st.text_input("Impact file", "out/impact.json")
    out_dir = st.text_input("Output dir", "out/copilot-pack")
    install_repo = st.text_input("Optional repo root to install .github instructions", "")
    if st.button("Create pack"):
        impact = load_json(Path(impact_file))
        result = build_copilot_pack(impact, Path(out_dir), install_in_repo=Path(install_repo) if install_repo.strip() else None)
        st.success(f"Created {result['pack_dir']}")
        st.json(result)

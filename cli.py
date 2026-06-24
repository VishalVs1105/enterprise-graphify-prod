from __future__ import annotations

import argparse
from pathlib import Path

from enterprise_graphify.copilot import build_copilot_pack, slugify
from enterprise_graphify.index_store import index_chunks, search_chunks
from enterprise_graphify.jira_client import create_issues_from_impact
from enterprise_graphify.runner import graphify_repo, impact_from_graph, merge_graph_files
from enterprise_graphify.utils import load_json, write_json


def main() -> None:
    parser = argparse.ArgumentParser(description="Enterprise Graphify - production-grade impact graph for Spring Boot + Angular")
    sub = parser.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("graphify", help="Graphify one repo")
    g.add_argument("--repo-name", required=True)
    g.add_argument("--repo-type", required=True, choices=["spring", "angular"])
    g.add_argument("--path", required=True)
    g.add_argument("--out", required=True)
    g.add_argument("--no-source-chunks", action="store_true", help="Only write graph-node chunks, not source-code chunks")
    g.add_argument("--chunk-lines", type=int, default=120, help="Source lines per chunk")

    m = sub.add_parser("merge", help="Merge repo graphs")
    m.add_argument("--graphs", nargs="+", required=True)
    m.add_argument("--out", required=True)

    idx = sub.add_parser("index-build", help="Build SQLite FTS index over .chunks.jsonl files for large repos")
    idx.add_argument("--chunks", nargs="+", required=True)
    idx.add_argument("--db", required=True)
    idx.add_argument("--append", action="store_true", help="Append/update instead of resetting index")

    s = sub.add_parser("index-search", help="Test deterministic retrieval from SQLite chunk index")
    s.add_argument("--db", required=True)
    s.add_argument("--query", required=True)
    s.add_argument("--top-k", type=int, default=10)

    i = sub.add_parser("impact", help="Analyze requirement impact")
    i.add_argument("--graph", required=True)
    i.add_argument("--requirement", required=True)
    i.add_argument("--out")
    i.add_argument("--chunks", nargs="*", help="Optional .chunks.jsonl files. Defaults to graph sibling chunks file.")
    i.add_argument("--index-db", help="SQLite FTS index built using index-build. Recommended for 6 lakh LOC repos.")
    i.add_argument("--top-k", type=int, default=60, help="Top chunks to retrieve")
    i.add_argument("--max-depth", type=int, default=3, help="Graph traversal depth")

    cp = sub.add_parser("copilot-pack", help="Generate Copilot-ready context pack from impact.json")
    cp.add_argument("--impact", required=True)
    cp.add_argument("--out-dir", help="Output folder. Defaults to out/copilot-pack-<requirement slug>")
    cp.add_argument("--graph", help="Optional graph file to copy into the pack")
    cp.add_argument("--install-in-repo", help="Optional repo root to install .github/copilot-instructions.md and prompt file")

    j = sub.add_parser("jira-create", help="Create Jira issues from impact.json")
    j.add_argument("--impact", required=True)
    j.add_argument("--project-key")
    j.add_argument("--issue-type")
    j.add_argument("--out")

    args = parser.parse_args()

    if args.cmd == "graphify":
        graph = graphify_repo(
            Path(args.path),
            args.repo_name,
            args.repo_type,
            Path(args.out),
            include_source_chunks=not args.no_source_chunks,
            chunk_lines=args.chunk_lines,
        )
        print(f"Created graph with {len(graph.nodes)} nodes and {len(graph.edges)} edges: {args.out}")
        print(f"Created chunks: {Path(args.out).with_suffix('.chunks.jsonl')}")

    elif args.cmd == "merge":
        graph = merge_graph_files([Path(p) for p in args.graphs], Path(args.out))
        print(f"Created enterprise graph with {len(graph.nodes)} nodes and {len(graph.edges)} edges: {args.out}")
        print(f"Created enterprise chunks: {Path(args.out).with_suffix('.chunks.jsonl')}")

    elif args.cmd == "index-build":
        result = index_chunks([Path(p) for p in args.chunks], Path(args.db), reset=not args.append)
        print(result)

    elif args.cmd == "index-search":
        rows = search_chunks(Path(args.db), args.query, top_k=args.top_k)
        for row in rows:
            print(f"{row.get('rag_score')} | {row.get('repo')} | {row.get('file')}:{row.get('start_line')}-{row.get('end_line')} | {row.get('matched_terms')}")

    elif args.cmd == "impact":
        out = Path(args.out) if args.out else None
        chunk_paths = [Path(p) for p in args.chunks] if args.chunks else None
        impact = impact_from_graph(
            Path(args.graph),
            args.requirement,
            out,
            chunk_paths=chunk_paths,
            index_db=Path(args.index_db) if args.index_db else None,
            top_k=args.top_k,
            max_depth=args.max_depth,
        )
        print(f"Impacted repos: {', '.join(impact['impacted_repositories'])}")
        print(f"Chunks used: {impact['analysis_mode']['retrieved_chunk_count']}")
        print(f"Reasoning: {impact['analysis_mode']['reasoning_engine']}")
        print(f"Jira story drafts: {len(impact['jira_story_drafts'])}")
        if args.out:
            print(f"Impact report: {args.out}")

    elif args.cmd == "copilot-pack":
        impact = load_json(Path(args.impact))
        out_dir = Path(args.out_dir) if args.out_dir else Path("out") / f"copilot-pack-{slugify(impact.get('requirement', 'requirement'))}"
        result = build_copilot_pack(
            impact,
            out_dir,
            source_graph=Path(args.graph) if args.graph else None,
            install_in_repo=Path(args.install_in_repo) if args.install_in_repo else None,
        )
        print(f"Created Copilot context pack: {result['pack_dir']}")
        print(f"Impacted files: {result['impacted_file_count']}")

    elif args.cmd == "jira-create":
        impact = load_json(Path(args.impact))
        issues = create_issues_from_impact(impact, args.project_key, args.issue_type)
        if args.out:
            write_json(Path(args.out), {"created": issues})
        print(f"Created {len(issues)} Jira issues")


if __name__ == "__main__":
    main()

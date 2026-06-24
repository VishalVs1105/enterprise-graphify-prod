from __future__ import annotations

from collections import defaultdict, deque
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from enterprise_graphify.models import Edge, Graph, Node
from enterprise_graphify.rag import expand_query_tokens, load_chunks, map_chunks_to_nodes, retrieve_chunks
from enterprise_graphify.utils import tokenize

IMPORTANT_TYPES = {
    "RestEndpoint", "FrontendApiCall", "Controller", "Service", "ServiceImplementation",
    "Repository", "Entity", "DTO", "Model", "Mapper", "FeignClient", "FeignEndpoint", "KafkaTopic",
    "AngularComponent", "AngularService", "AngularRoute", "Field", "Method",
}

TYPE_WEIGHTS = {
    "RestEndpoint": 3.0,
    "FrontendApiCall": 3.0,
    "Controller": 2.4,
    "AngularService": 2.4,
    "AngularComponent": 2.2,
    "Service": 2.0,
    "ServiceImplementation": 2.0,
    "DTO": 1.8,
    "Entity": 1.8,
    "Field": 2.5,
    "Repository": 1.3,
    "Mapper": 1.5,
    "Method": 1.6,
}

EDGE_WEIGHTS = {
    "FRONTEND_CALLS_BACKEND_ENDPOINT": 1.0,
    "EXPOSES": 0.95,
    "HANDLED_BY": 0.95,
    "CALLS_METHOD": 0.9,
    "USES": 0.85,
    "USES_DTO": 0.85,
    "MANAGES_ENTITY": 0.75,
    "DECLARES_FIELD": 0.7,
    "DECLARES_METHOD": 0.7,
    "REFERENCES": 0.55,
    "CONTAINS": 0.25,
}

HIGH_VALUE_EVIDENCE_RELATIONS = {
    "FRONTEND_CALLS_BACKEND_ENDPOINT",
    "EXPOSES",
    "HANDLED_BY",
    "CALLS_METHOD",
    "USES",
    "USES_DTO",
    "MANAGES_ENTITY",
    "DECLARES_FIELD",
    "DECLARES_METHOD",
    "REFERENCES",
    "EXTENDS",
    "IMPLEMENTS",
    "CALLS_API",
    "CALLS_MICROSERVICE",
    "CONSUMES_TOPIC",
    "PUBLISHES_TOPIC",
}

NOISY_FIELD_NAMES = {
    "id", "uuid", "guid", "version", "created", "createdat", "createddate", "createdon", "createdby",
    "updated", "updatedat", "updateddate", "updatedon", "updatedby", "modified", "modifiedat", "modifiedby",
    "deleted", "deletedat", "deletedby", "isdeleted", "active", "isactive", "status", "remarks", "comment",
    "comments", "description", "name", "type", "code", "value",
}


def analyze_impact(
    graph: Graph,
    requirement: str,
    max_depth: int = 3,
    chunk_paths: Optional[List[Path]] = None,
    top_k: int = 40,
    retrieved_chunks: Optional[List[Dict]] = None,
    retrieval_source: Optional[str] = None,
) -> Dict:
    query_tokens = set(expand_query_tokens(requirement))
    scored = _score_nodes(graph, query_tokens)

    retrieval_enabled = bool(retrieved_chunks) or bool(chunk_paths)
    if retrieved_chunks is None:
        chunks = load_chunks(chunk_paths or [])
        retrieved_chunks = retrieve_chunks(requirement, chunks, top_k=top_k) if chunks else []
        if retrieval_source is None and chunk_paths:
            retrieval_source = "chunk_files"
    elif retrieval_source is None:
        retrieval_source = "pre_retrieved_index"

    rag_seed_nodes = map_chunks_to_nodes(graph, retrieved_chunks)

    seed_nodes_by_id: Dict[str, Node] = {n.id: n for _, _, n in scored[:40]}
    for node in rag_seed_nodes:
        seed_nodes_by_id[node.id] = node

    seed_nodes = list(seed_nodes_by_id.values())
    impacted_ids, traversal_edges = expand(graph, [n.id for n in seed_nodes], max_depth=max_depth)

    node_by_id = {n.id: n for n in graph.nodes}
    impacted_nodes = [node_by_id[i] for i in impacted_ids if i in node_by_id]
    impacted_nodes = _prioritize_impacted_nodes(impacted_nodes, scored, retrieved_chunks)
    output_nodes = _filter_output_noise(impacted_nodes, query_tokens)
    output_ids = {n.id for n in output_nodes}

    repos = sorted({n.repo for n in output_nodes if n.type != "RepositoryRoot"})
    by_repo = defaultdict(list)
    for n in output_nodes:
        by_repo[n.repo].append(compact_node(n))

    evidence_edges = _collect_evidence_edges(graph, output_ids, traversal_edges)
    evidence_paths = _build_evidence_paths(graph, output_nodes, query_tokens, max_depth=max(4, max_depth + 2))

    stories = generate_jira_story_drafts(requirement, by_repo)
    return {
        "requirement": requirement,
        "impacted_repositories": repos,
        "analysis_mode": {
            "graph_traversal_depth": max_depth,
            "indexed_retrieval_enabled": retrieval_enabled,
            # Kept for backward compatibility with earlier output consumers.
            "rag_enabled": retrieval_enabled,
            "retrieval_source": retrieval_source or ("none" if not retrieval_enabled else "unknown"),
            "reasoning_engine": "deterministic_graph_bm25_copilot_context",
            "retrieved_chunk_count": len(retrieved_chunks),
            "noise_filtering": {
                "repository_root_filtered": True,
                "generic_fields_filtered_unless_requested": True,
                "filtered_node_count": max(0, len(impacted_nodes) - len(output_nodes)),
            },
        },
        "seed_matches": [
            {"score": s, "matched_terms": terms, "node": compact_node(n)} for s, terms, n in scored[:40]
        ],
        "rag_matches": _compact_chunks(retrieved_chunks, query_tokens),
        "impacted_nodes_by_repo": by_repo,
        "evidence_edges": [e.model_dump() for e in evidence_edges[:300]],
        "evidence_paths": evidence_paths[:80],
        "jira_story_drafts": stories,
    }


def _score_nodes(graph: Graph, query_tokens: Set[str]) -> List[Tuple[float, List[str], Node]]:
    scored: List[Tuple[float, List[str], Node]] = []
    for node in graph.nodes:
        text = " ".join([
            node.label or "", node.type or "", node.repo or "", node.file or "",
            " ".join(str(v) for v in node.properties.values()),
        ])
        node_tokens = set(tokenize(text))
        overlap = query_tokens & node_tokens
        if not overlap:
            continue
        score = float(len(overlap))
        score *= TYPE_WEIGHTS.get(node.type, 1.0)
        label_lower = (node.label or "").lower()
        if any(t in label_lower for t in query_tokens):
            score += 1.0
        if node.type in IMPORTANT_TYPES:
            score += 0.5
        scored.append((round(score, 4), sorted(overlap), node))
    scored.sort(key=lambda x: x[0], reverse=True)
    return scored


def expand(graph: Graph, seed_ids: List[str], max_depth: int) -> Tuple[Set[str], List[Edge]]:
    adjacency = defaultdict(list)
    for e in graph.edges:
        adjacency[e.source].append((e.target, e))
        adjacency[e.target].append((e.source, e))

    visited: Set[str] = set(seed_ids)
    evidence: List[Edge] = []
    queue = deque([(sid, 0, 1.0) for sid in seed_ids])

    while queue:
        node_id, depth, path_score = queue.popleft()
        if depth >= max_depth:
            continue
        for next_id, edge in adjacency.get(node_id, []):
            edge_weight = EDGE_WEIGHTS.get(edge.relation, 0.5)
            next_score = path_score * edge_weight
            if edge.relation == "CONTAINS" and depth > 0:
                continue
            if next_score < 0.12:
                continue
            if next_id not in visited:
                visited.add(next_id)
                evidence.append(edge)
                queue.append((next_id, depth + 1, next_score))
    return visited, evidence


def _prioritize_impacted_nodes(impacted_nodes: List[Node], scored: List[Tuple[float, List[str], Node]], retrieved_chunks: List[Dict]) -> List[Node]:
    score_by_id = {n.id: s for s, _, n in scored}
    files_from_rag = {c.get("file") for c in retrieved_chunks if c.get("file")}

    def key(n: Node):
        rag_bonus = 5 if n.file in files_from_rag else 0
        type_bonus = TYPE_WEIGHTS.get(n.type, 1.0)
        direct = score_by_id.get(n.id, 0)
        root_penalty = -10 if n.type == "RepositoryRoot" else 0
        return (direct + rag_bonus + type_bonus + root_penalty, n.repo, n.type, n.label)

    dedup = {n.id: n for n in impacted_nodes}
    return sorted(dedup.values(), key=key, reverse=True)[:300]


def _filter_output_noise(nodes: List[Node], query_tokens: Set[str]) -> List[Node]:
    filtered = []
    for n in nodes:
        if n.type == "RepositoryRoot":
            continue
        if n.type == "Field" and _is_noisy_field(n, query_tokens):
            continue
        filtered.append(n)
    return filtered


def _is_noisy_field(node: Node, query_tokens: Set[str]) -> bool:
    if node.properties.get("name"):
        field_name = str(node.properties.get("name")).strip()
    elif node.label:
        field_name = node.label.split(".")[-1].strip()
    else:
        field_name = ""
    normalized = re_token(field_name)
    if not normalized:
        return False
    if normalized in query_tokens:
        return False
    return normalized in NOISY_FIELD_NAMES


def re_token(text: str) -> str:
    toks = tokenize(text)
    return "".join(toks) if len(toks) > 1 else (toks[0] if toks else "")


def _label_from_chunk_text(text: str) -> str:
    for line in (text or "").splitlines()[:3]:
        if line.startswith("Label:"):
            return line.split(":", 1)[1].strip()
    return ""


def _collect_evidence_edges(graph: Graph, output_ids: Set[str], traversal_edges: List[Edge]) -> List[Edge]:
    seen: Set[Tuple[str, str, str]] = set()
    result: List[Edge] = []

    def add(edge: Edge) -> None:
        key = (edge.source, edge.relation, edge.target)
        if key not in seen:
            seen.add(key)
            result.append(edge)

    for edge in graph.edges:
        if edge.source in output_ids and edge.target in output_ids and edge.relation in HIGH_VALUE_EVIDENCE_RELATIONS:
            add(edge)
    for edge in traversal_edges:
        if edge.relation in HIGH_VALUE_EVIDENCE_RELATIONS:
            add(edge)
    return result


def _build_adjacency(graph: Graph):
    adjacency = defaultdict(list)
    for edge in graph.edges:
        if edge.relation == "CONTAINS":
            continue
        adjacency[edge.source].append((edge.target, edge, "forward"))
        adjacency[edge.target].append((edge.source, edge, "reverse"))
    return adjacency


def _shortest_path(graph: Graph, start_id: str, target_id: str, max_depth: int = 5):
    adjacency = _build_adjacency(graph)
    queue = deque([(start_id, [])])
    visited = {start_id}
    while queue:
        node_id, path = queue.popleft()
        if len(path) >= max_depth:
            continue
        for next_id, edge, direction in adjacency.get(node_id, []):
            if next_id in visited:
                continue
            next_path = path + [(edge, direction, node_id, next_id)]
            if next_id == target_id:
                return next_path
            visited.add(next_id)
            queue.append((next_id, next_path))
    return None


def _build_evidence_paths(graph: Graph, nodes: List[Node], query_tokens: Set[str], max_depth: int = 5) -> List[Dict]:
    node_by_id = {n.id: n for n in graph.nodes}
    candidates = [n for n in nodes if n.type in IMPORTANT_TYPES]

    starts = [n for n in candidates if n.type in {"FrontendApiCall", "RestEndpoint", "Controller", "AngularService", "AngularComponent"}]
    targets = [n for n in candidates if n.type in {"Field", "Entity", "DTO", "Model", "Service", "ServiceImplementation", "Repository", "Method", "RestEndpoint"}]

    # Prefer requirement-specific fields/entities as targets, but keep enough service/API paths for Copilot.
    def target_rank(n: Node) -> int:
        text = " ".join([n.label or "", n.file or "", " ".join(str(v) for v in n.properties.values())]).lower()
        overlap = query_tokens & set(tokenize(text))
        return (10 if n.type == "Field" else 0) + len(overlap)

    targets = sorted(targets, key=target_rank, reverse=True)[:20]
    starts = starts[:20]

    seen_paths: Set[str] = set()
    evidence_paths: List[Dict] = []

    for start in starts:
        for target in targets:
            if start.id == target.id:
                continue
            raw_path = _shortest_path(graph, start.id, target.id, max_depth=max_depth)
            if not raw_path:
                continue
            edge_key = "|".join(f"{e.source}>{e.relation}>{e.target}" for e, _, _, _ in raw_path)
            if edge_key in seen_paths:
                continue
            seen_paths.add(edge_key)

            path_node_ids = [start.id] + [next_id for _, _, _, next_id in raw_path]
            path_nodes = [compact_node(node_by_id[nid]) for nid in path_node_ids if nid in node_by_id]
            path_edges = []
            readable_steps = []
            for edge, direction, from_id, to_id in raw_path:
                from_node = node_by_id.get(from_id)
                to_node = node_by_id.get(to_id)
                path_edges.append({**edge.model_dump(), "traversal_direction": direction})
                from_label = from_node.label if from_node else from_id
                to_label = to_node.label if to_node else to_id
                if direction == "forward":
                    readable_steps.append(f"{from_label} --{edge.relation}--> {to_label}")
                else:
                    readable_steps.append(f"{from_label} <--{edge.relation}-- {to_label}")
            evidence_paths.append({
                "start": compact_node(start),
                "target": compact_node(target),
                "hops": len(raw_path),
                "nodes": path_nodes,
                "edges": path_edges,
                "readable_path": readable_steps,
            })
    evidence_paths.sort(key=lambda p: (p["hops"], p["start"]["repo"], p["target"]["type"]))
    return evidence_paths


def compact_node(n: Node) -> Dict:
    return {
        "id": n.id,
        "label": n.label,
        "type": n.type,
        "repo": n.repo,
        "file": n.file,
        "start_line": n.start_line,
        "end_line": n.end_line,
        "properties": n.properties,
    }


def _compact_chunks(chunks: List[Dict], query_tokens: Set[str]) -> List[Dict]:
    output = []
    for c in chunks:
        ctype = c.get("type")
        text = c.get("text", "") or ""
        if ctype == "RepositoryRoot":
            continue
        if ctype == "Field":
            label = _label_from_chunk_text(text) or str(c.get("id") or "")
            field_name = label.split(".")[-1].strip() if label else ""
            normalized = re_token(field_name)
            if normalized in NOISY_FIELD_NAMES and normalized not in query_tokens:
                continue
        preview_limit = 5000 if c.get("chunk_type") == "source_code" else 1800
        output.append({
            "id": c.get("id"),
            "score": c.get("rag_score"),
            "matched_terms": c.get("matched_terms", []),
            "chunk_type": c.get("chunk_type"),
            "repo": c.get("repo"),
            "type": c.get("type"),
            "file": c.get("file"),
            "start_line": c.get("start_line"),
            "end_line": c.get("end_line"),
            "preview": text[:preview_limit],
        })
        if len(output) >= 50:
            break
    return output


def generate_jira_story_drafts(requirement: str, by_repo: Dict[str, List[Dict]]) -> List[Dict]:
    stories = []
    for repo, raw_nodes in by_repo.items():
        nodes = [n for n in raw_nodes if n["type"] != "RepositoryRoot"]
        if not nodes:
            continue
        layers = sorted({n["type"] for n in nodes})
        endpoints = [n for n in nodes if n["type"] in {"RestEndpoint", "FrontendApiCall", "FeignEndpoint"}]
        entities = [n for n in nodes if n["type"] == "Entity"]
        dtos = [n for n in nodes if n["type"] in {"DTO", "Model"}]
        fields = [n for n in nodes if n["type"] == "Field"]
        services = [n for n in nodes if "Service" in n["type"]]
        ui_nodes = [n for n in nodes if n["type"].startswith("Angular")]

        summary = f"[{repo}] Implement requirement impact: {requirement[:90]}"
        description = [
            f"Requirement:\n{requirement}",
            "\nImpacted layers:\n" + ", ".join(layers),
            "\nLikely impacted objects/files:",
        ]
        for n in nodes[:40]:
            line = f"- {n['type']}: {n['label']}"
            if n.get("file"):
                line += f" ({n.get('file')}"
                if n.get("start_line"):
                    line += f":{n.get('start_line')}"
                line += ")"
            description.append(line)

        acceptance = [
            "Requirement behavior is implemented for the impacted flow.",
            "Unit tests are added/updated for changed business logic.",
            "Regression testing is completed for impacted endpoints and UI flows.",
        ]
        if endpoints:
            acceptance.append("Impacted API calls/endpoints return expected success and error responses.")
            acceptance.append("API contract/request/response changes are documented if applicable.")
        if entities:
            acceptance.append("Entity/database changes are backward compatible or migration script is provided.")
        if dtos or fields:
            acceptance.append("DTO/entity field validation and serialization/deserialization are verified.")
        if services:
            acceptance.append("Business rules are covered in service-layer tests.")
        if ui_nodes:
            acceptance.append("Angular validation/error handling is shown correctly on the impacted screen or service flow.")

        stories.append({
            "repo": repo,
            "summary": summary,
            "description": "\n".join(description),
            "acceptance_criteria": acceptance,
            "labels": ["impact-analysis", "enterprise-graphify", repo.replace("_", "-")],
        })
    return stories

from __future__ import annotations

import re
from collections import defaultdict
from typing import Dict, List
from urllib.parse import urlparse

from enterprise_graphify.models import Edge, Graph, Node


def merge_graphs(graphs: List[Graph]) -> Graph:
    enterprise = Graph(repo="enterprise", repo_type="enterprise")
    enterprise.metadata["source_repos"] = [g.repo for g in graphs]

    for graph in graphs:
        for node in graph.nodes:
            enterprise.add_node(node)
        for edge in graph.edges:
            enterprise.add_edge(edge)

    _connect_frontend_to_backend(enterprise)
    _connect_feign_clients(enterprise)
    _connect_shared_kafka_topics(enterprise)
    return enterprise


def _connect_frontend_to_backend(graph: Graph) -> None:
    backend_endpoints = [n for n in graph.nodes if n.type == "RestEndpoint"]
    frontend_calls = [n for n in graph.nodes if n.type == "FrontendApiCall"]

    for call in frontend_calls:
        call_method = str(call.properties.get("http_method", "")).upper()
        call_url = str(call.properties.get("url", ""))
        for endpoint in backend_endpoints:
            ep_method = str(endpoint.properties.get("http_method", "")).upper()
            ep_path = str(endpoint.properties.get("path", ""))
            if (ep_method == "ANY" or call_method == ep_method) and _path_matches(call_url, ep_path):
                graph.add_edge(Edge(
                    source=call.id,
                    target=endpoint.id,
                    relation="FRONTEND_CALLS_BACKEND_ENDPOINT",
                    confidence="INFERRED",
                    properties={"match_reason": "HTTP method and normalized path similarity"},
                ))


def _normalize_path_for_match(url_or_path: str) -> List[str]:
    raw = (url_or_path or "").strip()
    raw = raw.replace("{apiUrl}", "").replace("{apiurl}", "").replace("${environment.apiUrl}", "")
    if raw.startswith("http://") or raw.startswith("https://"):
        parsed = urlparse(raw)
        raw = parsed.path or "/"
    raw = raw.split("?")[0].split("#")[0]
    raw = re.sub(r"\$\{[^}]+\}", "{param}", raw)
    raw = re.sub(r":\w+", "{param}", raw)
    raw = raw.lower().replace("\\", "/")
    return [p for p in raw.split("/") if p]


def _segment_matches(frontend: str, backend: str) -> bool:
    dynamic = lambda s: s.startswith("{") and s.endswith("}") or s.startswith(":")
    return frontend == backend or dynamic(frontend) or dynamic(backend)


def _path_matches(frontend_url: str, backend_path: str) -> bool:
    f_parts = _normalize_path_for_match(frontend_url)
    b_parts = _normalize_path_for_match(backend_path)
    if not f_parts or not b_parts:
        return False
    if len(f_parts) < len(b_parts):
        return False
    # Try suffix and sliding window matching. Frontend URLs often include base paths.
    for start in range(0, len(f_parts) - len(b_parts) + 1):
        window = f_parts[start:start + len(b_parts)]
        if all(_segment_matches(f, b) for f, b in zip(window, b_parts)):
            return True
    return False


def _connect_feign_clients(graph: Graph) -> None:
    services = [n for n in graph.nodes if n.type == "RepositoryRoot"]
    feigns = [n for n in graph.nodes if n.type == "FeignClient"]
    for feign in feigns:
        feign_name = str(feign.properties.get("feign_name", "")).lower()
        for service in services:
            service_name = service.label.lower()
            if service.repo != feign.repo and (service_name in feign_name or service_name.replace("-", "") in feign_name.replace("-", "")):
                graph.add_edge(Edge(source=feign.id, target=service.id, relation="CALLS_MICROSERVICE", confidence="INFERRED"))


def _connect_shared_kafka_topics(graph: Graph) -> None:
    by_topic: Dict[str, List[Node]] = defaultdict(list)
    for n in graph.nodes:
        if n.type == "KafkaTopic":
            by_topic[str(n.properties.get("topic") or n.label)].append(n)

    for _topic, nodes in by_topic.items():
        if len(nodes) < 2:
            continue
        canonical = nodes[0]
        for other in nodes[1:]:
            graph.add_edge(Edge(source=other.id, target=canonical.id, relation="SAME_KAFKA_TOPIC", confidence="INFERRED"))

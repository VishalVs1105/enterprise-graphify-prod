from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, List, Sequence

from enterprise_graphify.models import Graph, Node
from enterprise_graphify.utils import tokenize

# Enterprise business vocabulary. Keep this deterministic and version-controlled.
# Add company-specific aliases here instead of calling any external LLM.
DOMAIN_EXPANSIONS = {
    "pan": ["permanent", "account", "number", "tax", "taxid", "tax_id", "kyc", "identity", "identifier", "pancard", "pan_card"],
    "aadhaar": ["aadhar", "uid", "uidai", "identity", "kyc"],
    "mobile": ["phone", "contact", "msisdn", "otp", "sms"],
    "customer": ["client", "consumer", "user", "party", "cust"],
    "onboarding": ["onboard", "registration", "signup", "enrollment", "kyc"],
    "payment": ["pay", "transaction", "txn", "settlement", "invoice"],
    "error": ["exception", "validation", "message", "failure", "invalid"],
    "ui": ["angular", "component", "form", "screen", "frontend"],
    "api": ["endpoint", "controller", "rest", "http"],
    "db": ["database", "entity", "table", "repository", "jpa"],
}


def expand_query_tokens(requirement: str) -> List[str]:
    base = tokenize(requirement)
    expanded = list(base)
    for token in base:
        expanded.extend(DOMAIN_EXPANSIONS.get(token, []))
    seen = set()
    result = []
    for token in expanded:
        if token not in seen:
            result.append(token)
            seen.add(token)
    return result


def load_chunks(paths: Sequence[Path], limit: int | None = None) -> List[Dict]:
    """Load JSONL chunks for small/medium repos.

    For enterprise repos, prefer SQLite FTS index via `index-build` and `impact --index-db`
    so impact analysis does not load 6 lakh LOC worth of chunks into memory.
    """
    chunks: List[Dict] = []
    for path in paths:
        if not path or not path.exists():
            continue
        with path.open("r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    chunk = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if "tokens" not in chunk:
                    chunk["tokens"] = tokenize(chunk.get("text", ""))
                chunks.append(chunk)
                if limit and len(chunks) >= limit:
                    return chunks
    return chunks


def retrieve_chunks(requirement: str, chunks: List[Dict], top_k: int = 30) -> List[Dict]:
    if not chunks:
        return []
    query_terms = expand_query_tokens(requirement)
    query_tf = Counter(query_terms)
    df = Counter()
    chunk_tokens: List[Counter] = []
    for chunk in chunks:
        tokens = chunk.get("tokens") or tokenize(chunk.get("text", ""))
        c = Counter(tokens)
        chunk_tokens.append(c)
        for term in set(c):
            df[term] += 1

    n_docs = len(chunks)
    avg_len = sum(sum(c.values()) for c in chunk_tokens) / max(1, n_docs)
    scored = []
    for chunk, c in zip(chunks, chunk_tokens):
        length = max(1, sum(c.values()))
        score = 0.0
        matched = []
        for term, q_count in query_tf.items():
            tf = c.get(term, 0)
            if tf <= 0:
                continue
            idf = math.log(1 + (n_docs - df[term] + 0.5) / (df[term] + 0.5))
            k1 = 1.5
            b = 0.75
            term_score = idf * ((tf * (k1 + 1)) / (tf + k1 * (1 - b + b * length / avg_len)))
            score += term_score * (1.0 + 0.1 * q_count)
            matched.append(term)

        if chunk.get("chunk_type") == "graph_node":
            score *= 1.15
        if chunk.get("type") in {"RestEndpoint", "FrontendApiCall", "Controller", "Service", "Entity", "DTO", "AngularComponent", "AngularService", "Field"}:
            score *= 1.25
        if score > 0:
            out = dict(chunk)
            out["rag_score"] = round(score, 4)
            out["matched_terms"] = sorted(set(matched))
            scored.append(out)

    scored.sort(key=lambda x: x["rag_score"], reverse=True)
    return scored[:top_k]


def map_chunks_to_nodes(graph: Graph, chunks: List[Dict]) -> List[Node]:
    node_by_id = {n.id: n for n in graph.nodes}
    nodes_by_file = defaultdict(list)
    for node in graph.nodes:
        if node.file:
            nodes_by_file[node.file].append(node)

    selected: Dict[str, Node] = {}
    for chunk in chunks:
        node_id = chunk.get("node_id") or chunk.get("id")
        if node_id in node_by_id:
            selected[node_id] = node_by_id[node_id]
        file = chunk.get("file")
        if file:
            for node in nodes_by_file.get(file, [])[:80]:
                selected[node.id] = node
    return list(selected.values())


def compact_context_chunk(chunk: Dict, max_text_chars: int = 1800) -> Dict:
    text = chunk.get("text", "") or ""
    if len(text) > max_text_chars:
        text = text[:max_text_chars] + "\n...truncated..."
    return {
        "score": chunk.get("rag_score"),
        "repo": chunk.get("repo"),
        "type": chunk.get("type"),
        "file": chunk.get("file"),
        "start_line": chunk.get("start_line"),
        "end_line": chunk.get("end_line"),
        "matched_terms": chunk.get("matched_terms"),
        "text": text,
    }

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set, Tuple
from pydantic import BaseModel, Field, PrivateAttr


class Node(BaseModel):
    id: str
    label: str
    type: str
    repo: str
    file: Optional[str] = None
    start_line: Optional[int] = None
    end_line: Optional[int] = None
    properties: Dict[str, Any] = Field(default_factory=dict)


class Edge(BaseModel):
    source: str
    target: str
    relation: str
    confidence: str = "EXTRACTED"  # EXTRACTED | INFERRED | AMBIGUOUS
    properties: Dict[str, Any] = Field(default_factory=dict)


class Graph(BaseModel):
    repo: str
    repo_type: str
    nodes: List[Node] = Field(default_factory=list)
    edges: List[Edge] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)

    _node_ids: Set[str] = PrivateAttr(default_factory=set)
    _edge_keys: Set[Tuple[str, str, str]] = PrivateAttr(default_factory=set)

    def model_post_init(self, __context: Any) -> None:
        self._node_ids = {n.id for n in self.nodes}
        self._edge_keys = {(e.source, e.target, e.relation) for e in self.edges}

    def add_node(self, node: Node) -> None:
        if node.id not in self._node_ids:
            self.nodes.append(node)
            self._node_ids.add(node.id)

    def add_edge(self, edge: Edge) -> None:
        key = (edge.source, edge.target, edge.relation)
        if key not in self._edge_keys:
            self.edges.append(edge)
            self._edge_keys.add(key)

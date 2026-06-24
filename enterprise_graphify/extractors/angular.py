from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, Optional
from urllib.parse import urlparse

from enterprise_graphify.models import Edge, Graph, Node
from enterprise_graphify.utils import iter_files, line_no, normalize_path, read_text, stable_id

TS_SUFFIXES = [".ts"]
SKIP_TS_ENDINGS = (".spec.ts", ".test.ts", ".d.ts", ".mock.ts", ".stories.ts")


class AngularExtractor:
    """Fast Angular/TypeScript extractor for large FE repos.

    It is intentionally dependency-free. It extracts Angular classes, routes, and
    HttpClient calls even when URLs are template literals or simple string
    concatenations like environment.apiUrl + '/api/customers'.
    """

    def extract_repo(self, repo_path: Path, repo_name: str) -> Graph:
        graph = Graph(repo=repo_name, repo_type="angular")
        repo_node_id = stable_id(repo_name, "repo")
        graph.add_node(Node(id=repo_node_id, label=repo_name, type="RepositoryRoot", repo=repo_name))

        class_index: Dict[str, str] = {}
        contents = []

        for file_path in iter_files(repo_path, TS_SUFFIXES):
            if file_path.name.endswith(SKIP_TS_ENDINGS):
                continue
            content = read_text(file_path)
            rel = normalize_path(repo_path, file_path)
            class_name = self._class_name(content) or self._name_from_file(file_path)
            node_type = self._node_type(content, file_path.name)
            node_id = stable_id(repo_name, rel, class_name)
            class_index[class_name] = node_id
            contents.append((rel, content, class_name, node_id))

            graph.add_node(Node(
                id=node_id,
                label=class_name,
                type=node_type,
                repo=repo_name,
                file=rel,
                properties={
                    "imports": self._imports(content),
                    "selector": self._selector(content),
                    "template_url": self._component_prop(content, "templateUrl"),
                    "style_urls": self._component_prop(content, "styleUrls"),
                },
            ))
            graph.add_edge(Edge(source=repo_node_id, target=node_id, relation="CONTAINS"))

        for rel, content, class_name, node_id in contents:
            self._extract_http_calls(graph, repo_name, rel, content, node_id)
            self._extract_routes(graph, repo_name, rel, content, node_id)
            self._extract_references(graph, content, node_id, class_index, class_name)

        graph.metadata.update({"extractor": "angular_fast_v2"})
        return graph

    def _name_from_file(self, file_path: Path) -> str:
        parts = [p for p in re.split(r"[-_.]", file_path.stem) if p]
        return "".join(p[:1].upper() + p[1:] for p in parts) or file_path.stem

    def _class_name(self, content: str) -> Optional[str]:
        m = re.search(r"export\s+(?:abstract\s+)?class\s+(\w+)", content)
        if m:
            return m.group(1)
        m = re.search(r"export\s+interface\s+(\w+)", content)
        if m:
            return m.group(1)
        m = re.search(r"export\s+type\s+(\w+)", content)
        return m.group(1) if m else None

    def _imports(self, content: str):
        return re.findall(r"import\s+.*?from\s+['\"]([^'\"]+)['\"]", content)

    def _selector(self, content: str) -> Optional[str]:
        m = re.search(r"selector\s*:\s*['\"]([^'\"]+)['\"]", content)
        return m.group(1) if m else None

    def _component_prop(self, content: str, prop: str) -> Optional[str]:
        m = re.search(rf"{prop}\s*:\s*([^,\n]+)", content)
        return m.group(1).strip() if m else None

    def _node_type(self, content: str, filename: str) -> str:
        if "@Component" in content:
            return "AngularComponent"
        if "@Injectable" in content:
            return "AngularService"
        if "Routes" in content or "RouterModule.forRoot" in content or "RouterModule.forChild" in content:
            return "AngularRoutes"
        if filename.endswith(".module.ts"):
            return "AngularModule"
        if filename.endswith(".guard.ts"):
            return "AngularGuard"
        if filename.endswith((".model.ts", ".dto.ts", ".interface.ts")):
            return "TypeScriptModel"
        return "TypeScriptClass"

    def _extract_http_calls(self, graph: Graph, repo_name: str, rel: str, content: str, source_id: str) -> None:
        # this.http.post<T>(urlExpr, body), http.get(urlExpr), this.httpClient.patch(...)
        http_pattern = re.compile(
            r"(?:this\.)?(?:http|httpClient)\s*\.\s*(get|post|put|delete|patch)\s*(?:<[^>]+>)?\s*\(\s*(?P<expr>[^,\n\)]+)",
            re.IGNORECASE | re.DOTALL,
        )
        for m in http_pattern.finditer(content):
            method = m.group(1).upper()
            url = self._url_from_expression(m.group("expr"))
            if not url:
                continue
            self._add_api_call(graph, repo_name, rel, source_id, method, url, line_no(content, m.start()))

        # http.request('POST', urlExpr, ...)
        request_pattern = re.compile(
            r"(?:this\.)?(?:http|httpClient)\s*\.\s*request\s*(?:<[^>]+>)?\s*\(\s*['\"](GET|POST|PUT|DELETE|PATCH)['\"]\s*,\s*(?P<expr>[^,\n\)]+)",
            re.IGNORECASE | re.DOTALL,
        )
        for m in request_pattern.finditer(content):
            method = m.group(1).upper()
            url = self._url_from_expression(m.group("expr"))
            if not url:
                continue
            self._add_api_call(graph, repo_name, rel, source_id, method, url, line_no(content, m.start()))

    def _add_api_call(self, graph: Graph, repo_name: str, rel: str, source_id: str, method: str, url: str, start_line: int) -> None:
        endpoint_id = stable_id(repo_name, "frontend-api-ref", method, url, rel)
        graph.add_node(Node(
            id=endpoint_id,
            label=f"{method} {url}",
            type="FrontendApiCall",
            repo=repo_name,
            file=rel,
            start_line=start_line,
            properties={"http_method": method, "url": url},
        ))
        graph.add_edge(Edge(source=source_id, target=endpoint_id, relation="CALLS_API"))

    def _url_from_expression(self, expr: str) -> str:
        expr = (expr or "").strip()
        # Template literal: `${environment.apiUrl}/api/customers/${id}`
        if expr.startswith("`"):
            raw = expr.strip("`")
            return self._clean_url(raw)
        # Literal string: '/api/customers'
        m = re.match(r"['\"]([^'\"]+)['\"]", expr)
        if m:
            return self._clean_url(m.group(1))
        # Concatenation: environment.apiUrl + '/api/customers' + '/' + id
        literals = re.findall(r"['\"]([^'\"]+)['\"]", expr)
        if literals:
            joined = "".join(literals)
            return self._clean_url(joined)
        return ""

    def _clean_url(self, raw: str) -> str:
        raw = raw.replace("${environment.apiUrl}", "{apiUrl}")
        raw = re.sub(r"\$\{[^}]+\}", "{param}", raw)
        raw = raw.replace("environment.apiUrl", "{apiUrl}")
        raw = raw.strip().strip("'\"")
        # Remove domain but preserve path for matching.
        if raw.startswith("http://") or raw.startswith("https://"):
            parsed = urlparse(raw)
            raw = parsed.path or "/"
        raw = raw.split("?")[0]
        raw = raw.replace("//", "/")
        return raw or "/"

    def _extract_routes(self, graph: Graph, repo_name: str, rel: str, content: str, source_id: str) -> None:
        for m in re.finditer(r"path\s*:\s*['\"]([^'\"]*)['\"]", content):
            path = m.group(1) or "/"
            route_id = stable_id(repo_name, rel, "route", path)
            graph.add_node(Node(
                id=route_id,
                label=f"/{path}" if not path.startswith("/") else path,
                type="AngularRoute",
                repo=repo_name,
                file=rel,
                start_line=line_no(content, m.start()),
                properties={"path": path},
            ))
            graph.add_edge(Edge(source=source_id, target=route_id, relation="DECLARES_ROUTE"))

    def _extract_references(self, graph: Graph, content: str, source_id: str, class_index: Dict[str, str], class_name: str) -> None:
        for name, target in class_index.items():
            if name != class_name and re.search(rf"\b{re.escape(name)}\b", content):
                graph.add_edge(Edge(source=source_id, target=target, relation="REFERENCES", confidence="INFERRED"))

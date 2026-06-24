from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

from enterprise_graphify.models import Edge, Graph, Node
from enterprise_graphify.utils import iter_files, line_no, normalize_path, read_text, stable_id

TS_SUFFIXES = [".ts"]
SKIP_TS_ENDINGS = (".spec.ts", ".test.ts", ".d.ts", ".mock.ts", ".stories.ts")


class AngularExtractor:
    """Strict Angular/TypeScript extractor for large FE repos.

    Production rule: never invent TypeScriptClass nodes from filenames.
    A TypeScriptClass node is emitted only when a real class declaration exists.
    Files without declarations become TypeScriptFile/BarrelFile/AngularRoutes
    nodes so topology is preserved without corrupting symbol semantics.
    """

    DECL_RE = re.compile(
        r"(?P<decorators>(?:^[ \t]*@\w+(?:\([^\n]*\))?[ \t]*\n\s*)*)"
        r"^[ \t]*(?P<export>export\s+(?:default\s+)?)?"
        r"(?P<abstract>abstract\s+)?"
        r"(?P<kind>class|interface|enum|function)\s+"
        r"(?P<name>[A-Za-z_$][\w$]*)",
        re.MULTILINE,
    )
    TYPE_RE = re.compile(
        r"^[ \t]*(?P<export>export\s+)?type\s+"
        r"(?P<name>[A-Za-z_$][\w$]*)\s*=",
        re.MULTILINE,
    )

    def extract_repo(self, repo_path: Path, repo_name: str) -> Graph:
        graph = Graph(repo=repo_name, repo_type="angular")
        repo_node_id = stable_id(repo_name, "repo")
        graph.add_node(Node(id=repo_node_id, label=repo_name, type="RepositoryRoot", repo=repo_name))

        symbol_index: Dict[str, str] = {}
        file_records = []

        for file_path in iter_files(repo_path, TS_SUFFIXES):
            if file_path.name.endswith(SKIP_TS_ENDINGS):
                continue
            content = read_text(file_path)
            rel = normalize_path(repo_path, file_path)
            owners = self._extract_symbol_nodes(graph, repo_name, repo_node_id, rel, file_path, content, symbol_index)
            file_records.append((rel, content, owners))

        for rel, content, owners in file_records:
            self._extract_http_calls(graph, repo_name, rel, content, owners)
            self._extract_routes(graph, repo_name, rel, content, owners)
            self._extract_references(graph, content, owners, symbol_index)

        graph.metadata.update({
            "extractor": "angular_strict_v3",
            "notes": [
                "TypeScriptClass nodes are emitted only for real class declarations.",
                "Interfaces, functions, type aliases, enums, route files, and barrel files use distinct node types.",
                "start_line/end_line are populated for extracted TypeScript/Angular symbols where possible.",
            ],
        })
        return graph

    def _extract_symbol_nodes(
        self,
        graph: Graph,
        repo_name: str,
        repo_node_id: str,
        rel: str,
        file_path: Path,
        content: str,
        symbol_index: Dict[str, str],
    ) -> List[Dict[str, object]]:
        cleaned = self._strip_comments_preserve_length(content)
        declarations: List[Dict[str, object]] = []

        for m in self.DECL_RE.finditer(cleaned):
            kind = m.group("kind")
            name = m.group("name")
            decorators = m.group("decorators") or ""
            start_idx = m.start("decorators") if decorators.strip() else m.start()
            start_line = line_no(content, start_idx)
            end_line = self._declaration_end_line(content, m.end(), kind)
            node_type = self._symbol_node_type(kind, decorators, file_path.name, content)
            declarations.append({
                "name": name,
                "kind": kind,
                "node_type": node_type,
                "start_line": start_line,
                "end_line": end_line,
                "start_idx": start_idx,
                "end_idx": self._index_for_line(content, end_line),
                "decorators": self._decorator_names(decorators),
            })

        for m in self.TYPE_RE.finditer(cleaned):
            name = m.group("name")
            start_line = line_no(content, m.start())
            end_line = self._type_alias_end_line(content, m.end())
            declarations.append({
                "name": name,
                "kind": "type",
                "node_type": "TypeScriptTypeAlias",
                "start_line": start_line,
                "end_line": end_line,
                "start_idx": m.start(),
                "end_idx": self._index_for_line(content, end_line),
                "decorators": [],
            })

        declarations.sort(key=lambda d: (int(d["start_line"]), str(d["name"])))

        owners: List[Dict[str, object]] = []
        for d in declarations:
            name = str(d["name"])
            node_type = str(d["node_type"])
            start_line = int(d["start_line"])
            end_line = int(d["end_line"])
            node_id = stable_id(repo_name, rel, node_type, name, str(start_line))
            symbol_index[name] = node_id

            graph.add_node(Node(
                id=node_id,
                label=name,
                type=node_type,
                repo=repo_name,
                file=rel,
                start_line=start_line,
                end_line=end_line,
                properties={
                    "declaration_kind": d["kind"],
                    "decorators": d["decorators"],
                    "imports": self._imports(content),
                    "selector": self._selector(content) if node_type == "AngularComponent" else None,
                    "template_url": self._component_prop(content, "templateUrl") if node_type == "AngularComponent" else None,
                    "style_urls": self._component_prop(content, "styleUrls") if node_type == "AngularComponent" else None,
                    "folder_hint": self._folder_hint(rel),
                },
            ))
            graph.add_edge(Edge(source=repo_node_id, target=node_id, relation="CONTAINS"))
            owners.append({
                "id": node_id,
                "name": name,
                "type": node_type,
                "start_line": start_line,
                "end_line": end_line,
                "is_file_node": False,
            })

        if owners:
            return owners

        # Preserve file topology without inventing symbols.
        file_type = self._file_node_type(content, file_path)
        file_label = normalize_path(file_path.parent, file_path) if file_path.name else str(file_path)
        if file_path.name.lower() == "index.ts":
            file_label = "index.ts"
        node_id = stable_id(repo_name, rel, file_type, file_path.name)
        graph.add_node(Node(
            id=node_id,
            label=file_label,
            type=file_type,
            repo=repo_name,
            file=rel,
            start_line=1,
            end_line=self._line_count(content),
            properties={
                "imports": self._imports(content),
                "exports": self._exports(content),
                "folder_hint": self._folder_hint(rel),
                "reason": "no real class/interface/function/type/enum declaration found",
            },
        ))
        graph.add_edge(Edge(source=repo_node_id, target=node_id, relation="CONTAINS"))
        return [{
            "id": node_id,
            "name": file_label,
            "type": file_type,
            "start_line": 1,
            "end_line": self._line_count(content),
            "is_file_node": True,
        }]

    def _symbol_node_type(self, kind: str, decorators: str, filename: str, content: str) -> str:
        if kind == "class":
            if "@Component" in decorators:
                return "AngularComponent"
            if "@Injectable" in decorators:
                if filename.endswith(".guard.ts"):
                    return "AngularGuard"
                if filename.endswith(".interceptor.ts"):
                    return "AngularInterceptor"
                return "AngularService"
            if "@NgModule" in decorators:
                return "AngularModule"
            if filename.endswith(".guard.ts"):
                return "AngularGuard"
            if filename.endswith(".module.ts"):
                return "AngularModule"
            return "TypeScriptClass"
        if kind == "interface":
            return "TypeScriptInterface"
        if kind == "function":
            return "TypeScriptFunction"
        if kind == "enum":
            return "TypeScriptEnum"
        return "TypeScriptSymbol"

    def _file_node_type(self, content: str, file_path: Path) -> str:
        if "RouterModule.forRoot" in content or "RouterModule.forChild" in content or re.search(r"\bRoutes\b", content):
            return "AngularRoutes"
        if file_path.name.lower() == "index.ts" or re.search(r"^\s*export\s+", content, re.MULTILINE):
            return "BarrelFile"
        return "TypeScriptFile"

    def _imports(self, content: str):
        return re.findall(r"import\s+.*?from\s+['\"]([^'\"]+)['\"]", content)

    def _exports(self, content: str):
        return re.findall(r"export\s+.*?from\s+['\"]([^'\"]+)['\"]", content)

    def _selector(self, content: str) -> Optional[str]:
        m = re.search(r"selector\s*:\s*['\"]([^'\"]+)['\"]", content)
        return m.group(1) if m else None

    def _component_prop(self, content: str, prop: str) -> Optional[str]:
        m = re.search(rf"{prop}\s*:\s*([^,\n]+)", content)
        return m.group(1).strip() if m else None

    def _decorator_names(self, decorators: str) -> List[str]:
        return re.findall(r"@(\w+)", decorators or "")

    def _folder_hint(self, rel: str) -> str:
        lowered = rel.lower()
        for part in ["components", "component", "services", "service", "models", "model", "interfaces", "guards", "interceptors", "store", "effects", "reducers", "actions", "selectors", "routes", "routing", "pages", "features", "proxy", "mocks"]:
            if f"/{part}/" in f"/{lowered}/" or lowered.endswith(f".{part}.ts"):
                return part
        return ""

    def _extract_http_calls(self, graph: Graph, repo_name: str, rel: str, content: str, owners: List[Dict[str, object]]) -> None:
        http_pattern = re.compile(
            r"(?:this\.)?(?:http|httpClient)\s*\.\s*(get|post|put|delete|patch)\s*(?:<[^>]+>)?\s*\(\s*(?P<expr>[^,\n\)]+)",
            re.IGNORECASE | re.DOTALL,
        )
        for m in http_pattern.finditer(content):
            method = m.group(1).upper()
            url = self._url_from_expression(m.group("expr"))
            if not url:
                continue
            call_line = line_no(content, m.start())
            source_id = self._owner_for_line(owners, call_line)
            self._add_api_call(graph, repo_name, rel, source_id, method, url, call_line)

        request_pattern = re.compile(
            r"(?:this\.)?(?:http|httpClient)\s*\.\s*request\s*(?:<[^>]+>)?\s*\(\s*['\"](GET|POST|PUT|DELETE|PATCH)['\"]\s*,\s*(?P<expr>[^,\n\)]+)",
            re.IGNORECASE | re.DOTALL,
        )
        for m in request_pattern.finditer(content):
            method = m.group(1).upper()
            url = self._url_from_expression(m.group("expr"))
            if not url:
                continue
            call_line = line_no(content, m.start())
            source_id = self._owner_for_line(owners, call_line)
            self._add_api_call(graph, repo_name, rel, source_id, method, url, call_line)

    def _add_api_call(self, graph: Graph, repo_name: str, rel: str, source_id: str, method: str, url: str, start_line: int) -> None:
        endpoint_id = stable_id(repo_name, "frontend-api-ref", method, url, rel, str(start_line))
        graph.add_node(Node(
            id=endpoint_id,
            label=f"{method} {url}",
            type="FrontendApiCall",
            repo=repo_name,
            file=rel,
            start_line=start_line,
            end_line=start_line,
            properties={"http_method": method, "url": url},
        ))
        graph.add_edge(Edge(source=source_id, target=endpoint_id, relation="CALLS_API"))

    def _url_from_expression(self, expr: str) -> str:
        expr = (expr or "").strip()
        if expr.startswith("`"):
            raw = expr.strip("`")
            return self._clean_url(raw)
        m = re.match(r"['\"]([^'\"]+)['\"]", expr)
        if m:
            return self._clean_url(m.group(1))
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
        if raw.startswith("http://") or raw.startswith("https://"):
            parsed = urlparse(raw)
            raw = parsed.path or "/"
        raw = raw.split("?")[0]
        raw = raw.replace("//", "/")
        return raw or "/"

    def _extract_routes(self, graph: Graph, repo_name: str, rel: str, content: str, owners: List[Dict[str, object]]) -> None:
        for m in re.finditer(r"path\s*:\s*['\"]([^'\"]*)['\"]", content):
            path = m.group(1) or "/"
            route_line = line_no(content, m.start())
            route_id = stable_id(repo_name, rel, "route", path, str(route_line))
            graph.add_node(Node(
                id=route_id,
                label=f"/{path}" if not path.startswith("/") else path,
                type="AngularRoute",
                repo=repo_name,
                file=rel,
                start_line=route_line,
                end_line=route_line,
                properties={"path": path},
            ))
            graph.add_edge(Edge(source=self._owner_for_line(owners, route_line), target=route_id, relation="DECLARES_ROUTE"))

    def _extract_references(self, graph: Graph, content: str, owners: List[Dict[str, object]], symbol_index: Dict[str, str]) -> None:
        for owner in owners:
            source_id = str(owner["id"])
            owner_name = str(owner.get("name", ""))
            for name, target in symbol_index.items():
                if name != owner_name and re.search(rf"\b{re.escape(name)}\b", content):
                    graph.add_edge(Edge(source=source_id, target=target, relation="REFERENCES", confidence="INFERRED"))

    def _owner_for_line(self, owners: List[Dict[str, object]], line: int) -> str:
        best = None
        best_span = 10**9
        for owner in owners:
            start = int(owner.get("start_line") or 1)
            end = int(owner.get("end_line") or start)
            if start <= line <= end:
                span = end - start
                if span < best_span:
                    best = owner
                    best_span = span
        if best:
            return str(best["id"])
        return str(owners[0]["id"])

    def _declaration_end_line(self, content: str, search_start: int, kind: str) -> int:
        open_idx = content.find("{", search_start)
        if open_idx == -1:
            return line_no(content, search_start)
        close_idx = self._matching_brace(content, open_idx)
        if close_idx == -1:
            return line_no(content, open_idx)
        return line_no(content, close_idx)

    def _type_alias_end_line(self, content: str, search_start: int) -> int:
        semicolon = content.find(";", search_start)
        newline = content.find("\n", search_start)
        if semicolon != -1 and (newline == -1 or semicolon < newline + 4000):
            return line_no(content, semicolon)
        return line_no(content, search_start)

    def _matching_brace(self, content: str, open_idx: int) -> int:
        depth = 0
        in_str: Optional[str] = None
        escaped = False
        i = open_idx
        while i < len(content):
            ch = content[i]
            if in_str:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == in_str:
                    in_str = None
            else:
                if ch in ("'", '"', "`"):
                    in_str = ch
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        return i
            i += 1
        return -1

    def _line_count(self, content: str) -> int:
        return content.count("\n") + 1

    def _index_for_line(self, content: str, target_line: int) -> int:
        if target_line <= 1:
            return 0
        current_line = 1
        for i, ch in enumerate(content):
            if ch == "\n":
                current_line += 1
                if current_line == target_line:
                    return i + 1
        return len(content)

    def _strip_comments_preserve_length(self, content: str) -> str:
        def repl_block(m: re.Match) -> str:
            text = m.group(0)
            return "".join("\n" if c == "\n" else " " for c in text)

        def repl_line(m: re.Match) -> str:
            text = m.group(0)
            return "".join("\n" if c == "\n" else " " for c in text)

        content = re.sub(r"/\*.*?\*/", repl_block, content, flags=re.DOTALL)
        content = re.sub(r"//[^\n]*", repl_line, content)
        return content

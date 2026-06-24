from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from enterprise_graphify.models import Edge, Graph, Node
from enterprise_graphify.utils import (
    iter_files,
    line_no,
    normalize_path,
    read_text,
    stable_id,
    strip_comments_light,
)

JAVA_SUFFIXES = [".java"]

SPRING_TYPES = [
    ("Controller", ["@RestController", "@Controller"]),
    ("Service", ["@Service"]),
    ("Repository", ["@Repository"]),
    ("Entity", ["@Entity", "@Table", "@Document"]),
    ("Configuration", ["@Configuration", "@SpringBootApplication"]),
    ("Component", ["@Component"]),
]

HTTP_ANNOTATION_TO_METHOD = {
    "GetMapping": "GET",
    "PostMapping": "POST",
    "PutMapping": "PUT",
    "DeleteMapping": "DELETE",
    "PatchMapping": "PATCH",
    "RequestMapping": "ANY",
}

MAPPING_ANNOTATIONS = set(HTTP_ANNOTATION_TO_METHOD.keys())


@dataclass
class JavaFileInfo:
    file_path: Path
    rel: str
    content: str
    clean_content: str
    class_name: str
    package: Optional[str]
    class_id: str
    node_type: str


@dataclass
class MethodInfo:
    name: str
    return_type: str
    params: str
    annotations_block: str
    start_index: int
    start_line: int
    end_line: Optional[int]
    method_id: str


class JavaSpringExtractor:
    """Fast, dependency-free Spring Boot extractor.

    This is intentionally regex/light-parser based so it runs on locked-down enterprise
    laptops without JavaParser/tree-sitter installs. The extraction is deterministic and
    avoids the previous false endpoint problem by parsing only annotations directly
    attached to method signatures, not class-level @RequestMapping annotations.
    """

    def extract_repo(self, repo_path: Path, repo_name: str) -> Graph:
        graph = Graph(repo=repo_name, repo_type="spring")
        repo_node_id = stable_id(repo_name, "repo")
        graph.add_node(Node(id=repo_node_id, label=repo_name, type="RepositoryRoot", repo=repo_name))

        class_index: Dict[str, str] = {}
        fqn_index: Dict[str, str] = {}
        file_infos: List[JavaFileInfo] = []
        method_index: Dict[Tuple[str, str], str] = {}
        methods_by_class: Dict[str, List[MethodInfo]] = {}

        # Pass 1: class nodes.
        for file_path in iter_files(repo_path, JAVA_SUFFIXES):
            content = read_text(file_path)
            clean = strip_comments_light(content)
            rel = normalize_path(repo_path, file_path)
            class_name = self._class_name(clean, file_path)
            if not class_name:
                continue
            package = self._package_name(clean)
            node_type = self._class_type(clean, class_name, rel)
            class_id = stable_id(repo_name, rel, class_name)

            class_index.setdefault(class_name, class_id)
            if package:
                fqn_index[f"{package}.{class_name}"] = class_id

            fields = self._extract_fields(clean)
            file_infos.append(JavaFileInfo(file_path, rel, content, clean, class_name, package, class_id, node_type))

            graph.add_node(Node(
                id=class_id,
                label=class_name,
                type=node_type,
                repo=repo_name,
                file=rel,
                start_line=1,
                properties={
                    "package": package,
                    "annotations": self._annotations_before_class(clean),
                    "imports": self._imports(clean),
                    "fields": fields,
                    "folder_hint": self._folder_hint(rel),
                },
            ))
            graph.add_edge(Edge(source=repo_node_id, target=class_id, relation="CONTAINS"))

        # Pass 2: method and field nodes. Doing this before endpoints lets endpoint nodes
        # link to the exact handler method.
        for info in file_infos:
            methods = self._extract_methods(graph, repo_name, info.rel, info.clean_content, info.class_name, info.class_id)
            methods_by_class[info.class_name] = methods
            for method in methods:
                method_index[(info.class_name, method.name)] = method.method_id
            self._extract_field_nodes(graph, repo_name, info.rel, info.class_name, info.class_id, info.node_type, info.clean_content)

        # Pass 3: relationships.
        for info in file_infos:
            self._extract_structure_edges(graph, info, class_index)
            self._extract_repository_entity(graph, info.clean_content, info.class_id, class_index)
            self._extract_feign(graph, info.clean_content, info.class_id)
            self._extract_kafka(graph, repo_name, info.rel, info.clean_content, info.class_id)
            self._extract_endpoints(graph, repo_name, info.rel, info.clean_content, info.class_name, info.class_id, methods_by_class.get(info.class_name, []), class_index)
            self._extract_method_calls(graph, info.clean_content, info.class_name, info.class_id, class_index, method_index)

        graph.metadata.update({
            "extractor": "java_spring_fast_v2",
            "notes": [
                "Method-level REST endpoint extraction avoids class-level @RequestMapping false endpoints.",
                "For deeper production parsing, plug in JavaParser/tree-sitter while keeping the same graph schema.",
            ],
        })
        return graph

    def _class_name(self, content: str, file_path: Path) -> Optional[str]:
        m = re.search(r"\b(?:public\s+)?(class|interface|enum|record)\s+(\w+)", content)
        return m.group(2) if m else file_path.stem

    def _package_name(self, content: str) -> Optional[str]:
        m = re.search(r"^\s*package\s+([\w.]+)\s*;", content, flags=re.MULTILINE)
        return m.group(1) if m else None

    def _imports(self, content: str) -> List[str]:
        return re.findall(r"^\s*import\s+(?:static\s+)?([\w.*]+)\s*;", content, flags=re.MULTILINE)

    def _folder_hint(self, rel: str) -> Optional[str]:
        parts = [p.lower() for p in rel.split("/")]
        for key in ["controller", "controllers", "service", "services", "repository", "repositories", "entity", "entities", "dto", "dtos", "model", "models", "mapper", "mappers", "feign", "client", "clients", "config", "configuration", "constant", "constants"]:
            if key in parts:
                return key
        return None

    def _annotations_before_class(self, content: str) -> List[str]:
        class_match = re.search(r"\b(?:public\s+)?(class|interface|enum|record)\s+\w+", content)
        prefix = content[: class_match.start()] if class_match else content[:500]
        return [name for name, _ in self._find_annotations(prefix)]

    def _class_type(self, content: str, class_name: str, rel: str) -> str:
        lower_rel = rel.lower()
        if "@FeignClient" in content:
            return "FeignClient"
        if re.search(rf"\binterface\s+{re.escape(class_name)}\s+extends\s+[\w.]*Repository", content):
            return "Repository"
        if "@Mapper" in content or class_name.endswith("Mapper"):
            return "Mapper"
        if class_name.endswith(("Controller", "Resource")) or "/controller" in lower_rel or "/controllers" in lower_rel:
            return "Controller"
        if class_name.endswith(("ServiceImpl", "ManagerImpl")):
            return "ServiceImplementation"
        if class_name.endswith(("Service", "Manager")) or "/service" in lower_rel or "/services" in lower_rel:
            return "Service"
        if class_name.endswith(("Repository", "Dao", "DAO")) or "/repository" in lower_rel or "/repositories" in lower_rel:
            return "Repository"
        if class_name.endswith(("Entity",)) or "@Entity" in content or "@Table" in content or "/entity" in lower_rel or "/entities" in lower_rel:
            return "Entity"
        if class_name.endswith(("DTO", "Dto", "Request", "Response", "Payload", "Command", "Event")) or "/dto" in lower_rel or "/dtos" in lower_rel:
            return "DTO"
        if class_name.endswith(("Model", "VO", "Vo")) or "/model" in lower_rel or "/models" in lower_rel:
            return "Model"
        if class_name.endswith(("Config", "Configuration")) or "@Configuration" in content:
            return "Configuration"
        if class_name.endswith(("Constants", "Constant")) or "/constant" in lower_rel or "/constants" in lower_rel:
            return "Constant"
        for node_type, annotations in SPRING_TYPES:
            if any(a in content for a in annotations):
                return node_type
        return "JavaClass"

    def _extract_fields(self, content: str) -> List[Dict[str, object]]:
        fields: List[Dict[str, object]] = []
        field_pattern = re.compile(
            r"(?P<ann>(?:\s*@\w+(?:\([^)]*\))?\s*)*)"
            r"\b(?P<vis>private|protected|public)\s+"
            r"(?:(?:static|final|transient|volatile)\s+)*"
            r"(?P<type>[\w.$<>?,\s\[\]]+?)\s+"
            r"(?P<name>[a-zA-Z_]\w*)\s*(?:=|;)",
            flags=re.MULTILINE,
        )
        for m in field_pattern.finditer(content):
            type_name = " ".join(m.group("type").split())
            name = m.group("name")
            if name in {"if", "for", "while", "switch"} or "(" in type_name:
                continue
            fields.append({
                "name": name,
                "type": type_name,
                "annotations": [a for a, _ in self._find_annotations(m.group("ann") or "")],
                "line": line_no(content, m.start()),
            })
        return fields[:300]

    def _extract_field_nodes(self, graph: Graph, repo_name: str, rel: str, class_name: str, class_id: str, node_type: str, content: str) -> None:
        if node_type not in {"Entity", "DTO", "Model"}:
            return
        for field in self._extract_fields(content):
            field_id = stable_id(repo_name, rel, class_name, "field", str(field["name"]))
            graph.add_node(Node(
                id=field_id,
                label=f"{class_name}.{field['name']}",
                type="Field",
                repo=repo_name,
                file=rel,
                start_line=int(field.get("line") or 1),
                properties={"owner": class_name, **field},
            ))
            graph.add_edge(Edge(source=class_id, target=field_id, relation="DECLARES_FIELD"))

    def _method_defs(self, content: str, class_name: str, repo_name: str, rel: str) -> List[MethodInfo]:
        method_pattern = re.compile(
            r"(?P<ann>(?:^[ \t]*@\w+(?:\([^\n]*\))?\s*\n)*)"
            r"^[ \t]*(?P<vis>public|private|protected)\s+"
            r"(?:(?:static|final|synchronized|abstract|default)\s+)*"
            r"(?P<ret>[\w.$<>?,\s\[\]]+?)\s+"
            r"(?P<name>[a-zA-Z_]\w*)\s*\((?P<params>[^)]*)\)\s*(?:throws\s+[\w.,\s]+)?\s*\{",
            re.MULTILINE,
        )
        methods: List[MethodInfo] = []
        for m in method_pattern.finditer(content):
            method_name = m.group("name")
            if method_name in {class_name, "if", "for", "while", "switch", "catch", "return", "new"}:
                continue
            start = m.start()
            end_index = self._find_matching_brace(content, m.end() - 1)
            start_line = line_no(content, start)
            end_line = line_no(content, end_index) if end_index else None
            method_id = stable_id(repo_name, rel, class_name, method_name, str(start_line))
            methods.append(MethodInfo(
                name=method_name,
                return_type=" ".join(m.group("ret").split()),
                params=" ".join(m.group("params").split()),
                annotations_block=m.group("ann") or "",
                start_index=start,
                start_line=start_line,
                end_line=end_line,
                method_id=method_id,
            ))
        return methods

    def _extract_methods(self, graph: Graph, repo_name: str, rel: str, content: str, class_name: str, class_id: str) -> List[MethodInfo]:
        methods = self._method_defs(content, class_name, repo_name, rel)
        for method in methods:
            graph.add_node(Node(
                id=method.method_id,
                label=f"{class_name}.{method.name}()",
                type="Method",
                repo=repo_name,
                file=rel,
                start_line=method.start_line,
                end_line=method.end_line,
                properties={
                    "return_type": method.return_type,
                    "params": method.params,
                    "annotations": [a for a, _ in self._find_annotations(method.annotations_block)],
                },
            ))
            graph.add_edge(Edge(source=class_id, target=method.method_id, relation="DECLARES_METHOD"))
        return methods

    def _extract_structure_edges(self, graph: Graph, info: JavaFileInfo, class_index: Dict[str, str]) -> None:
        content = info.clean_content
        impl = re.search(r"\bimplements\s+([\w.,\s<>]+)", content)
        if impl:
            for name in re.findall(r"\b[A-Z]\w+\b", impl.group(1)):
                target = class_index.get(name)
                if target:
                    graph.add_edge(Edge(source=info.class_id, target=target, relation="IMPLEMENTS"))

        ext = re.search(r"\bextends\s+([\w.<>?,\s]+)", content)
        if ext:
            for name in re.findall(r"\b[A-Z]\w+\b", ext.group(1)):
                target = class_index.get(name)
                if target:
                    graph.add_edge(Edge(source=info.class_id, target=target, relation="EXTENDS"))

        dep_vars = self._dependency_variables(content, info.class_name, class_index)
        for var_name, dep_type in dep_vars.items():
            target = class_index.get(dep_type)
            if target and dep_type != info.class_name:
                graph.add_edge(Edge(source=info.class_id, target=target, relation="USES", properties={"variable": var_name}))

        for name, target in class_index.items():
            if name == info.class_name:
                continue
            if re.search(rf"\b{re.escape(name)}\b", content):
                reln = "USES_DTO" if name.endswith(("DTO", "Dto", "Request", "Response")) else "REFERENCES"
                graph.add_edge(Edge(source=info.class_id, target=target, relation=reln, confidence="INFERRED"))

    def _dependency_variables(self, content: str, class_name: str, class_index: Dict[str, str]) -> Dict[str, str]:
        dep_vars: Dict[str, str] = {}
        # Fields: private final CustomerService customerService;
        for type_name, var in re.findall(r"\b(?:private|protected|public)\s+(?:final\s+)?([A-Z]\w+)\s+(\w+)\s*(?:;|=)", content):
            if type_name in class_index:
                dep_vars[var] = type_name
        # Constructor params: CustomerController(CustomerService customerService)
        ctor = re.search(rf"\b{re.escape(class_name)}\s*\(([^)]*)\)", content, flags=re.DOTALL)
        if ctor:
            for type_name, var in re.findall(r"\b([A-Z]\w+)\s+(\w+)\b", ctor.group(1)):
                if type_name in class_index:
                    dep_vars[var] = type_name
        return dep_vars

    def _extract_endpoints(self, graph: Graph, repo_name: str, rel: str, content: str, class_name: str, class_id: str, methods: List[MethodInfo], class_index: Dict[str, str]) -> None:
        if not self._is_web_class(content):
            return

        class_annotation_block = self._class_annotation_block(content)
        class_path = self._mapping_path_from_annotations(class_annotation_block, preferred="RequestMapping") or ""

        for method in methods:
            annotations = self._find_annotations(method.annotations_block)
            mapping_annotations = [(name, args) for name, args in annotations if name in MAPPING_ANNOTATIONS]
            if not mapping_annotations:
                continue
            for ann, args in mapping_annotations:
                endpoint_path = self._path_from_args(args)
                http_method = HTTP_ANNOTATION_TO_METHOD.get(ann, "ANY")
                if ann == "RequestMapping":
                    http_method = self._http_method_from_request_mapping(args) or "ANY"
                full_path = self._join_paths(class_path, endpoint_path)
                endpoint_label = f"{http_method} {full_path or '/'}"
                endpoint_id = stable_id(repo_name, rel, "endpoint", http_method, full_path, method.name)
                graph.add_node(Node(
                    id=endpoint_id,
                    label=endpoint_label,
                    type="RestEndpoint" if self._is_controller(content) else "FeignEndpoint",
                    repo=repo_name,
                    file=rel,
                    start_line=method.start_line,
                    properties={
                        "http_method": http_method,
                        "path": full_path,
                        "handler": method.name,
                        "params": method.params,
                        "owner": class_name,
                    },
                ))
                relation = "EXPOSES" if self._is_controller(content) else "CALLS_ENDPOINT"
                graph.add_edge(Edge(source=class_id, target=endpoint_id, relation=relation))
                graph.add_edge(Edge(source=endpoint_id, target=method.method_id, relation="HANDLED_BY" if relation == "EXPOSES" else "DECLARED_BY"))
                self._link_endpoint_payload_types(graph, endpoint_id, method, class_index)

    def _link_endpoint_payload_types(self, graph: Graph, endpoint_id: str, method: MethodInfo, class_index: Dict[str, str]) -> None:
        payload_text = f"{method.return_type} {method.params}"
        for type_name in sorted(set(re.findall(r"\b[A-Z]\w+\b", payload_text))):
            target = class_index.get(type_name)
            if not target:
                continue
            relation = "USES_DTO" if type_name.endswith(("DTO", "Dto", "Request", "Response", "Payload", "Command")) else "REFERENCES"
            graph.add_edge(Edge(
                source=endpoint_id,
                target=target,
                relation=relation,
                confidence="INFERRED",
                properties={"source": "method signature", "method": method.name},
            ))

    def _is_controller(self, content: str) -> bool:
        return "@RestController" in content or "@Controller" in content

    def _is_web_class(self, content: str) -> bool:
        return self._is_controller(content) or "@FeignClient" in content

    def _class_annotation_block(self, content: str) -> str:
        class_match = re.search(r"\b(?:public\s+)?(?:class|interface|enum|record)\s+\w+", content)
        return content[: class_match.start()] if class_match else content[:1000]

    def _mapping_path_from_annotations(self, annotations_block: str, preferred: str = "RequestMapping") -> Optional[str]:
        for name, args in self._find_annotations(annotations_block):
            if name == preferred:
                return self._path_from_args(args)
        return None

    def _find_annotations(self, text: str) -> List[Tuple[str, str]]:
        annotations: List[Tuple[str, str]] = []
        i = 0
        while i < len(text):
            at = text.find("@", i)
            if at < 0:
                break
            m = re.match(r"@(\w+)", text[at:])
            if not m:
                i = at + 1
                continue
            name = m.group(1)
            pos = at + len(name) + 1
            args = ""
            while pos < len(text) and text[pos].isspace():
                pos += 1
            if pos < len(text) and text[pos] == "(":
                end = self._find_matching_paren(text, pos)
                if end is not None:
                    args = text[pos + 1:end]
                    pos = end + 1
            annotations.append((name, args))
            i = pos
        return annotations

    def _find_matching_paren(self, text: str, open_index: int) -> Optional[int]:
        depth = 0
        in_string: Optional[str] = None
        escape = False
        for i in range(open_index, len(text)):
            ch = text[i]
            if in_string:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == in_string:
                    in_string = None
                continue
            if ch in {'"', "'"}:
                in_string = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return i
        return None

    def _find_matching_brace(self, text: str, open_index: int) -> Optional[int]:
        depth = 0
        in_string: Optional[str] = None
        escape = False
        for i in range(open_index, len(text)):
            ch = text[i]
            if in_string:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == in_string:
                    in_string = None
                continue
            if ch in {'"', "'"}:
                in_string = ch
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return i
        return None

    def _path_from_args(self, args: str) -> str:
        if not args:
            return ""
        # path = "/x", value = "/x", @GetMapping("/x"), path = {"/x", "/y"}
        m = re.search(r"(?:value\s*=\s*|path\s*=\s*)?\{?\s*[\"']([^\"']+)[\"']", args, flags=re.DOTALL)
        return self._normalize_endpoint_path(m.group(1)) if m else ""

    def _http_method_from_request_mapping(self, args: str) -> Optional[str]:
        m = re.search(r"method\s*=\s*(?:RequestMethod\.)?(GET|POST|PUT|DELETE|PATCH)", args)
        if m:
            return m.group(1).upper()
        m = re.search(r"RequestMethod\.(GET|POST|PUT|DELETE|PATCH)", args)
        return m.group(1).upper() if m else None

    def _normalize_endpoint_path(self, path: str) -> str:
        path = (path or "").strip()
        if not path:
            return ""
        path = re.sub(r"\s+", "", path)
        if not path.startswith("/"):
            path = "/" + path
        path = re.sub(r"/{2,}", "/", path)
        return path.rstrip("/") if path != "/" else "/"

    def _join_paths(self, a: str, b: str) -> str:
        a = self._normalize_endpoint_path(a)
        b = self._normalize_endpoint_path(b)
        parts = [x.strip("/") for x in [a, b] if x and x != "/"]
        if not parts:
            return "/"
        return "/" + "/".join(parts)

    def _extract_repository_entity(self, graph: Graph, content: str, class_id: str, class_index: Dict[str, str]) -> None:
        m = re.search(r"extends\s+[\w.]*Repository\s*<\s*([\w.]+)\s*,", content)
        if m:
            entity = m.group(1).split(".")[-1]
            target = class_index.get(entity)
            if target:
                graph.add_edge(Edge(source=class_id, target=target, relation="MANAGES_ENTITY"))

    def _extract_feign(self, graph: Graph, content: str, class_id: str) -> None:
        m = re.search(r"@FeignClient\s*\(([^)]*)\)", content, flags=re.DOTALL)
        if not m:
            return
        args = m.group(1)
        name = self._named_arg(args, "name") or self._named_arg(args, "value") or self._literal_arg(args)
        url = self._named_arg(args, "url")
        for node in graph.nodes:
            if node.id == class_id:
                node.type = "FeignClient"
                node.properties.update({"feign_name": name, "url": url})
                break

    def _named_arg(self, args: str, key: str) -> Optional[str]:
        m = re.search(rf"{key}\s*=\s*[\"']([^\"']+)[\"']", args)
        return m.group(1) if m else None

    def _literal_arg(self, args: str) -> Optional[str]:
        m = re.search(r"[\"']([^\"']+)[\"']", args)
        return m.group(1) if m else None

    def _extract_kafka(self, graph: Graph, repo_name: str, rel: str, content: str, class_id: str) -> None:
        for m in re.finditer(r"@KafkaListener\s*\(([^)]*)\)", content, flags=re.DOTALL):
            args = m.group(1)
            topics = re.findall(r"[\"']([^\"']+)[\"']", args)
            for topic in topics:
                if topic.startswith("$"):
                    continue
                topic_id = stable_id(repo_name, "kafka", topic)
                graph.add_node(Node(id=topic_id, label=topic, type="KafkaTopic", repo=repo_name, file=rel, properties={"topic": topic}))
                graph.add_edge(Edge(source=class_id, target=topic_id, relation="CONSUMES_TOPIC"))

        for m in re.finditer(r"\.send\s*\(\s*[\"']([^\"']+)[\"']", content):
            topic = m.group(1)
            topic_id = stable_id(repo_name, "kafka", topic)
            graph.add_node(Node(id=topic_id, label=topic, type="KafkaTopic", repo=repo_name, file=rel, properties={"topic": topic}))
            graph.add_edge(Edge(source=class_id, target=topic_id, relation="PUBLISHES_TOPIC", confidence="INFERRED"))

    def _extract_method_calls(self, graph: Graph, content: str, class_name: str, class_id: str, class_index: Dict[str, str], method_index: Dict[Tuple[str, str], str]) -> None:
        dep_vars = self._dependency_variables(content, class_name, class_index)
        for var, method_name in re.findall(r"\b(\w+)\s*\.\s*(\w+)\s*\(", content):
            dep_type = dep_vars.get(var)
            if not dep_type:
                continue
            target_method = method_index.get((dep_type, method_name))
            if target_method:
                graph.add_edge(Edge(source=class_id, target=target_method, relation="CALLS_METHOD", confidence="INFERRED", properties={"via": var}))

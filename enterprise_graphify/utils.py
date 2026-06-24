from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List


SKIP_DIRS = {
    ".git", ".idea", ".vscode", "target", "build", "dist", "node_modules",
    ".angular", ".gradle", "coverage", "out", "bin", "__pycache__", ".next",
    ".nuxt", ".cache", "vendor", ".mvn", "generated-sources", "generated",
}

SKIP_FILE_SUFFIXES = {".map", ".class", ".jar", ".war", ".ear", ".png", ".jpg", ".jpeg", ".gif", ".ico"}


def stable_id(*parts: str) -> str:
    raw = "::".join(p or "" for p in parts)
    digest = hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()[:12]
    safe = re.sub(r"[^a-zA-Z0-9_.:-]+", "_", raw)[:120]
    return f"{safe}:{digest}"


def iter_files(root: Path, suffixes: Iterable[str], max_file_bytes: int | None = None) -> Iterator[Path]:
    """Memory-safe repo iterator for large enterprise repos.

    Skips build outputs, dependency folders, generated folders, binary artifacts, and
    optionally very large files. It uses os.walk so entire directory trees can be
    pruned before traversal, which matters for large Angular repos.
    """
    suffixes = {s.lower() for s in suffixes}
    root = root.resolve()
    if max_file_bytes is None:
        env_value = os.getenv("ENTERPRISE_GRAPHIFY_MAX_FILE_BYTES", "2500000")
        max_file_bytes = int(env_value) if env_value.isdigit() else 2_500_000

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for filename in filenames:
            path = Path(dirpath) / filename
            lower = filename.lower()
            if path.suffix.lower() not in suffixes:
                continue
            if path.suffix.lower() in SKIP_FILE_SUFFIXES:
                continue
            if lower.endswith((".min.js", ".min.css", ".bundle.js")):
                continue
            try:
                if max_file_bytes and path.stat().st_size > max_file_bytes:
                    continue
            except OSError:
                continue
            yield path


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="ignore")


def line_no(content: str, index: int) -> int:
    return content.count("\n", 0, index) + 1


def write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def load_json(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def split_identifier(text: str) -> str:
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text or "")
    text = text.replace("_", " ").replace("-", " ").replace("/", " ").replace(".", " ")
    return text


def tokenize(text: str) -> List[str]:
    expanded = split_identifier(text)
    return [t.lower() for t in re.findall(r"[A-Za-z][A-Za-z0-9]{1,}", expanded)]


def normalize_path(root: Path, file_path: Path) -> str:
    try:
        return str(file_path.relative_to(root)).replace("\\", "/")
    except ValueError:
        return str(file_path).replace("\\", "/")


def strip_comments_light(content: str) -> str:
    # Keeps line count roughly stable by replacing comment content, not deleting entire code blocks.
    content = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), content, flags=re.DOTALL)
    content = re.sub(r"//.*", "", content)
    return content

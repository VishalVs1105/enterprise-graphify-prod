from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path

KIND_PATTERN = {
    "TypeScriptClass": r"\bclass\s+{name}\b",
    "AngularComponent": r"\bclass\s+{name}\b",
    "AngularService": r"\bclass\s+{name}\b",
    "AngularModule": r"\bclass\s+{name}\b",
    "AngularGuard": r"\bclass\s+{name}\b",
    "AngularInterceptor": r"\bclass\s+{name}\b",
    "TypeScriptInterface": r"\binterface\s+{name}\b",
    "TypeScriptFunction": r"\bfunction\s+{name}\b",
    "TypeScriptTypeAlias": r"\btype\s+{name}\b\s*=",
    "TypeScriptEnum": r"\benum\s+{name}\b",
}


def load_graph(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Audit Angular graph symbol correctness")
    parser.add_argument("--graph", required=True)
    parser.add_argument("--repo-root", required=True)
    parser.add_argument("--csv", help="Optional CSV output for mismatches")
    args = parser.parse_args()

    graph = load_graph(Path(args.graph))
    root = Path(args.repo_root)
    nodes = graph.get("nodes", [])

    checked = 0
    matched = 0
    mismatches = []
    missing_line = 0
    missing_file = 0
    by_type = {}

    for n in nodes:
        t = n.get("type")
        by_type[t] = by_type.get(t, 0) + 1
        if t not in KIND_PATTERN:
            continue
        checked += 1
        label = n.get("label") or ""
        rel = n.get("file") or ""
        if n.get("start_line") is None or n.get("end_line") is None:
            missing_line += 1
        path = root / rel
        if not path.exists():
            missing_file += 1
            mismatches.append({"type": t, "label": label, "file": rel, "reason": "file missing"})
            continue
        content = path.read_text(encoding="utf-8", errors="ignore")
        pattern = KIND_PATTERN[t].format(name=re.escape(label))
        if re.search(pattern, content):
            matched += 1
        else:
            mismatches.append({"type": t, "label": label, "file": rel, "reason": "declaration not found"})

    print(f"Graph: {args.graph}")
    print(f"Nodes: {len(nodes)}")
    print("Top node types:")
    for k, v in sorted(by_type.items(), key=lambda kv: kv[1], reverse=True)[:20]:
        print(f"  {k}: {v}")
    print(f"Checked declaration nodes: {checked}")
    print(f"Matched declarations: {matched}")
    precision = (matched / checked * 100) if checked else 100.0
    print(f"Declaration precision: {precision:.2f}%")
    print(f"Missing start/end line among checked nodes: {missing_line}")
    print(f"Missing files among checked nodes: {missing_file}")
    print(f"Mismatches: {len(mismatches)}")

    if args.csv:
        out = Path(args.csv)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=["type", "label", "file", "reason"])
            writer.writeheader()
            writer.writerows(mismatches)
        print(f"Mismatch CSV written: {out}")


if __name__ == "__main__":
    main()

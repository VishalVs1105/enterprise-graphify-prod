from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from enterprise_graphify.utils import write_json


def slugify(text: str, max_len: int = 64) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    return (slug[:max_len] or "requirement").strip("-")


def build_copilot_pack(impact: Dict, out_dir: Path, source_graph: Optional[Path] = None, install_in_repo: Optional[Path] = None) -> Dict:
    """Create a GitHub Copilot-ready deterministic context pack.

    This does not call any LLM. The generated Markdown files are intended to be
    attached/pasted into Copilot Chat/agent mode or committed as repo instructions.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    write_json(out_dir / "impact.json", impact)
    if source_graph and source_graph.exists():
        shutil.copy2(source_graph, out_dir / "enterprise.graph.json")

    files = _impacted_files(impact)
    (out_dir / "impacted-files.txt").write_text("\n".join(files) + "\n", encoding="utf-8")
    (out_dir / "COPILOT_CONTEXT.md").write_text(_context_md(impact), encoding="utf-8")
    (out_dir / "copilot-implementation.prompt.md").write_text(_prompt_md(impact), encoding="utf-8")
    (out_dir / "JIRA_STORY_DRAFTS.md").write_text(_jira_md(impact), encoding="utf-8")
    (out_dir / "copilot-instructions.md").write_text(_repo_instructions_md(), encoding="utf-8")

    installed = None
    if install_in_repo:
        target_dir = install_in_repo / ".github"
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / "copilot-instructions.md"
        target.write_text(_repo_instructions_md(), encoding="utf-8")
        prompts_dir = target_dir / "prompts"
        prompts_dir.mkdir(exist_ok=True)
        prompt_target = prompts_dir / "enterprise-impact-implementation.prompt.md"
        prompt_target.write_text(_prompt_md(impact), encoding="utf-8")
        installed = {"instructions": str(target), "prompt": str(prompt_target)}

    return {
        "pack_dir": str(out_dir),
        "files": [str(p) for p in out_dir.iterdir() if p.is_file()],
        "impacted_file_count": len(files),
        "installed_in_repo": installed,
    }


def _impacted_files(impact: Dict) -> List[str]:
    files = []
    for repo, nodes in impact.get("impacted_nodes_by_repo", {}).items():
        for n in nodes:
            f = n.get("file")
            if f:
                item = f"{repo}:{f}"
                if item not in files:
                    files.append(item)
    return sorted(files)


def _context_md(impact: Dict) -> str:
    lines = [
        "# Enterprise Graphify Copilot Context",
        "",
        "> Generated deterministically from the enterprise impact graph. No LLM reasoning was used by Enterprise Graphify.",
        "",
        "## Requirement",
        "",
        impact.get("requirement", ""),
        "",
        "## Impacted repositories",
        "",
    ]
    for repo in impact.get("impacted_repositories", []):
        lines.append(f"- `{repo}`")

    lines.extend(["", "## Impacted files and symbols", ""])
    for repo, nodes in impact.get("impacted_nodes_by_repo", {}).items():
        lines.append(f"### {repo}")
        for n in nodes[:120]:
            file_part = n.get("file") or ""
            line_part = f":{n.get('start_line')}" if n.get("start_line") else ""
            lines.append(f"- `{n.get('type')}` **{n.get('label')}** — `{file_part}{line_part}`")
        lines.append("")

    lines.extend(["## Retrieved code evidence", ""])
    for c in impact.get("rag_matches", [])[:40]:
        file = c.get("file") or ""
        start = c.get("start_line") if c.get("start_line") is not None else ""
        end = c.get("end_line") if c.get("end_line") is not None else ""
        lines.append(f"### {c.get('repo')} / {file}:{start}-{end}")
        lines.append(f"Type: `{c.get('chunk_type')}` / `{c.get('type')}`")
        lines.append(f"Matched terms: `{', '.join(c.get('matched_terms') or [])}`")
        # impact.json stores compact retrieved content under preview to keep the file size bounded.
        # Older impact files may contain text instead, so support both keys.
        text = c.get("preview") or c.get("text") or ""
        if len(text) > 3500:
            text = text[:3500] + "\n...truncated..."
        lines.append("```text")
        lines.append(text)
        lines.append("```")
        lines.append("")

    paths = impact.get("evidence_paths") or []
    if paths:
        lines.extend(["## Graph evidence paths", ""])
        for idx, p in enumerate(paths[:30], start=1):
            start = p.get("start", {})
            target = p.get("target", {})
            lines.append(f"### Path {idx}: {start.get('label')} → {target.get('label')}")
            for step in p.get("readable_path", []):
                lines.append(f"- {step}")
            lines.append("")

    lines.extend(["## Graph evidence edges", ""])
    for e in impact.get("evidence_edges", [])[:120]:
        lines.append(f"- `{e.get('source')}` --{e.get('relation')}--> `{e.get('target')}`")
    return "\n".join(lines).strip() + "\n"


def _prompt_md(impact: Dict) -> str:
    req = impact.get("requirement", "")
    files = _impacted_files(impact)
    file_block = "\n".join(f"- {f}" for f in files[:150])
    return f"""# Enterprise Impact Implementation Prompt

You are working on an enterprise codebase. Use the attached/generated `COPILOT_CONTEXT.md` and the impacted files below as the primary implementation context.

## Requirement

{req}

## Rules

1. Do not randomly scan the full repository first. Start from the impacted files and symbols listed below.
2. Validate the graph result by opening the impacted controller/API/service/component files.
3. Keep changes minimal and aligned with the existing coding style.
4. For Spring Boot, check Controller -> DTO/Entity -> Service/ServiceImpl -> Repository -> Mapper -> Feign/Kafka impact.
5. For Angular, check route/component -> service -> API call -> form validation/error handling impact.
6. Add or update tests for changed behavior.
7. Do not invent files. If a required class is missing, search by exact symbol/API path before creating new files.
8. Mention any API contract, database migration, backward compatibility, and regression-test impact.

## Impacted files

{file_block}

## Task for Copilot

Create an implementation plan first. Then make code changes repo by repo. After changes, list tests to run and risk areas.
"""


def _jira_md(impact: Dict) -> str:
    lines = ["# Jira Story Drafts", ""]
    for story in impact.get("jira_story_drafts", []):
        lines.append(f"## {story.get('summary')}")
        lines.append("")
        lines.append(story.get("description", ""))
        lines.append("")
        lines.append("### Acceptance Criteria")
        for ac in story.get("acceptance_criteria", []):
            lines.append(f"- {ac}")
        lines.append("")
        labels = ", ".join(story.get("labels", []))
        lines.append(f"Labels: `{labels}`")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def _repo_instructions_md() -> str:
    return """# Copilot Instructions - Enterprise Graphify

Use Enterprise Graphify impact outputs as the source of implementation context.

When a requirement is provided with `COPILOT_CONTEXT.md` or `copilot-implementation.prompt.md`:

- Start from the impacted files, APIs, services, DTOs, entities, repositories, Angular services, and Angular components listed in the context.
- Validate the graph by opening the referenced files before editing.
- Keep the change set small and business-flow focused.
- For Spring Boot changes, trace Controller -> Method -> Service/ServiceImpl -> Repository -> Entity/DTO/Mapper -> Feign/Kafka where applicable.
- For Angular changes, trace Route/Component -> Service -> HttpClient API call -> validation/error display.
- Do not invent class names, endpoints, DTOs, or database objects that are not present in the repository. Search by exact symbol or endpoint first.
- Add or update tests for changed service logic, validation, API responses, and UI behavior.
- Report risks, regression areas, API contract impact, migration impact, and test commands.
"""

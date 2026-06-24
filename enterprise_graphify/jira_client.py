from __future__ import annotations

import os
from typing import Dict, List

import requests
from dotenv import load_dotenv

load_dotenv()


def create_jira_issue(story: Dict, project_key: str | None = None, issue_type: str | None = None) -> Dict:
    base_url = os.getenv("JIRA_BASE_URL")
    email = os.getenv("JIRA_EMAIL")
    token = os.getenv("JIRA_API_TOKEN")
    project_key = project_key or os.getenv("JIRA_PROJECT_KEY")
    issue_type = issue_type or os.getenv("JIRA_ISSUE_TYPE", "Story")

    missing = [name for name, value in {
        "JIRA_BASE_URL": base_url,
        "JIRA_EMAIL": email,
        "JIRA_API_TOKEN": token,
        "JIRA_PROJECT_KEY": project_key,
    }.items() if not value]
    if missing:
        raise RuntimeError(f"Missing Jira environment variables: {', '.join(missing)}")

    body_text = story.get("description", "") + "\n\nAcceptance Criteria:\n" + "\n".join(
        f"- {x}" for x in story.get("acceptance_criteria", [])
    )

    payload = {
        "fields": {
            "project": {"key": project_key},
            "summary": story["summary"][:255],
            "description": _adf_doc(body_text),
            "issuetype": {"name": issue_type},
            "labels": story.get("labels", [])[:10],
        }
    }

    response = requests.post(
        f"{base_url.rstrip('/')}/rest/api/3/issue",
        json=payload,
        auth=(email, token),
        headers={"Accept": "application/json", "Content-Type": "application/json"},
        timeout=30,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"Jira create issue failed: {response.status_code} {response.text}")
    return response.json()


def create_issues_from_impact(impact: Dict, project_key: str | None = None, issue_type: str | None = None) -> List[Dict]:
    return [create_jira_issue(story, project_key, issue_type) for story in impact.get("jira_story_drafts", [])]


def _adf_doc(text: str) -> Dict:
    # Jira Cloud v3 expects Atlassian Document Format for rich text fields.
    paragraphs = []
    for line in text.splitlines():
        paragraphs.append({
            "type": "paragraph",
            "content": [{"type": "text", "text": line or " "}],
        })
    return {"type": "doc", "version": 1, "content": paragraphs or [{"type": "paragraph", "content": []}]}

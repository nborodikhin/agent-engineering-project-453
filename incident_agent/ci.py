"""Read CI results for a previously published commit."""

from urllib.parse import urlsplit

import httpx2

from incident_agent.publication import (
    COMMIT_SHA,
    GITHUB_API,
    REPOSITORY_NAME,
    github_token,
)


def check_ci(github, commit_sha):
    if not isinstance(commit_sha, str) or not COMMIT_SHA.fullmatch(commit_sha):
        return {"stop": "STATE_PR_REQUIRED"}
    repository = github.get("repository") if isinstance(github, dict) else None
    if not isinstance(repository, str) or not REPOSITORY_NAME.fullmatch(repository):
        return {"stop": "GITHUB_TARGET_DENIED"}
    if repository.casefold() == "hexlet-components/incident-lab":
        return {"stop": "GITHUB_TARGET_DENIED"}
    base = github.get("apiBase", GITHUB_API)
    if not isinstance(base, str):
        return {"stop": "INVALID_GITHUB_API_BASE"}
    try:
        parsed = urlsplit(base)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.query or parsed.fragment:
            return {"stop": "INVALID_GITHUB_API_BASE"}
    except ValueError:
        return {"stop": "INVALID_GITHUB_API_BASE"}
    headers = {"Accept": "application/vnd.github+json"}
    if "apiBase" not in github:
        token = github_token()
        if not token:
            return {"stop": "GITHUB_TOKEN_REQUIRED"}
        headers["Authorization"] = f"Bearer {token}"
    try:
        with httpx2.Client(headers=headers, timeout=10, follow_redirects=False) as client:
            response = client.get(f"{base.rstrip('/')}/repos/{repository}/commits/{commit_sha}/check-runs")
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise TypeError("Malformed check response")
            runs = payload.get("check_runs", [])
        if not isinstance(runs, list):
            raise TypeError("Malformed check runs")
        selected = {run.get("name"): run for run in runs if isinstance(run, dict)
                    and run.get("name") in {"check", "lint"}}
        url = next((run.get("html_url") for run in selected.values() if run.get("html_url")), None)
        if any(run.get("status") == "completed" and run.get("conclusion") not in ("success", None)
               for run in selected.values()):
            return {"stop": "CI_FAILED", "ciStatus": "failure", "ciUrl": url}
        if all(name in selected and selected[name].get("status") == "completed"
               and selected[name].get("conclusion") == "success" for name in ("check", "lint")):
            return {"stop": "PR_OPENED", "ciStatus": "success", "ciUrl": url}
    except (httpx2.HTTPError, ValueError, TypeError):
        url = None
    return {"stop": "CI_PENDING", "ciStatus": "pending", "ciUrl": url}

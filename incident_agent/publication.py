import os
import re
import subprocess
from urllib.parse import quote, urlsplit

import httpx2

from incident_agent.reports import Report, validate_report

GITHUB_API = "https://api.github.com"
REPOSITORY_NAME = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
COMMIT_SHA = re.compile(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})")


def github_token():
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        return token
    try:
        return subprocess.check_output(["gh", "auth", "token", "--hostname", "github.com"],
                                       stderr=subprocess.DEVNULL, text=True, timeout=10).strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def issue_body(report: Report, evidence: dict, repository: str, marker: str) -> str:
    event_anchors = {
        item["id"]: f"event-evidence-{number}"
        for number, item in enumerate(evidence.values(), start=1)
        if item["kind"] == "event"
    }

    def format_ref(ref):
        anchor = event_anchors.get(ref)
        return f"[`{ref}`](#{anchor})" if anchor else f"`{ref}`"

    decision = (
        "Нужен дополнительный контекст"
        if report.decision == "needs_context"
        else "Можно готовить исправление"
    )
    lines = [marker, "", "## Решение", decision, "", "## Факты"]
    for fact in report.facts:
        refs = ", ".join(map(format_ref, fact.refs))
        lines.append(f"- {fact.claim} ({refs})")

    if report.hypotheses:
        lines.extend(["", "## Гипотезы"])
        for hypothesis in report.hypotheses:
            refs = ", ".join(map(format_ref, hypothesis.refs))
            lines.append(f"- {hypothesis.claim} ({refs})")
            lines.append(f"  Проверка — {hypothesis.check}")
    if report.questions:
        lines.extend(["", "## Вопросы", *[f"- {question}" for question in report.questions]])
    lines.extend(["", "## Следующее действие", report.action, "", "## Свидетельства"])

    release = None
    for item in evidence.values():
        if item["kind"] == "event":
            anchor = event_anchors[item["id"]]
            lines.append(f'- <a name="{anchor}"></a>Событие `{item["id"]}`')
            value = item.get("value")
            if isinstance(value, dict) and isinstance(value.get("release"), str):
                release = value["release"]

    for ref, item in evidence.items():
        if item["kind"] != "source":
            continue
        lines.append(f"- Исходник `{ref}`")
        source = re.fullmatch(r"source:(.+):([1-9][0-9]*)-([1-9][0-9]*):[^:]+", ref)
        if source and release and COMMIT_SHA.fullmatch(release):
            path, start, end = source.groups()
            end_line = int(end)
            value = item.get("value")
            source_lines = value.get("lines") if isinstance(value, dict) else None
            if isinstance(source_lines, list) and source_lines:
                end_line = min(end_line, int(start) + len(source_lines) - 1)
            url = f"https://github.com/{repository}/blob/{release}/{quote(path)}#L{start}-L{end_line}"
            lines[-1] += f" ([строки {start}–{end_line}]({url}))"

    return "\n".join(lines)


def issue_details(issue):
    number = issue["number"]
    url = issue["html_url"]
    if type(number) is not int or number <= 0 or not isinstance(url, str) or not url:
        raise ValueError("Malformed issue response")
    return {"issueNumber": number, "issueUrl": url}


def find_issue(client, endpoint, marker):
    page = 1
    while True:
        response = client.get(endpoint, params={"state": "all", "per_page": 100, "page": page})
        response.raise_for_status()
        issues = response.json()
        if not isinstance(issues, list):
            raise TypeError("Malformed issue list")
        for issue in issues:
            if not isinstance(issue, dict) or "pull_request" in issue:
                continue
            body = issue.get("body")
            if isinstance(body, str) and body.partition("\n")[0].rstrip() == marker:
                return issue_details(issue)
        if not response.links.get("next") and len(issues) < 100:
            return None
        page += 1


def publish_issue(publication_input):
    github = publication_input.get("github")
    repository = github.get("repository") if isinstance(github, dict) else None
    if (
        not isinstance(repository, str)
        or not REPOSITORY_NAME.fullmatch(repository)
        or any(component in {".", ".."} for component in repository.split("/"))
        or repository.casefold() == "hexlet-components/incident-lab"
    ):
        return {"error": "GITHUB_TARGET_DENIED"}

    key = publication_input.get("incidentKey")
    report_input = publication_input.get("report")
    items = publication_input.get("evidence")
    if not isinstance(key, str) or not key.strip() or not isinstance(report_input, dict):
        return {"error": "INVALID_REPORT"}
    if not isinstance(items, list) or not all(
        isinstance(item, dict) and isinstance(item.get("id"), str) and isinstance(item.get("kind"), str)
        for item in items
    ):
        return {"error": "UNKNOWN_EVIDENCE"}

    evidence = {item["id"]: item for item in items}
    report, error = validate_report(report_input, key, None, evidence)
    if error is not None:
        return {"error": error}

    headers = {"Accept": "application/vnd.github+json"}
    if "apiBase" in github:
        base_url = github["apiBase"]
        if not isinstance(base_url, str):
            return {"error": "INVALID_GITHUB_API_BASE"}
        try:
            address = urlsplit(base_url)
        except ValueError:
            return {"error": "INVALID_GITHUB_API_BASE"}
        if (
            address.scheme not in ("http", "https") or not address.hostname
            or address.username is not None or address.query or address.fragment
        ):
            return {"error": "INVALID_GITHUB_API_BASE"}
    else:
        base_url = GITHUB_API
        token = github_token()
        if not token:
            return {"error": "GITHUB_TOKEN_REQUIRED"}
        headers["Authorization"] = f"Bearer {token}"

    endpoint = f"{base_url.rstrip('/')}/repos/{repository}/issues"
    marker = f"<!-- incident-key: {quote(key, safe='')} -->"
    body = issue_body(report, evidence, repository, marker)
    with httpx2.Client(headers=headers, timeout=10, follow_redirects=False) as client:
        try:
            existing = find_issue(client, endpoint, marker)
        except (httpx2.HTTPError, httpx2.InvalidURL, ValueError, KeyError, TypeError):
            return {"error": "GITHUB_ISSUE_LOOKUP_FAILED"}
        if existing is not None:
            return existing

        try:
            response = client.post(endpoint, json={"title": report.title.strip(), "body": body})
            response.raise_for_status()
            return issue_details(response.json())
        except httpx2.HTTPStatusError as error:
            if error.response.status_code < 500:
                return {"error": "GITHUB_ISSUE_CREATE_FAILED"}
        except (httpx2.RequestError, ValueError, KeyError, TypeError):
            pass

        # A failed response can follow a successful write. Reconcile before another run can post.
        try:
            existing = find_issue(client, endpoint, marker)
        except (httpx2.HTTPError, ValueError, KeyError, TypeError):
            existing = None
        return existing if existing is not None else {"error": "GITHUB_ISSUE_CREATE_FAILED"}

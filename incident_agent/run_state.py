import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile


def state_path(value: str) -> Path:
    root = Path.cwd()
    path = Path(value).resolve()
    if not path.is_relative_to(root) or path == root or ".git" in path.relative_to(root).parts:
        raise ValueError("State path must be a file in the project.")
    return path


def state_identity(workflow_input: dict, key: str) -> dict:
    github = workflow_input.get("github")
    target = github.get("repository") if isinstance(github, dict) else None
    source = [workflow_input["repository"], target]
    serialized = json.dumps(source, sort_keys=True, separators=(",", ":")).encode()
    return {
        "repository": hashlib.sha256(serialized).hexdigest(),
        "incidentKey": key,
        "release": workflow_input["event"]["release"],
    }


def state_matches(path: Path, identity: dict) -> bool:
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return True
    except (ValueError, RecursionError):
        return False
    return isinstance(previous, dict) and all(previous.get(field) == value for field, value in identity.items())


def matching_state(path: Path, identity: dict) -> dict:
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    if isinstance(previous, dict) and all(previous.get(field) == value for field, value in identity.items()):
        return previous
    return {}


def safe_link(value: object, number_fields: tuple[str, ...], url_fields: tuple[str, ...]) -> dict | None:
    if not isinstance(value, dict):
        return None
    number = next((value[field] for field in number_fields if type(value.get(field)) is int), None)
    url = next((value[field] for field in url_fields if isinstance(value.get(field), str)), None)
    if not isinstance(url, str) or not url:
        return None
    return {"number": number, "url": url}


def save_state(path: Path, identity: dict, result: dict, *, stage="investigate", dry_run=False) -> None:
    tokens = [
        value for name in ("GITHUB_TOKEN", "GH_TOKEN", "OPENAI_API_KEY", "MODEL_API_KEY")
        if (value := os.environ.get(name))
    ]
    investigation = result.get("investigation", result.get("repair", {}))
    previous = matching_state(path, identity)
    trace = []
    for call in investigation.get("trace", []):
        outcome = call["result"]
        trace.append({
            "name": call["name"],
            "args": call["args"],
            "result": {
                **{field: outcome[field] for field in ("ok", "error", "truncated") if field in outcome},
                "evidenceIds": [item["id"] for item in outcome.get("evidence", ())],
            },
        })
    if not investigation and isinstance(previous.get("trace"), list):
        trace = previous["trace"]

    state = {
        **identity,
        "stage": stage,
        "stop": result.get("stop", result.get("error")),
        "updatedAt": datetime.now(UTC).isoformat(),
        "dryRun": dry_run,
        "trace": redact(trace, tokens),
        **{field: investigation[field] for field in ("calls", "turns", "inputTokens", "outputTokens", "costUsd")
           if field in investigation},
        **{field: result.get(field, previous.get(field)) for field in ("mode", "baseSha", "durationMs")
           if field in result or field in previous},
        **{field: result.get(field, previous.get(field)) for field in
           ("localCommitSha", "commitSha", "treeSha", "ciStatus", "ciUrl")
           if field in result or field in previous},
        **{field: result.get(field, previous.get(field)) for field in
           ("baseline", "baselineChecks", "regression", "checks", "verification", "failureLog", "changedTests", "workspacePath")
           if field in result or field in previous},
    }
    report = investigation.get("report")
    if not isinstance(report, dict):
        report = previous.get("report")
    if isinstance(report, dict):
        state["report"] = redact(report, tokens)

    publication = result.get("publication", previous.get("publication"))
    if publication is not None:
        issue = safe_link(publication, ("issueNumber", "number"), ("issueUrl", "url"))
        if issue is not None:
            state["publication"] = redact({"issueNumber": issue["number"], "issueUrl": issue["url"]}, tokens)

    previous_links = previous.get("links")
    if not isinstance(previous_links, dict):
        previous_links = {}
    issue_link = safe_link(publication, ("issueNumber", "number"), ("issueUrl", "url"))
    if issue_link is None:
        issue_link = safe_link(previous_links.get("issue"), ("number",), ("url",))
    pull_request = result.get("pullRequest", previous.get("pullRequest"))
    if pull_request is None and isinstance(publication, dict):
        pull_request = publication.get("pullRequest", publication)
    pull_request_link = safe_link(
        pull_request,
        ("pullRequestNumber", "prNumber", "number"),
        ("pullRequestUrl", "prUrl", "url"),
    ) or safe_link(previous_links.get("pullRequest"), ("number",), ("url",))
    state["links"] = redact({"issue": issue_link, "pullRequest": pull_request_link}, tokens)
    payload = json.dumps(redact(state, tokens), ensure_ascii=False, indent=2) + "\n"

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=".incident-state-", delete=False,
        ) as file:
            temporary = Path(file.name)
            file.write(payload)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def redact(value, tokens):
    if isinstance(value, str):
        for token in tokens:
            value = value.replace(token, "[redacted]")
    elif isinstance(value, dict):
        return {key: redact(item, tokens) for key, item in value.items()}
    elif isinstance(value, list):
        return [redact(item, tokens) for item in value]
    return value

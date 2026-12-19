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


def save_state(path: Path, identity: dict, result: dict) -> None:
    tokens = [
        value for name in ("GITHUB_TOKEN", "GH_TOKEN", "OPENAI_API_KEY", "MODEL_API_KEY")
        if (value := os.environ.get(name))
    ]
    investigation = result.get("investigation", {})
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

    state = {
        **identity,
        "stage": "investigate",
        "stop": result.get("stop", result.get("error")),
        "updatedAt": datetime.now(UTC).isoformat(),
        "trace": redact(trace, tokens),
        **{field: investigation[field] for field in ("calls", "turns", "inputTokens", "outputTokens", "costUsd")
           if field in investigation},
        **{field: result[field] for field in ("mode", "baseSha", "publication", "durationMs") if field in result},
    }
    if "publication" in state:
        state["publication"] = redact(state["publication"], tokens)
    payload = json.dumps(state, ensure_ascii=False, indent=2) + "\n"

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=Path.cwd(), prefix=".incident-state-", delete=False,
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

from pathlib import PureWindowsPath
from time import monotonic

from incident_agent.incidents import incident_key
from incident_agent.investigation import investigate
from incident_agent.publication import publish_issue
from incident_agent.run_state import (
    save_state,
    state_identity,
    state_matches,
    state_path,
)


def run_workflow(workflow_input):
    if not isinstance(workflow_input, dict):
        return {"error": "INVALID_INPUT"}

    event = workflow_input.get("event")
    if not isinstance(event, dict) or not all(
        isinstance(event.get(field), str) and event[field].strip()
        for field in ("event_id", "release")
    ):
        return {"error": "INVALID_EVENT"}

    repository = workflow_input.get("repository")
    if not isinstance(repository, dict):
        return {"error": "INVALID_REPOSITORY"}

    ref = repository.get("ref")
    if "ref" in repository and (not isinstance(ref, str) or not ref.strip()):
        return {"error": "INVALID_REPOSITORY"}

    if "files" in repository:
        files = repository["files"]
        if not isinstance(files, dict):
            return {"error": "INVALID_REPOSITORY"}
        forbidden_parts = {"", ".", "..", ".git", "node_modules", ".env"}
        for path, content in files.items():
            if not isinstance(path, str) or not isinstance(content, str):
                return {"error": "INVALID_REPOSITORY"}
            if (
                "\\" in path
                or "\0" in path
                or PureWindowsPath(path).drive
                or forbidden_parts.intersection(path.split("/"))
            ):
                return {"error": "PATH_DENIED"}
        if ref is not None and ref != event["release"]:
            return {"stop": "SOURCE_REF_MISMATCH"}
    else:
        url = repository.get("url")
        if not isinstance(url, str) or not url.strip() or ref is None:
            return {"error": "INVALID_REPOSITORY"}

    phase = workflow_input.get("phase", "repair")
    if phase == "investigate":
        return run_investigation_phase(workflow_input)
    if phase not in ("repair", "ci"):
        return {"error": "INVALID_PHASE"}
    return {"error": "NOT_IMPLEMENTED"}


def run_investigation_phase(workflow_input):
    started = monotonic()
    key = incident_key(workflow_input["event"])
    if key is None:
        return {"error": "INVALID_EVENT"}

    state = None
    if "statePath" in workflow_input:
        value = workflow_input["statePath"]
        if not isinstance(value, str) or not value.strip():
            return {"error": "INVALID_STATE_PATH"}
        try:
            state = state_path(value)
        except (ValueError, OSError, RuntimeError):
            return {"error": "INVALID_STATE_PATH"}
        identity = state_identity(workflow_input, key)
        try:
            if not state_matches(state, identity):
                return {"stop": "STATE_INPUT_MISMATCH"}
        except OSError:
            return {"stop": "STATE_READ_FAILED"}

    result = investigate_and_publish(workflow_input, key)
    if "mode" in result or state is not None:
        result["durationMs"] = round((monotonic() - started) * 1000)
    if state is not None:
        try:
            save_state(
                state,
                identity,
                result,
                stage=workflow_input.get("phase", "repair"),
                dry_run=bool(workflow_input.get("dryRun")),
            )
        except (OSError, ValueError):
            result["stop"] = "STATE_WRITE_FAILED"
    return result


def investigate_and_publish(workflow_input, key):
    investigation_input = {
        field: workflow_input[field]
        for field in ("repository", "event", "model", "config")
        if field in workflow_input
    }
    investigation = investigate(investigation_input)
    if "error" in investigation:
        return investigation

    result = {"incidentKey": key, "investigation": investigation, "stop": investigation["stop"]}
    result.update({
        field: investigation[field]
        for field in ("mode", "model", "baseSha", "toolsHash")
        if field in investigation
    })
    if result["stop"] != "COMPLETE":
        return result

    report = investigation.get("report")
    if not isinstance(report, dict) or report.get("incidentKey") != key:
        result["stop"] = "INVALID_REPORT"
        return result

    if workflow_input.get("dryRun"):
        result["stop"] = "DRY_RUN"
        return result

    github = workflow_input.get("github")
    if github is None:
        result["stop"] = "INVESTIGATED"
        return result

    publication = publish_issue({
        "github": github,
        "incidentKey": key,
        "report": report,
        "evidence": investigation["evidence"],
    })
    if "error" in publication:
        result["stop"] = publication["error"]
    else:
        result.update(stop="ISSUE_OPENED", publication=publication)
    return result

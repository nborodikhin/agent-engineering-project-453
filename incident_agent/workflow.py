import subprocess
from pathlib import PureWindowsPath
from time import monotonic

from pydantic import ValidationError

from incident_agent.app_workspace import (
    WorkspaceError,
    ensure_dependencies,
    prepare_workspace,
    run_app_checks,
    run_baseline_regression,
)
from incident_agent.incidents import incident_key
from incident_agent.investigation import (
    FileRequest,
    can_read_source_path,
    investigate,
    list_files,
    read_file,
)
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
    if phase == "repair":
        return run_repair_phase(workflow_input)
    if phase != "ci":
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


def run_repair_phase(workflow_input):
    result = _run_repair_phase(workflow_input)
    if "statePath" not in workflow_input:
        return result
    try:
        value = workflow_input["statePath"]
        if not isinstance(value, str) or not value.strip():
            return {**result, "stop": "INVALID_STATE_PATH"}
        path = state_path(value)
        identity = state_identity(workflow_input, result.get("incidentKey", ""))
        if not state_matches(path, identity):
            return {**result, "stop": "STATE_INPUT_MISMATCH"}
        save_state(path, identity, result, stage="repair", dry_run=bool(workflow_input.get("dryRun")))
    except (ValueError, OSError, RuntimeError):
        return {**result, "stop": "STATE_WRITE_FAILED"}
    return result


def _run_repair_phase(workflow_input):
    started = monotonic()
    event = workflow_input["event"]
    repository = workflow_input["repository"]
    key = incident_key(event)
    if event.get("tags", {}).get("route") not in {"/api/search", "/api/cart", "/api/orders"}:
        return {"stop": "UNSUPPORTED_ROUTE"}
    try:
        workspace, base_sha = prepare_workspace(repository, event, key)
        env = ensure_dependencies(workspace)
        base_paths = subprocess.check_output(
            ["git", "-C", str(workspace), "ls-tree", "-rz", "--name-only", base_sha],
            timeout=10, text=True,
        ).split("\0")
        existing_tests = {path for path in base_paths if path.startswith("tests/")}
        baseline_checks = run_app_checks(workspace, env)
        if not baseline_checks["data"]["passed"]:
            return {"incidentKey": key, "baseSha": base_sha, "baselineChecks": baseline_checks["data"],
                    "stop": "BASE_CHECKS_FAILED", "durationMs": round((monotonic() - started) * 1000)}
    except WorkspaceError as error:
        return {"incidentKey": key, "stop": error.code, "detail": error.detail,
                "durationMs": round((monotonic() - started) * 1000)}
    except (OSError, subprocess.SubprocessError) as error:
        return {"incidentKey": key, "stop": "APPLICATION_SETUP_FAILED", "detail": str(error)[:2000]}

    repair_input = {
        field: workflow_input[field] for field in ("repository", "event", "model", "config")
        if field in workflow_input
    }
    repair_input.update(workspacePath=str(workspace), existingPaths=existing_tests, appEnv=env)
    result = {"incidentKey": key, "baseSha": base_sha,
              "baselineChecks": baseline_checks["data"]}
    repair_attempts = []
    for attempt in range(2):
        repair = investigate(repair_input)
        repair_attempts.append(repair)
        result.update(investigation=repair, repair=repair, repairAttempts=len(repair_attempts))
        changed = subprocess.check_output(
            ["git", "-C", str(workspace), "diff", "--name-only", "--", "src", "public", "tests"],
            timeout=10, text=True,
        ).splitlines()
        untracked = subprocess.check_output(
            ["git", "-C", str(workspace), "ls-files", "--others", "--exclude-standard", "--", "tests"],
            timeout=10, text=True,
        ).splitlines()
        test_paths = sorted({path for path in changed + untracked if path.startswith("tests/")
                             and path not in existing_tests})
        if not test_paths:
            result.update(stop="REGRESSION_TEST_REQUIRED", durationMs=round((monotonic() - started) * 1000))
            return result
        regression = run_baseline_regression(workspace, base_sha, test_paths, env)
        result.update(regression=regression, changedTests=test_paths)
        if regression["failedOnBase"]:
            result.update(stop="COMPLETE", durationMs=round((monotonic() - started) * 1000))
            return result
        if attempt == 0 and regression["runtimeErrors"] == 0:
            repair_input = dict(repair_input)
            repair_input["config"] = dict(workflow_input.get("config", {}))
            repair_input["config"]["system"] = (
                "The new regression test executed on the original source and passed, so it does not "
                "reproduce this defect. Read the test you created, revise it to exercise the actual "
                "client URL produced by public/api.js through the server handler, and assert response "
                "contents. Do not hardcode a corrected URL or change application behavior. Run checks."
            )
    result.update(stop="REGRESSION_NOT_REPRODUCED", durationMs=round((monotonic() - started) * 1000))
    return result


def run_tool_operation(request):
    event = request.get("event")
    repository = request.get("repository")
    if not isinstance(event, dict) or not isinstance(repository, dict):
        return {"error": "INVALID_INPUT"}
    key = incident_key(event)
    calls = request.get("calls")
    if (not isinstance(event.get("event_id"), str) or not event["event_id"].strip()
            or not isinstance(event.get("release"), str) or not event["release"].strip()
            or key is None or not isinstance(calls, list)):
        return {"error": "INVALID_INPUT"}
    if "files" in repository:
        if not isinstance(repository["files"], dict):
            return {"error": "INVALID_REPOSITORY"}
        if repository.get("ref") is not None and repository["ref"] != event["release"]:
            return {"error": "SOURCE_REF_MISMATCH"}
    elif not isinstance(repository.get("url"), str) or not isinstance(repository.get("ref"), str):
        return {"error": "INVALID_REPOSITORY"}
    try:
        workspace, base_sha = prepare_workspace(repository, dict(event), key)
        base_paths = subprocess.check_output(
            ["git", "-C", str(workspace), "ls-tree", "-rz", "--name-only", base_sha],
            timeout=10, text=True,
        ).split("\0")
        existing = set(base_paths)
        env = None
        results = []
        for call in calls:
            if not isinstance(call, dict):
                results.append({"id": None, "ok": False, "error": "INVALID_ARGUMENTS"})
                continue
            name = call.get("name")
            args = call.get("arguments", {})
            if not isinstance(args, dict):
                results.append({"id": call.get("id"), "ok": False, "error": "INVALID_ARGUMENTS"})
                continue
            if name == "read_event" and args == {}:
                value = {"ok": True, "data": event, "evidence": [{
                    "id": f"event:{event['event_id']}", "kind": "event", "value": event,
                }]}
            elif name == "list_files" and args == {}:
                value = list_files(lambda: (
                    path.relative_to(workspace).as_posix()
                    for path in workspace.rglob("*")
                    if path.is_file() and not path.is_symlink()
                    and can_read_source_path(path.relative_to(workspace).as_posix())
                ))
            elif name == "read_file":
                try:
                    query = FileRequest.model_validate(args)
                    def read_workspace_file(path):
                        target = workspace / path
                        if target.is_symlink() or any(parent.is_symlink() for parent in target.parents
                                                      if parent != workspace.parent):
                            raise OSError("symlink denied")
                        return target.read_bytes()

                    value = read_file(query, read_workspace_file)
                except ValidationError:
                    value = {"ok": False, "error": "INVALID_ARGUMENTS"}
            elif name == "write_file":
                from incident_agent.app_workspace import safe_write
                value = safe_write(workspace, args.get("path"), args.get("content"), existing)
            elif name == "run_checks" and args == {}:
                from incident_agent.app_workspace import (
                    ensure_dependencies,
                    run_app_checks,
                )
                try:
                    env = env or ensure_dependencies(workspace)
                    value = run_app_checks(workspace, env)
                except WorkspaceError as error:
                    value = {"ok": False, "error": error.code, "detail": error.detail}
            else:
                value = {"ok": False, "error": "TOOL_DENIED"}
            results.append({"id": call.get("id"), **value})

        names = subprocess.check_output(
            ["git", "-C", str(workspace), "diff", "--name-only", "--", "src", "public", "tests"],
            timeout=10, text=True,
        ).splitlines()
        names += subprocess.check_output(
            ["git", "-C", str(workspace), "ls-files", "--others", "--exclude-standard", "--", "src", "public", "tests"],
            timeout=10, text=True,
        ).splitlines()
        changed = {}
        for name in sorted(set(names)):
            path = workspace / name
            if path.is_file() and not path.is_symlink():
                changed[name] = path.read_text(encoding="utf-8")
        return {"results": results, "changedFiles": changed, "baseSha": base_sha}
    except WorkspaceError as error:
        return {"error": error.code, "detail": error.detail}
    except (OSError, subprocess.SubprocessError) as error:
        return {"error": "APPLICATION_SETUP_FAILED", "detail": str(error)[:2000]}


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

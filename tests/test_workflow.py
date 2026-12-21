from copy import deepcopy

import pytest

from incident_agent import workflow
from incident_agent.incidents import incident_key
from incident_agent.workflow import run_workflow


@pytest.fixture
def workflow_input():
    release = "9f4aee76b44621dcd719de06d8401055bbedfddf"
    return {
        "phase": "ci",
        "event": {
            "event_id": "incident-1",
            "release": release,
            "tags": {"route": "/api/search"},
            "exception": {"values": [{
                "type": "TypeError",
                "stacktrace": {"frames": [
                    {"filename": "/app/src/server.ts", "function": "handle", "in_app": True},
                    {"filename": "/app/src/search.ts", "function": "search", "lineno": 4, "in_app": True},
                    {"filename": "/sdk/internals.ts", "function": "outside", "in_app": False},
                ]},
            }]},
        },
        "repository": {"url": "https://example.com/incident-lab", "ref": release},
    }


def test_accepts_event_with_repository_url_and_revision(workflow_input):
    assert run_workflow(workflow_input) == {"stop": "STATE_PR_REQUIRED"}


@pytest.mark.parametrize("include_ref", [False, True])
def test_accepts_an_inline_repository_without_a_url(workflow_input, include_ref):
    repository = {"files": {"src/server.ts": "export {};\n"}}
    if include_ref:
        repository["ref"] = workflow_input["event"]["release"]
    workflow_input["repository"] = repository

    assert run_workflow(workflow_input) == {"stop": "STATE_PR_REQUIRED"}


def test_rejects_mismatched_inline_revision(workflow_input):
    workflow_input["repository"] = {"files": {"src/server.ts": ""}, "ref": "wrong-revision"}

    assert run_workflow(workflow_input) == {"stop": "SOURCE_REF_MISMATCH"}


@pytest.mark.parametrize("path", ["/src/server.ts", "../src/server.ts", ".git/config", "C:/server.ts"])
def test_rejects_disallowed_inline_paths(workflow_input, path):
    workflow_input["repository"] = {"files": {path: ""}}

    assert run_workflow(workflow_input) == {"error": "PATH_DENIED"}


def test_requires_an_event_release(workflow_input):
    del workflow_input["event"]["release"]

    assert run_workflow(workflow_input) == {"error": "INVALID_EVENT"}


def test_requires_a_revision_in_url_mode(workflow_input):
    del workflow_input["repository"]["ref"]

    assert run_workflow(workflow_input) == {"error": "INVALID_REPOSITORY"}


def test_incident_identity_uses_the_last_application_frame(workflow_input):
    event = workflow_input["event"]
    changed = deepcopy(event)
    changed.update(event_id="incident-2", release="another-revision", timestamp=123)
    frames = changed["exception"]["values"][0]["stacktrace"]["frames"]
    frames[0].update(filename="/different/src/other.ts", function="different")
    frames[1].update(filename=r"C:\different\src\search.ts", lineno=100)
    frames[2].update(filename="/sdk/new.ts", function="new")

    assert incident_key(event) is not None
    assert incident_key(event) == incident_key(changed)


@pytest.mark.parametrize("change", ["route", "exception_type", "filename", "function"])
def test_incident_identity_changes_with_the_route_exception_or_location(workflow_input, change):
    event = workflow_input["event"]
    changed = deepcopy(event)
    exception = changed["exception"]["values"][0]
    frame = exception["stacktrace"]["frames"][1]
    if change == "route":
        changed["tags"]["route"] = "/api/orders"
    elif change == "exception_type":
        exception["type"] = "ValueError"
    else:
        frame[change] = "other"

    assert incident_key(event) != incident_key(changed)


@pytest.mark.parametrize(
    ("github", "dry_run", "expected_stop"),
    [
        ({"repository": "example/incident-lab"}, False, "ISSUE_OPENED"),
        (None, False, "INVESTIGATED"),
        ({"repository": "example/incident-lab"}, True, "DRY_RUN"),
    ],
)
def test_investigation_stops_after_optional_publication(
    workflow_input, monkeypatch, github, dry_run, expected_stop
):
    workflow_input.update(phase="investigate", github=github, dryRun=dry_run)
    key = incident_key(workflow_input["event"])
    report = {"incidentKey": key}
    evidence = [{"id": "event:incident-1"}]
    investigation = {"stop": "COMPLETE", "report": report, "evidence": evidence}
    publication = {"issueNumber": 7, "issueUrl": "https://example.com/issues/7"}
    calls = []

    def investigate(stage_input):
        calls.append("investigate")
        assert stage_input == {
            "event": workflow_input["event"],
            "repository": workflow_input["repository"],
        }
        return investigation

    def publish_issue(publication_input):
        calls.append("publish_issue")
        assert publication_input == {
            "github": github,
            "incidentKey": key,
            "report": report,
            "evidence": evidence,
        }
        return publication

    monkeypatch.setattr(workflow, "investigate", investigate)
    monkeypatch.setattr(workflow, "publish_issue", publish_issue)
    result = run_workflow(workflow_input)

    assert result["stop"] == expected_stop
    assert result["incidentKey"] == key
    assert result["investigation"] == investigation
    if expected_stop == "ISSUE_OPENED":
        assert calls == ["investigate", "publish_issue"]
        assert result["publication"] == publication
    else:
        assert calls == ["investigate"]
        assert "publication" not in result


@pytest.mark.parametrize(
    ("stage_stop", "report", "expected_stop"),
    [
        ("TURN_BUDGET", None, "TURN_BUDGET"),
        ("COMPLETE", None, "INVALID_REPORT"),
        ("COMPLETE", {"incidentKey": "wrong-key"}, "INVALID_REPORT"),
    ],
)
def test_does_not_publish_without_an_accepted_report(
    workflow_input, monkeypatch, stage_stop, report, expected_stop
):
    workflow_input.update(phase="investigate", github={"repository": "example/incident-lab"})
    investigation = {"stop": stage_stop, "report": report}

    def unexpected_publication(_):
        pytest.fail("A run without an accepted report attempted publication")

    monkeypatch.setattr(workflow, "investigate", lambda _: investigation)
    monkeypatch.setattr(workflow, "publish_issue", unexpected_publication)

    assert run_workflow(workflow_input) == {
        "incidentKey": incident_key(workflow_input["event"]),
        "stop": expected_stop,
        "investigation": investigation,
    }


def test_scripted_model_continues_from_investigation_into_repair(tmp_path, monkeypatch):
    from incident_agent import app_workspace

    monkeypatch.setattr(app_workspace, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(workflow, "ensure_dependencies", lambda _: {})
    monkeypatch.setattr(workflow, "run_app_checks", lambda *_: {"data": {"passed": True}})
    monkeypatch.setattr(workflow, "run_baseline_regression", lambda *_: {
        "failedOnBase": True, "failedTests": 1, "runtimeErrors": 0, "output": "assertion",
    })
    def verify(_workspace, _env, _route, **kwargs):
        if kwargs.get("release"):
            return {"passed": False, "controlsPassed": True, "targetPassed": False}
        return {"passed": True}

    monkeypatch.setattr(workflow, "verify_app", verify)
    monkeypatch.setattr(workflow, "publish_issue", lambda _: {
        "issueNumber": 1, "issueUrl": "https://example.test/issues/1",
    })
    monkeypatch.setattr(workflow, "complete_verified_repair", lambda _, result, *args: result)
    event = {
        "event_id": "e1", "release": "release", "tags": {"route": "/api/search"},
        "exception": {"values": [{"type": "Error", "stacktrace": {"frames": [
            {"filename": "src/search.ts", "function": "search", "in_app": True},
        ]}}]},
    }
    report = {"incidentKey": incident_key(event), "title": "Search", "facts": [
        {"claim": "Search failed", "refs": ["event:e1"]},
    ], "hypotheses": [], "questions": [], "action": "Repair search"}
    invalid = {**report, "facts": [{"claim": "Unknown", "refs": ["source:unknown"]}]}
    call = lambda name, args: {"id": name, "name": name, "arguments": args}
    input_data = {
        "event": event, "repository": {"files": {"src/search.ts": "export {};\n"}},
        "github": {"repository": "example/app"},
        "config": {"timeoutMs": 5000},
        "model": {"provider": "scripted", "replies": [
            {"calls": [call("read_event", {}), call("read_file", {"path": "src/search.ts"})]},
            {"report": invalid}, {"report": report},
            {"calls": [call("write_file", {"path": "tests/new.test.ts", "content": "test"})]},
            {"report": report},
        ]},
    }
    result = run_workflow(input_data)
    assert result["stop"] == "VERIFIED_LOCAL"
    assert result["mode"] == "mock"
    assert result["investigation"]["validationErrors"] == ["UNKNOWN_EVIDENCE"]
    assert [item["name"] for item in result["repair"]["trace"]] == ["write_file"]
    assert result["changedTests"] == ["tests/new.test.ts"]


def test_ci_phase_restores_publication_and_preserves_investigation_trace(tmp_path, monkeypatch, workflow_input):
    import json

    from incident_agent.run_state import save_state, state_identity

    monkeypatch.chdir(tmp_path)
    workflow_input.update(phase="ci", statePath="state.json", github={"repository": "example/app"})
    event = workflow_input["event"]
    key = incident_key(event)
    result = {
        "incidentKey": key, "baseSha": "a" * 40, "commitSha": "b" * 40, "treeSha": "c" * 40,
        "investigation": {"trace": [{"name": "read_event", "args": {}, "result": {"ok": True}}]},
        "publication": {"issueNumber": 1, "issueUrl": "https://example.test/issues/1",
                        "prNumber": 2, "prUrl": "https://example.test/pull/2"},
    }
    path = tmp_path / "state.json"
    save_state(path, state_identity(workflow_input, key), result, stage="repair")
    monkeypatch.setattr(workflow, "check_ci", lambda *_: {"stop": "PR_OPENED", "ciStatus": "success"})
    actual = run_workflow(workflow_input)
    saved = json.loads(path.read_text())
    assert actual["publication"]["prUrl"] == "https://example.test/pull/2"
    assert actual["commitSha"] == "b" * 40
    assert saved["trace"][0]["name"] == "read_event"
    assert saved["baseSha"] == "a" * 40

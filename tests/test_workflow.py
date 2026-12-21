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

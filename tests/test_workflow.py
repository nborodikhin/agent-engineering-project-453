import pytest

from incident_agent.workflow import run_workflow


@pytest.fixture
def workflow_input():
    release = "9f4aee76b44621dcd719de06d8401055bbedfddf"
    return {
        "event": {"event_id": "incident-1", "release": release},
        "repository": {"url": "https://example.com/incident-lab", "ref": release},
    }


def test_accepts_event_with_repository_url_and_revision(workflow_input):
    assert run_workflow(workflow_input) == {"error": "NOT_IMPLEMENTED"}


@pytest.mark.parametrize("include_ref", [False, True])
def test_accepts_an_inline_repository_without_a_url(workflow_input, include_ref):
    repository = {"files": {"src/server.ts": "export {};\n"}}
    if include_ref:
        repository["ref"] = workflow_input["event"]["release"]
    workflow_input["repository"] = repository

    assert run_workflow(workflow_input) == {"error": "NOT_IMPLEMENTED"}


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

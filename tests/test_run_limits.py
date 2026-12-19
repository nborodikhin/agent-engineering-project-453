import asyncio
import json
from pathlib import Path
from uuid import uuid4

import pytest

from incident_agent.incidents import incident_key
from incident_agent.scripted_model import ScriptedModel
from incident_agent.workflow import run_workflow


def tool_call(name, arguments=None):
    return {"id": name, "name": name, "arguments": arguments or {}}


@pytest.fixture
def workflow_input():
    return {
        "phase": "investigate",
        "repository": {"files": {"src/search.ts": "search();\n"}},
        "event": {
            "event_id": "e1",
            "release": "release",
            "tags": {"route": "/api/search"},
            "exception": {"values": [{
                "type": "Error",
                "stacktrace": {"frames": [
                    {"filename": "src/search.ts", "function": "search", "in_app": True},
                ]},
            }]},
        },
        "model": {"provider": "scripted", "replies": [{"calls": [tool_call("read_event")]}]},
    }


@pytest.mark.parametrize(
    ("config", "stop", "turns", "calls"),
    [
        ({"maxTurns": 2}, "TURN_BUDGET", 2, 2),
        ({"maxModelCalls": 2}, "MODEL_BUDGET", 2, 2),
        ({"maxToolCalls": 1}, "TOOL_BUDGET", 2, 1),
        ({"maxModelCalls": 0}, "MODEL_BUDGET", 0, 0),
    ],
)
def test_scripted_loop_stops_at_budget(workflow_input, config, stop, turns, calls):
    workflow_input["config"] = config
    result = run_workflow(workflow_input)

    assert result["mode"] == "mock"
    assert result["stop"] == stop
    assert result["investigation"]["turns"] == turns
    assert result["investigation"]["calls"] == calls
    assert len(result["investigation"]["trace"]) == calls
    assert result["investigation"]["inputTokens"] is None


def test_a_batch_cannot_exceed_the_tool_limit(workflow_input):
    workflow_input["config"] = {"maxToolCalls": 1}
    workflow_input["model"]["replies"] = [{"calls": [
        tool_call("read_event"),
        tool_call("read_file", {"path": "src/search.ts"}),
    ]}]

    result = run_workflow(workflow_input)

    assert result["stop"] == "TOOL_BUDGET"
    assert result["investigation"]["calls"] == 1
    assert len(result["investigation"]["evidence"]) == 1


def test_retrying_an_invalid_report_uses_the_same_model_budget(workflow_input):
    workflow_input["config"] = {"maxModelCalls": 2}
    workflow_input["model"]["replies"] = [{"report": {"title": "Incomplete"}}]

    result = run_workflow(workflow_input)

    assert result["stop"] == "MODEL_BUDGET"
    assert result["investigation"]["turns"] == 2
    assert result["investigation"]["validationErrors"] == ["INVALID_REPORT", "INVALID_REPORT"]


def test_inflight_model_call_is_cancelled_at_the_deadline(workflow_input, monkeypatch):
    async def slow_response(*args, **kwargs):
        await asyncio.sleep(5)
        pytest.fail("The model call was not cancelled.")

    monkeypatch.setattr(ScriptedModel, "get_response", slow_response)
    workflow_input["config"] = {"timeoutMs": 150}

    result = run_workflow(workflow_input)

    assert result["stop"] == "TIME_BUDGET"
    assert result["investigation"]["trace"] == []


def test_truncated_tool_output_records_no_evidence(workflow_input):
    workflow_input["config"] = {"outputBytes": 100, "maxTurns": 1}

    investigation = run_workflow(workflow_input)["investigation"]

    assert investigation["evidence"] == []
    assert investigation["trace"][0]["result"] == {
        "ok": False, "error": "OUTPUT_LIMIT: request a narrower range", "truncated": True,
    }


def test_scripted_reply_without_calls_or_report_stops_cleanly(workflow_input):
    workflow_input["model"]["replies"] = [{}]

    assert run_workflow(workflow_input)["stop"] == "EMPTY_MODEL_REPLY"


def test_saves_completed_state_with_tool_log_and_preserves_it_on_dry_run(workflow_input, monkeypatch):
    path = Path(f"test-incident-state-{uuid4().hex}.json")
    secret = "test-model-token-outside-the-journal"
    monkeypatch.setenv("MODEL_API_KEY", secret)
    workflow_input["event"]["extra"] = {"test": secret}
    workflow_input["statePath"] = str(path)
    key = incident_key(workflow_input["event"])
    workflow_input["model"]["replies"] = [
        {"calls": [tool_call("read_event")], "inputTokens": 20, "outputTokens": 1},
        {"calls": [tool_call("read_file", {"path": "src/search.ts"})], "inputTokens": 30, "outputTokens": 2},
        {"report": {
            "incidentKey": key,
            "title": "Search error",
            "facts": [{"claim": "Search failed", "refs": ["event:e1"]}],
            "hypotheses": [],
            "questions": [],
            "action": "Review the query.",
        }, "inputTokens": 40, "outputTokens": 3},
    ]
    try:
        result = run_workflow(workflow_input)
        assert result["stop"] == "INVESTIGATED"
        assert result["mode"] == "mock"
        assert result["investigation"]["inputTokens"] == 90
        assert result["investigation"]["outputTokens"] == 6

        written = path.read_text()
        state = json.loads(written)
        assert state["stop"] == "INVESTIGATED"
        assert state["incidentKey"] == key
        assert state["calls"] == 2 and state["turns"] == 3
        assert [call["name"] for call in state["trace"]] == ["read_event", "read_file"]
        assert state["trace"][0]["result"]["evidenceIds"] == ["event:e1"]
        assert secret not in written

        workflow_input["dryRun"] = True
        assert run_workflow(workflow_input)["stop"] == "DRY_RUN"
        assert path.read_text() == written
        workflow_input["event"]["release"] = "another-release"
        assert run_workflow(workflow_input)["stop"] == "STATE_INPUT_MISMATCH"
    finally:
        path.unlink(missing_ok=True)

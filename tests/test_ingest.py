import json

from incident_agent.__main__ import check_operation
from incident_agent.incidents import incident_key


def event(event_id, *, route="/api/search", release="rev-a", run_id="run-a", line=12):
    return {
        "event_id": event_id,
        "release": release,
        "tags": {"route": route, "run_id": run_id},
        "exception": {"values": [{
            "type": "TypeError",
            "value": "Missing query",
            "stacktrace": {"frames": [{
                "filename": "/app/src/search.ts",
                "function": "search",
                "lineno": line,
                "in_app": True,
            }]},
        }]},
    }


def test_ingest_groups_events_deduplicates_and_reports_bad_lines():
    first = event("e1")
    similar = event("e2", line=100, release="rev-b")
    duplicate = event("e1", route="/api/orders")
    separate = event("e3", route="/api/cart")
    lines = [json.dumps(first), "{broken", "", json.dumps(similar), json.dumps(duplicate), "[]", json.dumps(separate)]

    result = check_operation({"operation": "ingest", "events": "\n".join(lines)})

    assert result == {
        "incidents": [
            {"key": incident_key(first), "route": "/api/search", "type": "TypeError",
             "message": "Missing query", "events": [first, similar]},
            {"key": incident_key(separate), "route": "/api/cart", "type": "TypeError",
             "message": "Missing query", "events": [separate]},
        ],
        "rejected": [{"line": 2, "error": "INVALID_JSON"}, {"line": 6, "error": "INVALID_EVENT"}],
    }


def test_ingest_applies_both_filters_before_deduplicating():
    wrong_run = event("e1", run_id="another-run")
    wrong_release = event("e2", release="another-revision")
    matching = event("e1")
    events = "\n".join(map(json.dumps, [wrong_run, wrong_release, matching]))

    result = check_operation({
        "operation": "ingest", "events": events, "filters": {"runId": "run-a", "release": "rev-a"},
    })

    assert len(result["incidents"]) == 1
    assert result["incidents"][0]["events"] == [matching]
    assert result["rejected"] == []

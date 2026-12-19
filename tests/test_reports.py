import json

import pytest

from incident_agent.reports import validate_report


@pytest.mark.parametrize(
    ("refs", "hypothesis_refs", "include_source", "expected_error"),
    [
        ([], None, True, "UNKNOWN_EVIDENCE"),
        (["event:e1"], ["not-read"], True, "UNKNOWN_EVIDENCE"),
        (["source:src/search.ts:1-80:hash"], None, True, "EVENT_EVIDENCE_REQUIRED"),
        (["event:e1"], None, False, "SOURCE_EVIDENCE_REQUIRED"),
    ],
)
def test_report_requires_refs_to_successful_reads(refs, hypothesis_refs, include_source, expected_error):
    evidence = {"event:e1": {"kind": "event"}}
    if include_source:
        evidence["source:src/search.ts:1-80:hash"] = {"kind": "source"}
    hypotheses = []
    if hypothesis_refs is not None:
        hypotheses.append({"claim": "Possible cause", "check": "Read the source", "refs": hypothesis_refs})
    report = {
        "incidentKey": "key",
        "title": "Search error",
        "facts": [{"claim": "The event reported an error", "refs": refs}],
        "hypotheses": hypotheses,
        "questions": [],
        "action": "Review the search code",
    }

    assert validate_report(json.dumps(report), "key", "e1", evidence) == (None, expected_error)

from typing import Literal

from pydantic import BaseModel, ValidationError


class Fact(BaseModel):
    claim: str
    refs: list[str]


class Hypothesis(Fact):
    check: str


class Report(BaseModel):
    incidentKey: str
    title: str
    facts: list[Fact]
    hypotheses: list[Hypothesis]
    questions: list[str]
    action: str
    decision: Literal["repair", "needs_context"] = "repair"


def validate_report(output: str, key: str, event_id: str, evidence: dict) -> tuple[Report | None, str | None]:
    try:
        report = Report.model_validate_json(output)
    except ValidationError:
        return None, "INVALID_REPORT"

    if report.incidentKey != key or not report.title.strip() or len(report.title) > 200:
        return None, "INVALID_REPORT"

    for claim in (*report.facts, *report.hypotheses):
        if not claim.claim.strip() or not claim.refs or any(ref not in evidence for ref in claim.refs):
            return None, "UNKNOWN_EVIDENCE"

    if not any(f"event:{event_id}" in fact.refs for fact in report.facts):
        return None, "EVENT_EVIDENCE_REQUIRED"
    if not any(item["kind"] == "source" for item in evidence.values()):
        return None, "SOURCE_EVIDENCE_REQUIRED"

    return report, None

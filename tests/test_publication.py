import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest

from incident_agent.__main__ import check_operation
from incident_agent.publication import publish_issue


@pytest.fixture
def github_stub():
    issues = []
    requests = []
    state = {"lose_post_response": False}

    class Handler(BaseHTTPRequestHandler):
        def answer(self, status, payload):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urlsplit(self.path)
            requests.append(("GET", path.path, self.headers.get("Authorization")))
            page = int(parse_qs(path.query)["page"][0])
            self.answer(200, issues[(page - 1) * 100:page * 100])

        def do_POST(self):
            requests.append(("POST", self.path, self.headers.get("Authorization")))
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            issue = {**payload, "number": 8, "html_url": "http://example.test/issues/8"}
            issues.append(issue)
            if state["lose_post_response"]:
                self.answer(502, {"error": "Response lost"})
            else:
                self.answer(201, issue)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/api/v3", issues, requests, state
        finally:
            server.shutdown()
            worker.join()


@pytest.fixture
def publication_input(github_stub):
    api_base, _, _, _ = github_stub
    source_ref = "source:src/search.ts:2-3:content-hash"
    return {
        "incidentKey": "test-incident",
        "github": {"repository": "example/incident-lab", "apiBase": api_base},
        "report": {
            "incidentKey": "test-incident",
            "title": "Search error",
            "facts": [{"claim": "Search failed", "refs": ["event:event-1", source_ref]}],
            "hypotheses": [],
            "questions": [],
            "action": "Review the search code.",
        },
        "evidence": [
            {"id": "event:event-1", "kind": "event", "value": {"release": "a" * 40}},
            {"id": source_ref, "kind": "source", "value": {"path": "src/search.ts", "from": 2, "lines": []}},
        ],
    }


@pytest.mark.parametrize("lose_response", [False, True])
def test_publishes_and_reuses_issue(publication_input, github_stub, monkeypatch, lose_response):
    _, issues, requests, state = github_stub
    state["lose_post_response"] = lose_response
    monkeypatch.setenv("GITHUB_TOKEN", "must-not-reach-the-test-server")

    expected = {"issueNumber": 8, "issueUrl": "http://example.test/issues/8"}
    assert check_operation({"operation": "publish_issue", **publication_input}) == expected
    assert publish_issue(publication_input) == expected
    assert len(issues) == 1
    assert issues[0]["body"].startswith("<!-- incident-key: test-incident -->\n")
    assert "[`event:event-1`](#event-evidence-1)" in issues[0]["body"]
    assert '<a name="event-evidence-1"></a>' in issues[0]["body"]
    assert f"https://github.com/example/incident-lab/blob/{'a' * 40}/src/search.ts#L2-L3" in issues[0]["body"]
    assert [method for method, _, _ in requests].count("POST") == 1
    assert all(path == "/api/v3/repos/example/incident-lab/issues" and token is None
               for _, path, token in requests)


def test_invalid_report_and_protected_repository_do_not_contact_github(publication_input, github_stub):
    _, _, requests, _ = github_stub
    publication_input["report"]["facts"][0]["refs"].append("source:not-read")
    assert publish_issue(publication_input) == {"error": "UNKNOWN_EVIDENCE"}

    publication_input["github"]["repository"] = "Hexlet-Components/Incident-Lab"
    assert publish_issue(publication_input) == {"error": "GITHUB_TARGET_DENIED"}
    assert requests == []


def test_issue_displays_needs_context_decision(publication_input, github_stub, monkeypatch):
    _, issues, _, _ = github_stub
    publication_input["report"]["decision"] = "needs_context"
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")

    assert publish_issue(publication_input)["issueNumber"] == 8
    assert "## Решение\nНужен дополнительный контекст" in issues[0]["body"]

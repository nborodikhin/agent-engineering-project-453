import httpx2

from incident_agent.pull_request import publish_pull_request


def test_publish_recovers_lost_pull_request_response_without_sending_token(monkeypatch):
    base, tree, commit = "a" * 40, "b" * 40, "c" * 40
    calls = []
    pull_requests = []

    def handler(request):
        calls.append(request)
        path = request.url.path
        if path.endswith("/git/ref/heads/incident/key"):
            return httpx2.Response(404)
        if path.endswith(f"/git/commits/{base}"):
            return httpx2.Response(200, json={"tree": {"sha": "d" * 40}})
        if path.endswith("/git/trees"):
            return httpx2.Response(201, json={"sha": tree})
        if path.endswith("/git/commits"):
            return httpx2.Response(201, json={"sha": commit})
        if path.endswith("/git/refs"):
            return httpx2.Response(201, json={"object": {"sha": commit}})
        if path.endswith("/pulls") and request.method == "GET":
            return httpx2.Response(200, json=pull_requests)
        if path.endswith("/pulls") and request.method == "POST":
            pull_requests.append({"number": 42, "html_url": "https://example.test/pr/42"})
            return httpx2.Response(502)
        return httpx2.Response(404)

    real_client = httpx2.Client
    monkeypatch.setenv("GITHUB_TOKEN", "must-not-leak")
    monkeypatch.setattr("incident_agent.pull_request.httpx2.Client", lambda **kwargs:
                        real_client(transport=httpx2.MockTransport(handler), **kwargs))
    result = publish_pull_request({"repository": "owner/app", "apiBase": "http://example.test"},
                                  key="key", base_sha=base, tree_sha=tree,
                                  files={"src/app.ts": "fixed"},
                                  issue={"issueNumber": 3, "issueUrl": "https://example.test/issues/3"},
                                  report={"title": "Fix", "action": "Repair"})
    assert result["prNumber"] == 42
    assert result["commitSha"] == commit
    assert len(pull_requests) == 1
    assert all("authorization" not in request.headers for request in calls)
    body = next(request.content.decode() for request in calls if request.method == "POST"
                and request.url.path.endswith("/pulls"))
    assert "Closes #3" in body and base in body and tree in body

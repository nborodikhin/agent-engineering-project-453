import httpx2
import pytest

from incident_agent.ci import check_ci


@pytest.mark.parametrize(("runs", "expected"), [
    ([{"name": "check", "status": "completed", "conclusion": "success"},
      {"name": "lint", "status": "completed", "conclusion": "success"}], "PR_OPENED"),
    ([{"name": "check", "status": "completed", "conclusion": "failure"}], "CI_FAILED"),
    ([{"name": "check", "status": "in_progress", "conclusion": None}], "CI_PENDING"),
])
def test_ci_reads_published_sha_and_classifies_checks(monkeypatch, runs, expected):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx2.Response(200, json={"check_runs": runs})

    original = httpx2.Client
    monkeypatch.setenv("GITHUB_TOKEN", "must-not-leak")
    monkeypatch.setattr("incident_agent.ci.httpx2.Client", lambda **kwargs:
                        original(transport=httpx2.MockTransport(handler), **kwargs))
    sha = "a" * 40
    result = check_ci({"repository": "owner/app", "apiBase": "http://example.test"}, sha)
    assert result["stop"] == expected
    assert requests[0].url.path.endswith(f"/commits/{sha}/check-runs")
    assert "authorization" not in requests[0].headers

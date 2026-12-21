import json
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Thread

import pytest

from incident_agent import __main__ as entrypoint


@pytest.fixture
def connection():
    with ThreadingHTTPServer(("127.0.0.1", 0), entrypoint.RequestHandler) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        client = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        try:
            yield client
        finally:
            client.close()
            server.shutdown()
            worker.join()


def test_health_returns_ok(connection):
    connection.request("GET", "/health")
    with connection.getresponse() as response:
        assert response.status == 200
        assert response.getheader("Content-Type") == "application/json"
        assert json.load(response) == {"status": "ok"}


def test_check_run_returns_shared_workflow_result(connection, monkeypatch):
    workflow_input = {"phase": "investigate"}
    result = {"stop": "INVESTIGATED"}

    def run_workflow(data):
        assert data == workflow_input
        return result

    monkeypatch.setattr(entrypoint, "run_workflow", run_workflow)
    body = json.dumps({"operation": "run", "input": workflow_input})
    connection.request("POST", "/check", body=body)

    with connection.getresponse() as response:
        assert response.status == 200
        assert json.load(response) == result


@pytest.mark.parametrize(
    ("body", "headers", "status", "error"),
    [
        (b"{", {}, 400, "INVALID_JSON"),
        (b"[]", {}, 200, "INVALID_INPUT"),
        (b'{"operation":"run","phase":"investigate"}', {}, 200, "INVALID_INPUT"),
        (b'{"operation":"unknown"}', {}, 200, "UNKNOWN_OPERATION"),
        (b"", {"Content-Length": str(4 * 1024 * 1024 + 1)}, 413, "INPUT_LIMIT"),
    ],
)
def test_check_rejects_invalid_requests(connection, body, headers, status, error):
    connection.request("POST", "/check", body=body, headers=headers)
    with connection.getresponse() as response:
        assert response.status == status
        assert json.load(response) == {"error": error}


def test_investigation_does_not_accept_internal_workspace_or_evidence(monkeypatch):
    captured = {}

    def investigate(data):
        captured.update(data)
        return {"stop": "COMPLETE"}

    monkeypatch.setattr(entrypoint, "investigate", investigate)
    request = {"operation": "investigate", "event": {}, "repository": {}, "model": {},
               "workspacePath": "/outside", "existingPaths": [], "_inheritedEvidence": [{"id": "fake"}]}
    assert entrypoint.check_operation(request) == {"stop": "COMPLETE"}
    assert captured == {"event": {}, "repository": {}, "model": {}}

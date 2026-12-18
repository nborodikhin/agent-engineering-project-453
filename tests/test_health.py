import json
from http import HTTPStatus
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.request import urlopen

from incident_agent.__main__ import RequestHandler


def test_health_returns_ok():
    with ThreadingHTTPServer(("127.0.0.1", 0), RequestHandler) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            with urlopen(f"http://127.0.0.1:{server.server_port}/health", timeout=3) as response:
                assert response.status == HTTPStatus.OK
                assert response.headers.get_content_type() == "application/json"
                assert json.load(response) == {"status": "ok"}
        finally:
            server.shutdown()
            worker.join()

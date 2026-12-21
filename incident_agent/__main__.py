import argparse
import json
import os
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from incident_agent.incidents import ingest_events
from incident_agent.workflow import (
    investigate,
    publish_issue,
    run_tool_operation,
    run_workflow,
)

MAX_BODY_BYTES = 4 * 1024 * 1024


class RequestHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/health":
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        self.send_json({"status": "ok"})

    def do_POST(self):
        if self.path != "/check":
            self.send_json({"error": "NOT_FOUND"}, HTTPStatus.NOT_FOUND)
            return

        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or self.headers.get("Transfer-Encoding") is not None:
            self.send_json({"error": "INVALID_CONTENT_LENGTH"}, HTTPStatus.BAD_REQUEST)
            return

        try:
            length = int(lengths[0])
            if length < 0:
                raise ValueError
        except ValueError:
            self.send_json({"error": "INVALID_CONTENT_LENGTH"}, HTTPStatus.BAD_REQUEST)
            return

        if length > MAX_BODY_BYTES:
            self.send_json({"error": "INPUT_LIMIT"}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return

        try:
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError
            request = json.loads(body.decode("utf-8"))
        except (ValueError, RecursionError):
            self.send_json({"error": "INVALID_JSON"}, HTTPStatus.BAD_REQUEST)
            return

        self.send_json(check_operation(request))

    def send_json(self, result, status=HTTPStatus.OK):
        body = json.dumps(result, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def check_operation(request):
    if not isinstance(request, dict):
        return {"error": "INVALID_INPUT"}

    operation = request.get("operation")
    if operation == "run":
        if request.keys() != {"operation", "input"}:
            return {"error": "INVALID_INPUT"}
        return run_workflow(request["input"])

    if operation == "investigate":
        return investigate({key: request[key] for key in ("event", "repository", "model", "config")
                            if key in request})
    if operation == "publish_issue":
        return publish_issue({key: value for key, value in request.items() if key != "operation"})
    if operation == "ingest":
        return ingest_events(request)
    if operation == "tools":
        return run_tool_operation(request)
    return {"error": "UNKNOWN_OPERATION"}


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command")
    run_command = commands.add_parser("run", help="read an investigation input JSON file")
    run_command.add_argument("input", type=Path)
    ingest_command = commands.add_parser("ingest", help="group Sentry events from a JSONL file")
    ingest_command.add_argument("input", type=Path)
    ingest_command.add_argument("--run-id")
    ingest_command.add_argument("--release")
    args = parser.parse_args()
    if args.command == "ingest":
        try:
            events = args.input.read_text(encoding="utf-8")
        except (OSError, ValueError) as error:
            parser.error(f"could not read event JSONL: {error}")
        filters = {
            field: value for field, value in (("runId", args.run_id), ("release", args.release))
            if value is not None
        }
        result = ingest_events({"events": events, "filters": filters})
        print(json.dumps(result))
        return int("error" in result)

    if args.command == "run":
        try:
            workflow_input = json.loads(args.input.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError) as error:
            parser.error(f"could not read input JSON: {error}")
        result = run_workflow(workflow_input)
        print(json.dumps(result))
        return int("error" in result)

    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8080"))
    with ThreadingHTTPServer((host, port), RequestHandler) as server:
        server.serve_forever()


if __name__ == "__main__":
    raise SystemExit(main())

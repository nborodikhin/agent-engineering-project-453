import hashlib
import json
from dataclasses import dataclass
from posixpath import normpath


@dataclass(frozen=True)
class IncidentIdentity:
    key: str
    route: str
    exception_type: str
    message: str


def incident_key(event: dict) -> str | None:
    identity = identify_incident(event)
    return identity.key if identity else None


def identify_incident(event: dict) -> IncidentIdentity | None:
    tags = event.get("tags")
    route = tags.get("route") if isinstance(tags, dict) else None
    exception = event.get("exception")
    values = exception.get("values") if isinstance(exception, dict) else None
    if not isinstance(route, str) or not route.strip() or not isinstance(values, list):
        return None

    for value in reversed(values):
        if not isinstance(value, dict):
            continue
        exception_type = value.get("type")
        stack = value.get("stacktrace")
        frames = stack.get("frames") if isinstance(stack, dict) else None
        if not isinstance(exception_type, str) or not exception_type.strip() or not isinstance(frames, list):
            continue

        frame = next(
            (frame for frame in reversed(frames) if isinstance(frame, dict) and frame.get("in_app") is True),
            None,
        )
        if frame is None:
            continue
        filename = frame.get("filename")
        if not isinstance(filename, str) or not filename.strip():
            return None

        path = normpath(filename.replace("\\", "/"))
        _, marker, relative_path = f"/{path.lstrip('/')}".partition("/src/")
        function = frame.get("function")
        identity = [
            route,
            exception_type,
            relative_path if marker else path,
            function if isinstance(function, str) else "",
        ]
        encoded = json.dumps(identity, separators=(",", ":")).encode("utf-8")
        message = value.get("value")
        return IncidentIdentity(
            key=hashlib.sha256(encoded).hexdigest()[:24],
            route=route,
            exception_type=exception_type,
            message=message if isinstance(message, str) else "",
        )

    return None


def ingest_events(request: dict) -> dict:
    events = request.get("events")
    filters = request.get("filters", {})
    if not isinstance(events, str):
        return {"error": "INVALID_EVENTS"}
    if not isinstance(filters, dict) or any(
        field in filters and not isinstance(filters[field], str) for field in ("runId", "release")
    ):
        return {"error": "INVALID_FILTERS"}

    incidents = {}
    rejected = []
    seen_ids = set()
    for line_number, line in enumerate(events.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            rejected.append({"line": line_number, "error": "INVALID_JSON"})
            continue
        if not isinstance(event, dict) or not all(
            isinstance(event.get(field), str) and event[field].strip()
            for field in ("event_id", "release")
        ):
            rejected.append({"line": line_number, "error": "INVALID_EVENT"})
            continue

        tags = event.get("tags")
        run_id = tags.get("run_id") if isinstance(tags, dict) else None
        if ("runId" in filters and run_id != filters["runId"]) or (
            "release" in filters and event["release"] != filters["release"]
        ):
            continue
        event_id = event["event_id"]
        if event_id in seen_ids:
            continue

        identity = identify_incident(event)
        if identity is None:
            rejected.append({"line": line_number, "error": "INVALID_EVENT"})
            continue
        seen_ids.add(event_id)
        incident = incidents.setdefault(identity.key, {
            "key": identity.key,
            "route": identity.route,
            "type": identity.exception_type,
            "message": identity.message,
            "events": [],
        })
        incident["events"].append(event)

    return {"incidents": list(incidents.values()), "rejected": rejected}

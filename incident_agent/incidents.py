import hashlib
import json
from posixpath import normpath


def incident_key(event: dict) -> str | None:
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
        return hashlib.sha256(encoded).hexdigest()[:24]

    return None

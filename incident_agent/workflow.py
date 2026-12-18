from pathlib import PureWindowsPath


def run_workflow(workflow_input):
    if not isinstance(workflow_input, dict):
        return {"error": "INVALID_INPUT"}

    event = workflow_input.get("event")
    if not isinstance(event, dict) or not all(
        isinstance(event.get(field), str) and event[field].strip()
        for field in ("event_id", "release")
    ):
        return {"error": "INVALID_EVENT"}

    repository = workflow_input.get("repository")
    if not isinstance(repository, dict):
        return {"error": "INVALID_REPOSITORY"}

    ref = repository.get("ref")
    if "ref" in repository and (not isinstance(ref, str) or not ref.strip()):
        return {"error": "INVALID_REPOSITORY"}

    if "files" in repository:
        files = repository["files"]
        if not isinstance(files, dict):
            return {"error": "INVALID_REPOSITORY"}
        forbidden_parts = {"", ".", "..", ".git", "node_modules", ".env"}
        for path, content in files.items():
            if not isinstance(path, str) or not isinstance(content, str):
                return {"error": "INVALID_REPOSITORY"}
            if (
                "\\" in path
                or "\0" in path
                or PureWindowsPath(path).drive
                or forbidden_parts.intersection(path.split("/"))
            ):
                return {"error": "PATH_DENIED"}
        if ref is not None and ref != event["release"]:
            return {"stop": "SOURCE_REF_MISMATCH"}
    else:
        url = repository.get("url")
        if not isinstance(url, str) or not url.strip() or ref is None:
            return {"error": "INVALID_REPOSITORY"}

    return {"error": "NOT_IMPLEMENTED"}

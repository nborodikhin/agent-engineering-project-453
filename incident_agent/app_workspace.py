"""Isolated application checkout and bounded command execution for repair."""

import hashlib
import json
import os
import shutil
import signal
import subprocess
from pathlib import Path, PurePosixPath, PureWindowsPath

from incident_agent.investigation import MAX_FILE_BYTES, can_read_source_path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TIMEOUT = 120
MAX_OUTPUT = 24_000
PROTECTED = {"src/telemetry.ts"}
IMPORT_ERRORS = (
    "ERR_MODULE_NOT_FOUND", "MODULE_NOT_FOUND", "Cannot find module",
    "Failed to resolve import", "does not provide an export", "Transform failed",
)


class WorkspaceError(Exception):
    def __init__(self, code, detail=""):
        super().__init__(detail or code)
        self.code = code
        self.detail = detail[:2000]


def _run(argv, cwd, *, timeout=30, env=None):
    temporary_paths = []
    if env:
        for name in ("TMPDIR", "TMP", "TEMP"):
            if env.get(name):
                path = Path(env[name])
                if path.is_relative_to(cwd):
                    path.mkdir(parents=True, exist_ok=True)
                    temporary_paths.append(path)
    try:
        process = subprocess.Popen(
            argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True,
            text=True, errors="replace",
        )
        try:
            output, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                output, _ = process.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                output, _ = process.communicate()
            raise WorkspaceError("COMMAND_TIMEOUT", output[-MAX_OUTPUT:])
    finally:
        for path in set(temporary_paths):
            if path.name == ".process-tmp":
                shutil.rmtree(path, ignore_errors=True)
    return process.returncode, output[-MAX_OUTPUT:]


def clean_environment(workspace, pnpm_store=None, pnpm_cache=None):
    home = workspace.parent / f".{workspace.name}-agent-home"
    home.mkdir(parents=True, exist_ok=True)
    cache = Path(pnpm_cache or os.environ.get("APP_PNPM_CACHE", home / ".cache"))
    temporary = workspace / ".process-tmp"
    temporary.mkdir(exist_ok=True)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home),
           "TMPDIR": str(temporary), "TMP": str(temporary), "TEMP": str(temporary),
           "XDG_CACHE_HOME": str(cache),
           "CI": "1", "NO_COLOR": "1", "FORCE_COLOR": "0", "LANG": "C.UTF-8"}
    if pnpm_store:
        env["APP_PNPM_STORE"] = str(pnpm_store)
    if pnpm_cache:
        env["APP_PNPM_CACHE"] = str(cache)
    return env


def prepare_workspace(repository, event, key):
    """Clone or materialize repository at the event revision under project var/."""
    if "files" in repository:
        for name, content in repository["files"].items():
            if (not isinstance(name, str) or not isinstance(content, str) or "\\" in name or
                    "\0" in name or PureWindowsPath(name).drive or
                    any(part in ("", ".", "..", ".git", "node_modules", ".env")
                        for part in name.split("/"))):
                raise WorkspaceError("PATH_DENIED", "Invalid inline repository path")
    identity = json.dumps([repository.get("url"), repository.get("files"), event["release"], key],
                          sort_keys=True, separators=(",", ":"))
    workspace = PROJECT_ROOT / "var" / "workspaces" / hashlib.sha256(identity.encode()).hexdigest()[:20]
    if workspace.is_symlink():
        raise WorkspaceError("PATH_DENIED", "Workspace path is a symlink")
    if workspace.exists():
        revision = event["release"]
        if "files" in repository:
            _, revision_output = _run(["git", "rev-parse", "HEAD"], workspace)
            revision = revision_output.strip()
        _run(["git", "reset", "--hard", revision], workspace)
        _run(["git", "clean", "-fdx"], workspace)
        return workspace, revision
    workspace.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(repository.get("url"), str):
        code, output = _run(["git", "clone", "--no-hardlinks", "--no-checkout", repository["url"], str(workspace)], PROJECT_ROOT)
        if code:
            raise WorkspaceError("SOURCE_UNAVAILABLE", output)
        code, output = _run(["git", "checkout", "--detach", event["release"]], workspace)
        if code:
            raise WorkspaceError("SOURCE_REF_MISMATCH", output)
        code, output = _run(["git", "rev-parse", "HEAD"], workspace)
        if code or output.strip() != event["release"]:
            raise WorkspaceError("SOURCE_REF_MISMATCH", output)
    else:
        workspace.mkdir()
        _run(["git", "init", "-q"], workspace)
        for name, content in repository["files"].items():
            target = workspace.joinpath(*PurePosixPath(name).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        _run(["git", "add", "--all"], workspace)
        code, output = _run(["git", "-c", "user.name=Incident Agent", "-c", "user.email=agent@invalid", "commit", "-qm", "baseline"], workspace)
        if code:
            raise WorkspaceError("APPLICATION_SETUP_FAILED", output)
        _, output = _run(["git", "rev-parse", "HEAD"], workspace)
        # Inline fixtures are assigned their actual immutable synthetic SHA.
        return workspace, output.strip()
    return workspace, event["release"]


def ensure_dependencies(workspace, timeout=DEFAULT_TIMEOUT):
    store = Path(os.environ.get("APP_PNPM_STORE", PROJECT_ROOT / "var" / "pnpm-store"))
    cache = Path(os.environ.get("APP_PNPM_CACHE", PROJECT_ROOT / "var" / "pnpm-cache"))
    env = clean_environment(workspace, store, cache)
    code, output = _run(["pnpm", "install", "--frozen-lockfile", "--ignore-scripts",
                         "--prefer-offline", "--offline", "--store-dir", str(store)], workspace,
                        timeout=timeout, env=env)
    if code:
        raise WorkspaceError("APPLICATION_SETUP_FAILED", output)
    return env


def safe_write(workspace, path, content, existing_paths):
    if not isinstance(path, str) or not isinstance(content, str):
        return {"ok": False, "error": "INVALID_ARGUMENTS"}
    posix = PurePosixPath(path)
    if (posix.is_absolute() or "\\" in path or "\0" in path or
            any(part in ("", ".", "..") or part.startswith(".") for part in posix.parts) or
            not posix.parts or posix.parts[0] not in {"src", "public", "tests"} or
            path in PROTECTED or not can_read_source_path(path)):
        return {"ok": False, "error": "PATH_DENIED"}
    if posix.parts[0] == "tests" and path in existing_paths:
        return {"ok": False, "error": "PATH_DENIED"}
    encoded = content.encode("utf-8")
    if len(encoded) > MAX_FILE_BYTES:
        return {"ok": False, "error": "FILE_LIMIT"}
    target = workspace.joinpath(*posix.parts)
    cursor = workspace
    for part in posix.parts[:-1]:
        cursor = cursor / part
        if cursor.is_symlink():
            return {"ok": False, "error": "PATH_DENIED"}
    if target.is_symlink():
        return {"ok": False, "error": "PATH_DENIED"}
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(encoded)
    return {"ok": True, "data": {"written": path}}


def run_app_checks(workspace, env, timeout=DEFAULT_TIMEOUT):
    outputs = []
    for command in (["make", "test"], ["make", "lint"]):
        try:
            code, output = _run(command, workspace, timeout=timeout, env=env)
        except WorkspaceError as error:
            return {"ok": True, "data": {"passed": False, "output": error.detail, "error": error.code}}
        outputs.append(output)
        if code:
            break
    return {"ok": True, "data": {"passed": code == 0, "output": "\n".join(outputs)[-MAX_OUTPUT:]}}


def run_baseline_regression(workspace, base_sha, test_paths, env, timeout=DEFAULT_TIMEOUT):
    if not test_paths:
        return {"failedOnBase": False, "failedTests": 0, "runtimeErrors": 0, "output": ""}
    backup = workspace / ".candidate-backup"
    report = workspace / ".vitest-report.json"
    try:
        _run(["git", "diff", "--binary", base_sha, "--", "src", "public"], workspace)
        backup.mkdir()
        for tree in ("src", "public"):
            source = workspace / tree
            if source.exists():
                shutil.copytree(source, backup / tree, symlinks=True)
        _run(["git", "restore", "--source", base_sha, "--worktree", "--", "src", "public"], workspace)
        _run(["git", "clean", "-fd", "--", "src", "public"], workspace)
        argv = ["pnpm", "exec", "vitest", "run", *test_paths, "--reporter=json", f"--outputFile={report}"]
        try:
            code, output = _run(argv, workspace, timeout=timeout, env=env)
        except WorkspaceError as error:
            return {"failedOnBase": False, "failedTests": 0, "runtimeErrors": 1, "output": error.detail}
        try:
            data = json.loads(report.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"failedOnBase": False, "failedTests": 0, "runtimeErrors": 1, "output": output[-MAX_OUTPUT:]}
        failed = []
        import_error = False
        for suite in data.get("testResults", []):
            suite_message = " ".join(suite.get("failureMessages", []))
            import_error |= any(marker in suite_message for marker in IMPORT_ERRORS)
            for assertion in suite.get("assertionResults", []):
                if assertion.get("status") == "failed":
                    failed.append(assertion.get("fullName") or assertion.get("title") or "unknown")
                messages = " ".join(assertion.get("failureMessages", []))
                import_error |= any(marker in messages for marker in IMPORT_ERRORS)
        runtime_errors = int(data.get("numRuntimeErrorTestSuites", 0) or 0) + int(import_error)
        failed_on_base = code != 0 and bool(failed) and runtime_errors == 0
        return {"failedOnBase": failed_on_base, "failedTests": len(failed),
                "runtimeErrors": runtime_errors, "output": output[-MAX_OUTPUT:]}
    finally:
        for tree in ("src", "public"):
            current = workspace / tree
            if current.exists():
                shutil.rmtree(current)
            saved = backup / tree
            if saved.exists():
                shutil.copytree(saved, current, symlinks=True)
        shutil.rmtree(backup, ignore_errors=True)
        report.unlink(missing_ok=True)

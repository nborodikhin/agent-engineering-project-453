"""Isolated application checkout and bounded command execution for repair."""

import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import time
import urllib.error
import urllib.request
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


def _run(argv, cwd, *, timeout=30, env=None, stdin_data=None):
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
            argv, cwd=cwd, env=env,
            stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True,
            text=True, errors="replace",
        )
        try:
            output, _ = process.communicate(input=stdin_data, timeout=timeout)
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
            _, revision_output = _run(["git", "rev-list", "--max-parents=0", "HEAD"], workspace)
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


def verify_app(workspace, env, route, timeout=DEFAULT_TIMEOUT, release="candidate"):
    """Run fixed control and route-specific requests against a fresh app process."""
    if route not in {"/api/search", "/api/cart", "/api/orders"}:
        return {"passed": False, "targetPassed": False, "controlsPassed": False,
                "errors": 0, "successes": 0, "checks": [], "error": "UNSUPPORTED_ROUTE"}
    data_dir = workspace / ".verification-data"
    shutil.rmtree(data_dir, ignore_errors=True)
    data_dir.mkdir()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    run_id = "incident-independent-check"
    process_env = {**env, "HOST": "127.0.0.1", "PORT": str(port), "DATA_DIR": str(data_dir),
                   "RELEASE": release, "RUN_ID": run_id}
    process = subprocess.Popen(["node", "src/server.ts"], cwd=workspace, env=process_env,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, start_new_session=True)
    checks = []

    def request(name, method, path, body=None, predicate=lambda _: True):
        payload = None if body is None else json.dumps(body).encode()
        request_obj = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}", data=payload, method=method,
            headers={"x-run-id": run_id, "content-type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request_obj, timeout=2) as response:
                status = response.status
                value = json.loads(response.read().decode())
            passed = 200 <= status < 300 and predicate(value)
            detail = ""
        except urllib.error.HTTPError as error:
            status = error.code
            try:
                value = json.loads(error.read().decode())
            except (OSError, ValueError):
                value = None
            passed, detail = False, str(error)[:500]
        except (OSError, ValueError, urllib.error.URLError) as error:
            status, value, passed, detail = 0, None, False, str(error)[:500]
        check = {"name": name, "status": status, "passed": bool(passed)}
        if value is not None:
            check["actual"] = json.dumps(value, ensure_ascii=False, separators=(",", ":"))[:1200]
        if detail:
            check["detail"] = detail
        checks.append(check)
        return value

    deadline = time.monotonic() + min(timeout, 15)
    try:
        while time.monotonic() < deadline:
            if process.poll() is not None:
                break
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=0.3):
                    break
            except (OSError, urllib.error.URLError):
                time.sleep(0.05)
        else:
            raise WorkspaceError("APP_START_TIMEOUT")
        if process.poll() is not None:
            output = process.stdout.read(4000).decode("utf-8", errors="replace") if process.stdout else ""
            raise WorkspaceError("APP_START_FAILED", output)

        catalog = request("control:catalog", "GET", "/api/products",
                          predicate=lambda data: isinstance(data, dict) and isinstance(data.get("products"), list)
                          and len(data["products"]) == 3)
        products = catalog.get("products", []) if isinstance(catalog, dict) else []
        if products:
            first = products[0]
            request("control:cart", "GET", "/api/cart", predicate=lambda data:
                    isinstance(data, dict) and data.get("total") == first.get("price")
                    and isinstance(data.get("lines"), list) and len(data["lines"]) == 1)
            request("control:coupon", "POST", "/api/orders",
                    {"items": [{"productId": first.get("id"), "quantity": 1}], "coupon": "WELCOME"},
                    predicate=lambda data: isinstance(data, dict) and data.get("total") == round(first.get("price", 0) * .9)
                    and type(data.get("id")) is int)
        else:
            checks.extend({"name": name, "status": 0, "passed": False} for name in
                          ("control:cart", "control:coupon"))
        if route == "/api/search":
            for index, term in enumerate(("Книга", "бЛоКнОт", "not-a-product-739")):
                code, url = _run(["node", "--input-type=module", "-e",
                    "import { searchUrl } from './public/api.js'; let s=''; for await (const c of process.stdin) s+=c; console.log(searchUrl(JSON.parse(s)));"],
                    workspace, timeout=5, env=process_env, stdin_data=json.dumps(term))
                expected = [item.get("id") for item in products
                            if term.casefold() in str(item.get("name", "")).casefold()]
                path = url.strip().split("\n")[-1] if code == 0 else "/__client_url_failed__"
                request(f"target:search:{index}", "GET", path,
                        predicate=lambda data, ids=expected: isinstance(data, dict)
                        and [item.get("id") for item in data.get("products", [])] == ids)
        elif route == "/api/cart":
            for index in range(3):
                request(f"target:cart:{index}", "GET", "/api/cart?saved=1", predicate=lambda data:
                        isinstance(data, dict) and bool(products) and data.get("total") == products[0].get("price")
                        and isinstance(data.get("lines"), list) and len(data["lines"]) == 1
                        and data["lines"][0].get("productId") == products[0].get("id"))
        else:
            for quantity in range(1, 4):
                request(f"target:order:{quantity}", "POST", "/api/orders",
                        {"items": [{"productId": products[0].get("id") if products else None,
                                    "quantity": quantity}]}, predicate=lambda data, n=quantity:
                        isinstance(data, dict) and bool(products)
                        and data.get("total") == products[0].get("price") * n
                        and type(data.get("id")) is int)
    except WorkspaceError as error:
        checks.append({"name": "server", "status": 0, "passed": False, "detail": error.code})
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
        shutil.rmtree(data_dir, ignore_errors=True)
    controls = [item for item in checks if item["name"].startswith("control:")]
    targets = [item for item in checks if item["name"].startswith("target:")]
    controls_passed = len(controls) == 3 and all(item["passed"] for item in controls)
    target_passed = len(targets) == 3 and all(item["passed"] for item in targets)
    return {"passed": controls_passed and target_passed, "targetPassed": target_passed,
            "controlsPassed": controls_passed, "errors": sum(not x["passed"] for x in targets),
            "successes": sum(x["passed"] for x in targets), "checks": checks,
            "release": release, "runId": run_id}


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
        report_failures = []
        for suite in data.get("testResults", []):
            for assertion in suite.get("assertionResults", []):
                if assertion.get("status") == "failed":
                    report_failures.extend(assertion.get("failureMessages", []))
            report_failures.extend(suite.get("failureMessages", []))
        details = "\n".join(report_failures)
        combined = output + ("\n" if output and details else "") + details
        return {"failedOnBase": failed_on_base, "failedTests": len(failed),
                "runtimeErrors": runtime_errors, "output": combined[-MAX_OUTPUT:]}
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

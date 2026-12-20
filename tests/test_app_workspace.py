import json
import subprocess
from pathlib import Path

from incident_agent import app_workspace
from incident_agent.app_workspace import (
    clean_environment,
    run_baseline_regression,
    safe_write,
)
from incident_agent.workflow import run_tool_operation


def test_write_file_only_creates_allowed_files(tmp_path):
    assert safe_write(tmp_path, "tests/new.test.ts", "it('works', () => {});", set())["ok"]
    assert safe_write(tmp_path, "tests/old.test.ts", "changed", {"tests/old.test.ts"}) == {
        "ok": False, "error": "PATH_DENIED",
    }
    assert safe_write(tmp_path, ".github/workflows/check.yml", "bad", set())["error"] == "PATH_DENIED"
    assert safe_write(tmp_path, "src/telemetry.ts", "bad", set())["error"] == "PATH_DENIED"


def test_app_environment_uses_project_paths_and_omits_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "github-secret")
    monkeypatch.setenv("MODEL_API_KEY", "model-secret")
    store = tmp_path / "store"
    cache = tmp_path / "cache"
    env = clean_environment(tmp_path, store, cache)
    assert env["APP_PNPM_STORE"] == str(store)
    assert env["APP_PNPM_CACHE"] == str(cache)
    assert env["XDG_CACHE_HOME"] == str(cache)
    assert Path(env["TMPDIR"]).parent == tmp_path
    assert "GITHUB_TOKEN" not in env
    assert "MODEL_API_KEY" not in env


def test_baseline_failure_requires_assertion_and_no_runtime_error(tmp_path, monkeypatch):
    workspace = tmp_path
    (workspace / "src").mkdir()
    (workspace / "src/app.ts").write_text("candidate", encoding="utf-8")
    report = {
        "numRuntimeErrorTestSuites": 0,
        "testResults": [{"assertionResults": [{"status": "failed", "fullName": "checks value",
                                                   "failureMessages": ["expected result"]}]}],
    }

    def fake_run(argv, cwd, **kwargs):
        if argv[0] == "git":
            if "restore" in argv:
                (workspace / "src/app.ts").write_text("baseline", encoding="utf-8")
            if "clean" in argv:
                pass
            return 0, ""
        Path(argv[-1].split("=", 1)[1]).write_text(json.dumps(report), encoding="utf-8")
        return 1, ""

    import incident_agent.app_workspace as module
    monkeypatch.setattr(module, "_run", fake_run)
    monkeypatch.setattr(module.subprocess, "run", lambda *args, **kwargs: None)
    result = run_baseline_regression(workspace, "base", ["tests/a.test.ts"], {})
    assert result["failedOnBase"] is True
    assert result["failedTests"] == 1
    assert result["runtimeErrors"] == 0


def test_baseline_run_restores_candidate_after_testing_original_source(tmp_path, monkeypatch):
    workspace = tmp_path
    (workspace / "src").mkdir()
    (workspace / "public").mkdir()
    (workspace / "tests").mkdir()
    source = workspace / "src" / "search.ts"
    source.write_text("baseline", encoding="utf-8")
    (workspace / "public" / "api.js").write_text("baseline client", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=workspace, check=True)
    subprocess.run(["git", "add", "src/search.ts", "public/api.js"], cwd=workspace, check=True)
    subprocess.run([
        "git", "-c", "user.name=Test", "-c", "user.email=test@invalid", "commit", "-qm", "base",
    ], cwd=workspace, check=True)
    base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=workspace, text=True).strip()
    source.write_text("candidate fix", encoding="utf-8")
    test_file = workspace / "tests" / "new.test.ts"
    test_file.write_text("test", encoding="utf-8")
    original_run = app_workspace._run
    report = {
        "numRuntimeErrorTestSuites": 0,
        "testResults": [{"assertionResults": [{"status": "failed", "failureMessages": ["assertion"]}]}],
    }

    def fake_run(argv, cwd, **kwargs):
        if argv[0] == "git":
            return original_run(argv, cwd, **kwargs)
        assert source.read_text(encoding="utf-8") == "baseline"
        assert test_file.read_text(encoding="utf-8") == "test"
        Path(argv[-1].split("=", 1)[1]).write_text(json.dumps(report), encoding="utf-8")
        return 1, ""

    monkeypatch.setattr(app_workspace, "_run", fake_run)
    result = run_baseline_regression(workspace, base_sha, ["tests/new.test.ts"], {})
    assert result["failedOnBase"] is True
    assert source.read_text(encoding="utf-8") == "candidate fix"
    assert test_file.read_text(encoding="utf-8") == "test"


def test_tools_operation_uses_isolated_copy_and_returns_new_test(tmp_path, monkeypatch):
    monkeypatch.setattr(app_workspace, "PROJECT_ROOT", tmp_path)
    event = {
        "event_id": "e1", "release": "source-sha", "tags": {"route": "/api/search"},
        "exception": {"values": [{"type": "Error", "stacktrace": {"frames": [
            {"filename": "/app/src/search.ts", "function": "search", "in_app": True},
        ]}}]},
    }
    result = run_tool_operation({
        "event": event,
        "repository": {"files": {"src/search.ts": "export const search = true;\n"}},
        "calls": [
            {"id": "event", "name": "read_event", "arguments": {}},
            {"id": "source", "name": "read_file", "arguments": {"path": "src/search.ts"}},
            {"id": "write", "name": "write_file", "arguments": {
                "path": "tests/regression.test.ts", "content": "test('regression', () => {});\n",
            }},
            {"id": "denied", "name": "write_file", "arguments": {
                "path": ".github/workflows/check.yml", "content": "bad",
            }},
        ],
    })
    assert result["results"][0]["data"] == event
    assert result["results"][1]["data"]["lines"] == ["export const search = true;"]
    assert result["results"][2] == {"id": "write", "ok": True,
                                    "data": {"written": "tests/regression.test.ts"}}
    assert result["results"][3]["error"] == "PATH_DENIED"
    assert result["changedFiles"] == {"tests/regression.test.ts": "test('regression', () => {});\n"}
    assert len(result["baseSha"]) == 40

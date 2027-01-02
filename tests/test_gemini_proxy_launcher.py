"""Offline coverage for the native Gemini proxy launcher."""
import io
import json
import os
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts import claude_proxy, gemini_model_probe

ROOT = Path(__file__).resolve().parents[1]


def test_gemini_catalog(monkeypatch):
    monkeypatch.setenv("CLIPROXY_API_KEY", "fixture-key")
    with patch.object(claude_proxy.urllib.request, "urlopen", return_value=io.BytesIO(
        b'{"data":[{"id":"gemini-test"}]}'
    )):
        claude_proxy.check_models("http://localhost:8317", ["gemini-test"], "gemini")
    with patch.object(claude_proxy.urllib.request, "urlopen", return_value=io.BytesIO(
        b'{"data":[]}'
    )), pytest.raises(ValueError, match="Configure Gemini credentials"):
        claude_proxy.check_models("http://localhost:8317", ["gemini-test"], "gemini")


def test_probe_expired_login_hint(monkeypatch):
    monkeypatch.setenv("CLIPROXY_API_KEY", "fixture-key")
    body = io.BytesIO(b'{"error":{"code":"internal_server_error","message":"auth_unavailable: no auth"}}')
    error = claude_proxy.urllib.error.HTTPError("http://x", 503, "unavailable", {}, body)
    with patch.object(claude_proxy.urllib.request, "urlopen", side_effect=error), \
            pytest.raises(ValueError, match="run: cliproxyapi --claude-login"):
        claude_proxy.probe_models("http://localhost:8317", ["claude-test"], "claude")


def test_hidden_codex_model_reports_overload(monkeypatch):
    monkeypatch.setenv("CLIPROXY_API_KEY", "fixture-key")
    body = io.BytesIO(b'{"error":{"message":"auth_unavailable; last upstream error: server_is_overloaded"}}')
    error = claude_proxy.urllib.error.HTTPError("http://x", 503, "unavailable", {"Retry-After": "83"}, body)
    with patch.object(claude_proxy.urllib.request, "urlopen", side_effect=[io.BytesIO(b'{"data":[]}'), error]), \
            pytest.raises(ValueError, match="upstream server is overloaded; resets in 83") as failure:
        claude_proxy.check_models("http://localhost:8317", ["gpt-test"], "codex", probe=True)
    assert "login" not in str(failure.value)


def test_probe_accepts_working_model_missing_from_catalog(monkeypatch):
    monkeypatch.setenv("CLIPROXY_API_KEY", "fixture-key")
    catalog = io.BytesIO(b'{"data":[{"id":"gpt-listed"}]}')
    answer = b'{"choices":[{"message":{"content":"OK"}}]}'
    with patch.object(claude_proxy.urllib.request, "urlopen",
                      side_effect=[catalog, io.BytesIO(answer), io.BytesIO(answer)]) as send:
        claude_proxy.check_models("http://localhost:8317", ["gpt-listed", "gpt-hidden"], "codex", probe=True)
    assert [json.loads(call.args[0].data)["model"] for call in send.call_args_list[1:]] == ["gpt-listed", "gpt-hidden"]


@pytest.mark.parametrize("body,reason", [
    (b'{"choices":[{"message":{"content":""}}]}', "no answer text"),
    (b'{"choices":[]}', "invalid completion"),
])
def test_empty_probe_fails(monkeypatch, body, reason):
    monkeypatch.setenv("CLIPROXY_API_KEY", "fixture-key")
    with patch.object(claude_proxy.urllib.request, "urlopen", return_value=io.BytesIO(body)), \
            pytest.raises(ValueError, match=reason):
        claude_proxy.probe_models("http://localhost:8317", ["gpt-test"], "codex")


@pytest.mark.parametrize("mode,brew_status,check_only,probe_status", [
    ("proxy", "0", True, "0"), ("proxy", "1", True, "0"),
    ("direct", "0", True, "0"), ("direct", "0", True, "1"),
    ("proxy", "0", False, "0"), ("proxy", "0", False, "1"),
    ("direct", "0", False, "0"),
    ("vertex", "0", True, "0"), ("vertex", "0", True, "1"),
    ("vertex", "0", False, "0"),
])
def test_launcher(tmp_path, mode, brew_status, check_only, probe_status):
    root = tmp_path / "repo with spaces"
    (root / "scripts").mkdir(parents=True)
    (root / "bin").mkdir()
    script = root / "scripts/run_missing_today_gemini.sh"
    shutil.copy2(ROOT / "scripts/run_missing_today_gemini.sh", script)
    shutil.copy2(ROOT / "scripts/default_tickers.sh", root / "scripts/default_tickers.sh")
    shutil.copy2(ROOT / "scripts/track_record.sh", root / "scripts/track_record.sh")
    shutil.copy2(ROOT / "scripts/report_guard.py", root / "scripts/report_guard.py")
    (root / "cli").mkdir()
    for helper in ("__init__.py", "report_fields.py"):
        shutil.copy2(ROOT / "cli" / helper, root / "cli" / helper)
    programs = {
        "brew": 'echo "brew $*" >> "$CAPTURE"\nexit "$BREW_STATUS"',
        "gcloud": 'echo gcloud-project',
        "python": '[ "$1" = -c ] && exit 0\necho python >> "$CAPTURE"\nif [ "$2" = --key ]; then echo fixture-key; elif [ "$1" = -m ]; then [ "$2" = scripts.gemini_model_probe ] && exit "$PROBE_STATUS"; else [ "$3" = gemini ]; fi',
        "uv": '''
[ "$TRADINGAGENTS_REPORTS_DIR" = "$PWD/docs" ] || exit 2
[ "$TRADINGAGENTS_LLM_PROVIDER" = google ] || exit 3
case " $* " in *" --depth 5 "*) ;; *) exit 16 ;; esac  # rounds the recursion limit holds
if [ "$TRADINGAGENTS_GEMINI_MODE" = proxy ]; then
  [ "$GOOGLE_API_KEY" = fixture-key ] || exit 4
  [ -z "${GEMINI_API_KEY:-}" ] || exit 9
  [ "$GOOGLE_GENAI_USE_VERTEXAI" = false ] || exit 5
  [ "$TRADINGAGENTS_LLM_BACKEND_URL" = http://127.0.0.1:8317 ] || exit 6
elif [ "$TRADINGAGENTS_GEMINI_MODE" = direct ]; then
  [ "$GOOGLE_API_KEY" = direct-key ] || exit 7
  [ -z "${GEMINI_API_KEY:-}" ] || exit 10
  [ "$TRADINGAGENTS_LLM_BACKEND_URL" = https://generativelanguage.googleapis.com ] || exit 8
else
  [ "$GOOGLE_GENAI_USE_VERTEXAI" = true ] || exit 11
  [ "$GOOGLE_CLOUD_PROJECT" = gcloud-project ] || exit 12
  [ "$GOOGLE_CLOUD_LOCATION" = global ] || exit 13
  [ -z "$TRADINGAGENTS_LLM_BACKEND_URL" ] || exit 14
fi
report=docs/NVDA/20000101_gemini-test_20000102_030405
mkdir -p "$report/1_analysts" "$report/3_trading" "$report/5_portfolio"
for stage in complete_report.md 1_analysts/market.md 3_trading/trader.md 5_portfolio/decision.md; do
  echo "Price Target: 120" > "$report/$stage"
done
''',
    }
    for name, body in programs.items():
        p = root / "bin" / name
        p.write_text("#!/bin/bash\n" + body + "\n")
        p.chmod(0o755)
    capture = root / "calls"
    env = {"PATH": str(root / "bin") + os.pathsep + os.defpath,
           "TRADINGAGENTS_TRACK_RECORD": "",
           "TRADINGAGENTS_PYTHON": str(root / "bin/python"),
           "TRADINGAGENTS_GEMINI_MODE": mode, "BREW_STATUS": brew_status,
           "PROBE_STATUS": probe_status,
           "CAPTURE": str(capture), "TRADINGAGENTS_DATE": "2000-01-01",
           "TRADINGAGENTS_DEEP_MODEL": "gemini-test", "GOOGLE_API_KEY": "direct-key",
           "GEMINI_API_KEY": "stale-key",
           "TA_LOGDIR": str(root / "logs"), "TRADINGAGENTS_REPORTS_DIR": "/.../docs"}
    result = subprocess.run(["bash", str(script), "--check-only" if check_only else "NVDA"],
                            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=10)
    expected_status = int(probe_status == "1" or (mode == "proxy" and brew_status == "1"))
    assert result.returncode == expected_status, result.stdout + result.stderr
    calls = capture.read_text().splitlines() if capture.exists() else []
    assert calls == (["python"] if mode in ("direct", "vertex") else
                     ["brew services start cliproxyapi"] +
                     ([] if brew_status == "1" else ["python", "python", "python"]))
    assert (root / "docs").exists() is (not check_only and expected_status == 0)
    if not check_only and expected_status == 0:
        assert f"concurrency={2 if mode == 'proxy' else 10}\n" in result.stdout


@pytest.mark.parametrize("mode", ["proxy", "direct", "vertex"])
def test_mode_default_model(tmp_path, mode):
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    (root / "bin").mkdir()
    script = root / "scripts/run_missing_today_gemini.sh"
    shutil.copy2(ROOT / "scripts/run_missing_today_gemini.sh", script)
    brew = root / "bin/brew"
    brew.write_text("#!/bin/bash\nexit 0\n")
    brew.chmod(0o755)
    python = root / "bin/python"
    python.write_text(
        '#!/bin/bash\nif [ "$2" = --key ]; then echo fixture-key; '
        'elif [ "$1" = -m ]; then printf "%s\\n" "$@" > "$CAPTURE"; fi\n'
    )
    python.chmod(0o755)
    capture = root / "probe_args"
    env = {
        "PATH": str(root / "bin") + os.pathsep + os.defpath,
        "TRADINGAGENTS_TRACK_RECORD": "",
        "TRADINGAGENTS_PYTHON": str(python),
        "TRADINGAGENTS_GEMINI_MODE": mode,
        "CAPTURE": str(capture),
        "GOOGLE_CLOUD_PROJECT": "fixture-project",
    }
    result = subprocess.run(
        ["bash", str(script), "--check-only"], cwd=tmp_path,
        env=env, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert capture.read_text().splitlines()[-1] == "gemini-4-neon"


@pytest.mark.parametrize("env_project,dotenv,gcloud_project,expected", [
    ("env-project", "dotenv-project", "gcloud-project", ("env-project", "europe-west4")),
    (None, "dotenv-project", "gcloud-project", ("dotenv-project", "europe-west4")),
    (None, "", "gcloud-project", ("gcloud-project", "global")),
    (None, "", "", None),
])
def test_vertex_project_source(tmp_path, env_project, dotenv, gcloud_project, expected):
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    (root / "bin").mkdir()
    script = root / "scripts/run_missing_today_gemini.sh"
    shutil.copy2(ROOT / "scripts/run_missing_today_gemini.sh", script)
    programs = {
        "gcloud": 'echo "$GCLOUD_PROJECT"',
        # python -c is the .env lookup; dotenv sets a location along with its project.
        "python": 'if [ "$1" = -c ]; then\n'
                  '  [ "$3" = GOOGLE_CLOUD_PROJECT ] && echo "$DOTENV"\n'
                  '  [ "$3" = GOOGLE_CLOUD_LOCATION ] && [ -n "$DOTENV" ] && echo europe-west4\n'
                  '  exit 0\nfi\n'
                  'echo "$GOOGLE_CLOUD_PROJECT $GOOGLE_CLOUD_LOCATION" >> "$CAPTURE"',
    }
    for name, body in programs.items():
        program = root / "bin" / name
        program.write_text("#!/bin/bash\n" + body + "\n")
        program.chmod(0o755)
    capture = root / "probe_env"
    env = {
        "PATH": str(root / "bin") + os.pathsep + os.defpath,
        "TRADINGAGENTS_TRACK_RECORD": "",
        "TRADINGAGENTS_PYTHON": str(root / "bin/python"),
        "TRADINGAGENTS_GEMINI_MODE": "vertex",
        "CAPTURE": str(capture), "DOTENV": dotenv, "GCLOUD_PROJECT": gcloud_project,
    }
    if env_project:
        env["GOOGLE_CLOUD_PROJECT"] = env_project
    result = subprocess.run(
        ["bash", str(script), "--check-only"], cwd=tmp_path,
        env=env, capture_output=True, text=True, timeout=10,
    )
    if expected is None:
        assert result.returncode == 1
        assert "Vertex AI needs a project" in result.stderr
        assert not capture.exists()
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert capture.read_text().split() == list(expected)


def test_probe_reports_exhausted_quota(monkeypatch):
    monkeypatch.setattr(gemini_model_probe, "client_key", lambda: "fixture-key")
    with patch.object(gemini_model_probe.genai, "Client") as client:
        client.return_value.models.generate_content.side_effect = Exception(
            "429 {'error': {'code': 'model_cooldown', "
            "'message': 'Individual quota reached', 'reset_time': '167h55m44s'}}"
        )
        with pytest.raises(RuntimeError, match=r"upstream quota exhausted \(resets in 167h55m44s\)"):
            gemini_model_probe.probe_models("http://localhost:8317", ["gemini-test"], "high", "proxy")


def test_probe_reports_depleted_prepay_credits_not_rate_limit(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "direct-key")
    with patch.object(gemini_model_probe.genai, "Client") as client:
        client.return_value.models.generate_content.side_effect = Exception(
            "402 RESOURCE_EXHAUSTED. {'error': {'code': 402, 'message': "
            "'Your prepayment credits are depleted.', 'status': 'RESOURCE_EXHAUSTED'}}"
        )
        with pytest.raises(RuntimeError, match="prepayment credits are depleted"):
            gemini_model_probe.probe_models(
                "https://generativelanguage.googleapis.com", ["gemini-test"], "high", "direct"
            )


def test_probe_checks_duplicate_model_once(monkeypatch):
    monkeypatch.setattr(gemini_model_probe, "client_key", lambda: "fixture-key")
    with patch.object(gemini_model_probe.genai, "Client") as client:
        gemini_model_probe.probe_models(
            "http://localhost:8317", ["gemini-test", "gemini-test"], "high", "proxy"
        )
        client.return_value.models.generate_content.assert_called_once()


def test_direct_probe_uses_google_key(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "direct-key")
    with patch.object(gemini_model_probe.genai, "Client") as client:
        gemini_model_probe.probe_models(
            "https://generativelanguage.googleapis.com", ["gemini-3.8-flash"], "high", "direct"
        )
        assert client.call_args.kwargs["api_key"] == "direct-key"
        config = client.return_value.models.generate_content.call_args.kwargs["config"]
        assert config.automatic_function_calling.disable is True


def test_vertex_probe_uses_project_not_key(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "direct-key")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "fixture-project")
    monkeypatch.delenv("GOOGLE_CLOUD_LOCATION", raising=False)
    with patch.object(gemini_model_probe.genai, "Client") as client:
        gemini_model_probe.probe_models("", ["gemini-test"], "high", "vertex")
    kwargs = client.call_args.kwargs
    assert kwargs["vertexai"] is True
    assert (kwargs["project"], kwargs["location"]) == ("fixture-project", "global")
    assert "api_key" not in kwargs
    assert kwargs["http_options"].base_url is None


def test_probe_classifies_by_status_not_project_digits(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "fixture-project")
    with patch.object(gemini_model_probe.genai, "Client") as client:
        client.return_value.models.generate_content.side_effect = Exception(
            "404 NOT_FOUND. {'error': {'code': 404, 'message': 'Publisher model "
            "`projects/p-4025034290/locations/us-central1/publishers/google/models/x` "
            "was not found'}}"
        )
        with pytest.raises(RuntimeError, match="Exception: 404 NOT_FOUND") as failure:
            gemini_model_probe.probe_models("", ["gemini-test"], "high", "vertex")
    assert "prepayment" not in str(failure.value)

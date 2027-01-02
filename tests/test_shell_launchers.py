"""Shell parsing and completion when a launcher is edited during a long run."""

import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("script", sorted((ROOT / "scripts").glob("*.sh")), ids=lambda p: p.name)
def test_shell_syntax(script):
    result = subprocess.run(["/bin/bash", "-n", str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("name", [
    "run_missing_today_gpt.sh", "run_missing_today_claude.sh",
    "run_missing_today_gemini.sh", "run_all_today.sh", "publish_site.sh",
])
@pytest.mark.parametrize("worker_fails", [False, True])
def test_edit_during_worker_preserves_completion(tmp_path, name, worker_fails):
    root = tmp_path / "repo with spaces"
    (root / "scripts").mkdir(parents=True)
    (root / "bin").mkdir()
    (root / ".venv/bin").mkdir(parents=True)
    script = root / "scripts" / name
    shutil.copy2(ROOT / "scripts" / name, script)
    shutil.copy2(ROOT / "scripts/default_tickers.sh", root / "scripts/default_tickers.sh")
    shutil.copy2(ROOT / "scripts/track_record.sh", root / "scripts/track_record.sh")
    shutil.copy2(ROOT / "scripts/report_guard.py", root / "scripts/report_guard.py")
    (root / "cli").mkdir(exist_ok=True)
    for helper in ("__init__.py", "report_fields.py"):
        shutil.copy2(ROOT / "cli" / helper, root / "cli" / helper)
    original = script.read_text()

    worker = root / "worker.py"
    worker.write_text('''import os, sys, time
from pathlib import Path
root = Path(os.environ["SMOKE_ROOT"])
(root / "ready").touch()
deadline = time.monotonic() + 10
while not (root / "release").exists():
    if time.monotonic() > deadline:
        raise SystemExit("test did not release worker")
    time.sleep(0.01)
if os.environ["SMOKE_FAIL"] == "1":
    raise SystemExit(17)
if sys.argv[1].endswith("build_publish_site.py"):
    raise SystemExit(0)
value = lambda flag: sys.argv[sys.argv.index(flag) + 1]
if value("--date") != "2000-01-01":  # cli.main rejects compact dates
    raise SystemExit("bad --date " + value("--date"))
slug = value("--deep-model").translate(str.maketrans({"/": "-", ":": "-", ".": "-"}))
report = Path(os.environ["TRADINGAGENTS_REPORTS_DIR"]) / value("--ticker") / (value("--date").replace("-", "") + "_" + slug + "_20000102_030405")
report.mkdir(parents=True)
for stage in ("complete_report.md", "1_analysts/market.md", "3_trading/trader.md", "5_portfolio/decision.md"):
    path = report / stage
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("Price Target: 120")
''')
    wrapper = f'#!/bin/bash\nexec {shlex.quote(sys.executable)} {shlex.quote(str(worker))} "$@"\n'
    programs = {
        "bin/uv": wrapper,
        ".venv/bin/python": wrapper,
        "bin/probe-python": "#!/bin/bash\nexit 0\n",
        "bin/git": "#!/bin/bash\necho fixture-commit\n",
    }
    for path, body in programs.items():
        program = root / path
        program.write_text(body)
        program.chmod(0o755)

    env = {
        "PATH": str(root / "bin") + os.pathsep + os.defpath,
        "TRADINGAGENTS_TRACK_RECORD": "",
        "TRADINGAGENTS_MODE": "direct",
        "TRADINGAGENTS_PYTHON": str(root / "bin/probe-python"),
        "TRADINGAGENTS_DATE": "20000101",  # compact form must be normalized
        "TA_LOGDIR": str(root / "logs"),
        "SMOKE_ROOT": str(root),
        "SMOKE_FAIL": str(int(worker_fails)),
    }
    args = ["--dry-run"] if name == "publish_site.sh" else ["NVDA"]
    process = subprocess.Popen(
        ["/bin/bash", str(script), *args], env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        deadline = time.monotonic() + 5
        while not (root / "ready").exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert (root / "ready").exists(), "launcher did not reach the worker"
        # Rewrite in place to shift the file offsets of the final commands.
        # This reproduced the reported line-189 syntax error in the old GPT script.
        script.write_text(original.replace("set -", "# edit during run\n# another comment\nset -", 1))
        (root / "release").touch()
        stdout, stderr = process.communicate(timeout=10)
    finally:
        if process.poll() is None:
            (root / "release").touch()
            process.kill()
            process.communicate(timeout=10)

    expected = 17 if name == "publish_site.sh" and worker_fails else int(worker_fails)
    assert process.returncode == expected, stdout + stderr
    assert not stderr, stderr
    if name == "publish_site.sh":
        assert ("Dry run complete" in stdout) is (not worker_fails)
    else:
        assert "=== DONE:" in stdout
        assert ("STILL FAILING (check " in stdout) is worker_fails
        assert set((root / "logs").glob("*.log")) == {root / "logs/NVDA.log"}
    assert not (root / ".tradingagents/run_missing_today_gpt.lock").exists()


@pytest.mark.parametrize("name", [
    "run_missing_today_gpt.sh", "run_missing_today_claude.sh",
    "run_missing_today_gemini.sh", "run_all_today.sh", "run_batch_gpt.sh",
])
def test_invalid_date_fails_before_work(tmp_path, name):
    env = {"PATH": os.defpath, "TRADINGAGENTS_DATE": "2026/11/09", "TA_LOGDIR": str(tmp_path)}
    result = subprocess.run(["/bin/bash", str(ROOT / "scripts" / name), "NVDA"],
                            env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 1
    assert "TRADINGAGENTS_DATE must be YYYY-MM-DD or YYYYMMDD" in result.stderr


@pytest.mark.parametrize("provider", ["claude", "gpt", "gemini"])
@pytest.mark.parametrize("scenario", [
    "download", "failed_cached", "failed_empty", "explicit_empty", "explicit_path", "dotenv", "check_only",
])
def test_track_record_download(tmp_path, provider, scenario):
    root = tmp_path / "repo with spaces"
    (root / "scripts").mkdir(parents=True)
    (root / "bin").mkdir()
    name = f"run_missing_today_{provider}.sh"
    for helper in (name, "default_tickers.sh", "report_guard.py", "track_record.sh"):
        shutil.copy2(ROOT / "scripts" / helper, root / "scripts" / helper)
    (root / "cli").mkdir()
    for helper in ("__init__.py", "report_fields.py"):
        shutil.copy2(ROOT / "cli" / helper, root / "cli" / helper)
    programs = {
        "curl": '''#!/bin/bash
printf '%s\\n' "$*" >> "$DOWNLOADS"
while [ "$#" -gt 0 ]; do
  if [ "$1" = --output ]; then shift; output="$1"; fi
  shift
done
printf '%s' '{"sessions":42,"rows":[]}' > "$output"
case "$SCENARIO" in failed_*) exit 22 ;; esac
''',
        "uv": '''#!/bin/bash
printf '<%s>\\n' "${TRADINGAGENTS_TRACK_RECORD-unset}" >> "$WORKERS"
while [ "$#" -gt 0 ]; do
  if [ "$1" = --ticker ]; then shift; ticker="$1"; fi
  shift
done
report="docs/$ticker/20000101_fixture-model_20000102_030405"
mkdir -p "$report/1_analysts" "$report/3_trading" "$report/5_portfolio"
for stage in complete_report.md 1_analysts/market.md 3_trading/trader.md 5_portfolio/decision.md; do
  echo "Price Target: 120" > "$report/$stage"
done
''',
    }
    for program, body in programs.items():
        path = root / "bin" / program
        path.write_text(body)
        path.chmod(0o755)
    cached = root / ".tradingagents/track-record.json"
    if scenario == "failed_cached":
        cached.parent.mkdir()
        cached.write_text("last good copy")
    env = {
        "PATH": str(root / "bin") + os.pathsep + os.defpath,
        "TRADINGAGENTS_MODE": "direct", "TRADINGAGENTS_PYTHON": "/usr/bin/true",
        "TRADINGAGENTS_DATE": "2000-01-01", "TRADINGAGENTS_DEEP_MODEL": "fixture-model",
        "TRADINGAGENTS_TRACK_RECORD_URL": "https://fixture.invalid/record.json",
        "TA_LOGDIR": str(root / "logs"), "SCENARIO": scenario,
        "DOWNLOADS": str(root / "downloads"), "WORKERS": str(root / "workers"),
    }
    if scenario.startswith("explicit_"):
        env["TRADINGAGENTS_TRACK_RECORD"] = "" if scenario == "explicit_empty" else "/own record.json"
    if scenario == "dotenv":
        (root / ".env").write_text("TRADINGAGENTS_TRACK_RECORD=\n")
    args = ["--check-only"] if scenario == "check_only" else ["NVDA", "AMD"]
    result = subprocess.run(["/bin/bash", str(root / "scripts" / name), *args],
                            env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
    downloads = root / "downloads"
    if scenario in ("download", "failed_cached", "failed_empty"):
        assert len(downloads.read_text().splitlines()) == 1
        assert env["TRADINGAGENTS_TRACK_RECORD_URL"] in downloads.read_text()
    else:
        assert not downloads.exists()
    if scenario == "check_only":
        assert not (root / "workers").exists()
        assert not cached.exists()
        return
    expected = {
        "download": str(cached), "failed_cached": str(cached), "failed_empty": "",
        "explicit_empty": "", "explicit_path": "/own record.json", "dotenv": "unset",
    }[scenario]
    assert (root / "workers").read_text().splitlines() == [f"<{expected}>"] * 2
    if scenario == "download":
        assert cached.read_text() == '{"sessions":42,"rows":[]}'
    elif scenario == "failed_cached":
        assert cached.read_text() == "last good copy"
    else:
        assert not cached.exists()
    assert list(cached.parent.glob("track-record.json.*")) == []
    assert result.stderr.count("Warning:") == int(scenario.startswith("failed_"))

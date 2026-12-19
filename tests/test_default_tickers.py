import datetime as dt
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/default_tickers.sh"
GROUPS = ("INDEX", "AI", "BIG", "ALPHA", "CANDIDATES", "DEFAULT")
# Launchers source the file under these options with DATE already normalized.
PROBE = 'set -uo pipefail; source "$1" || exit 1; ' + "; ".join(f'echo "${{{g}_TICKERS[*]}}"' for g in GROUPS)
GDATE = shutil.which("gdate")


def tickers_for(date, tmp_path=None):
    """Return (all groups in order, DEFAULT_TICKERS); tmp_path puts GNU date first on PATH."""
    path = "/usr/bin:/bin"
    if tmp_path is not None:
        (tmp_path / "date").symlink_to(GDATE)
        path = f"{tmp_path}:{path}"
    # Keep TZ so the script's `date` fallback and dt.date.today() agree on the day.
    env = {"PATH": path, **{k: os.environ[k] for k in ("TZ",) if k in os.environ}}
    if date is not None:
        env["DATE"] = date
    out = subprocess.run(["/bin/bash", "-c", PROBE, "probe", str(SCRIPT)],
                         env=env, capture_output=True, text=True, check=True).stdout
    *groups, default = (line.split() for line in out.splitlines())
    return [t for g in groups for t in g], groups[0], default


# Two full weeks plus month, leap-day, and century boundaries.
DAYS = [dt.date(2026, 12, 14) + dt.timedelta(days=n) for n in range(14)] + [
    dt.date(2000, 1, 1), dt.date(2000, 1, 2), dt.date(2000, 2, 29), dt.date(2024, 2, 29),
    dt.date(2024, 3, 3), dt.date(2026, 1, 4), dt.date(2100, 2, 28), dt.date(2100, 3, 1),
]


@pytest.mark.parametrize("day", DAYS, ids=str)
@pytest.mark.parametrize("gnu", [False, pytest.param(True, marks=pytest.mark.skipif(not GDATE, reason="no gdate"))],
                         ids=("system-date", "gnu-date"))
def test_saturday_runs_every_group_other_days_only_index(day, gnu, tmp_path):
    every, index, default = tickers_for(day.isoformat(), tmp_path if gnu else None)
    assert default == (every if day.isoweekday() == 6 else index)


def test_unset_date_uses_today():
    before = dt.date.today()
    every, index, default = tickers_for(None)
    assert default in [every if d.isoweekday() == 6 else index for d in (before, dt.date.today())]


def test_unparseable_date_runs_only_index():
    _, index, default = tickers_for("not-a-date")
    assert default == index

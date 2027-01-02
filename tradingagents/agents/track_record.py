"""The published ratings' scored record, as it was known on a run's own date."""

import json
import logging
import math
from collections import Counter
from datetime import date

from tradingagents.agents.context import market_benchmark
from tradingagents.dataflows.config import get_config

logger = logging.getLogger(__name__)


def get_track_record_from_state(state) -> str:
    """The record for this run's ticker and date, or "" when it is off or unreadable.

    The index itself gets none: the record is about doing better or worse than it. The record is
    optional context, so a missing or broken file never ends a run.
    """
    path = get_config().get("track_record_path")
    if not path or market_benchmark(state["company_of_interest"]) is None:
        return ""
    try:
        with open(path, encoding="utf-8") as handle:
            return render_track_record(json.load(handle), state["company_of_interest"], state["trade_date"])
    except Exception as exc:
        logger.warning("Could not use the track record at %s: %s", path, exc)
        return ""


def render_track_record(record, ticker, as_of) -> str:
    """Gate ratings and results separately so replays see only their past."""
    as_of = date.fromisoformat(as_of).isoformat()
    sessions = record["sessions"]
    if type(sessions) is not int or sessions <= 0:
        raise ValueError("sessions must be a positive integer")
    ratings = ("Buy", "Overweight", "Hold", "Underweight", "Sell")
    prior = []
    usable = []
    for row in record["rows"]:
        rated_on = date.fromisoformat(row["date"]).isoformat()
        if rated_on >= as_of:
            continue
        if row["rating"] not in ratings:
            raise ValueError("unknown rating")
        prior.append(row)
        end = row["end_date"]
        if end is None or date.fromisoformat(end).isoformat() >= as_of:
            continue
        adjusted = row["adjusted"]
        if adjusted is None:
            continue
        if type(adjusted) not in (int, float) or not math.isfinite(adjusted):
            raise ValueError("adjusted must be finite")
        usable.append(row)

    long = [row for row in usable if row["rating"] in ("Buy", "Overweight")]
    short = [row for row in usable if row["rating"] in ("Underweight", "Sell")]
    if len(long) + len(short) < 50 or not long or not short:
        return ""

    usable.sort(key=lambda row: row["date"], reverse=True)
    recent = sorted(prior, key=lambda row: row["date"], reverse=True)[:200]
    counts = Counter(row["rating"] for row in recent)
    n, n_long, n_short, m = len(usable), len(long), len(short), len(recent)
    z = sum(row["adjusted"] > 0 for row in usable) / n * 100
    x = sum(row["adjusted"] > 0 for row in long) / n_long * 100
    w = sum(row["adjusted"] > 0 for row in short) / n_short * 100
    avg_long = sum(row["adjusted"] for row in long) / n_long
    avg_short = sum(row["adjusted"] for row in short) / n_short
    b, o, h, u, s = (counts[rating] / m * 100 for rating in ratings)
    lines = [
        f"- Track record of this process's published ratings. Each one is scored {sessions} trading sessions later as the stock's return minus its beta times the S&P 500's. Only results known before {as_of} are used:",
        f"  - {n} ratings from {usable[-1]['date']} to {usable[0]['date']}. Across all of them the stock beat the market {z:.0f}% of the time.",
        f"  - After Buy or Overweight ({n_long}) the stock beat the market {x:.0f}% of the time, by {avg_long:+.1%} on average. After Underweight or Sell ({n_short}) it beat the market {w:.0f}% of the time, by {avg_short:+.1%} on average.",
        f"  - The last {m} ratings before this run: Buy {b:.0f}%, Overweight {o:.0f}%, Hold {h:.0f}%, Underweight {u:.0f}%, Sell {s:.0f}%.",
    ]
    # Several models rate a ticker on one date with nearly the same outcome: list the date once, with their average.
    by_date = {}
    for row in usable:
        if row["ticker"].upper() == ticker.upper():
            by_date.setdefault(row["date"], []).append(row)
    if by_date:
        outcomes = "; ".join(
            f"{day} {'/'.join(r for r in ratings if r in {row['rating'] for row in rows})}, then "
            f"{sum(row['adjusted'] for row in rows) / len(rows):+.1%} against the market"
            for day, rows in list(by_date.items())[:5]
        )
        lines.append(f"  - {ticker.upper()}: {outcomes}.")
    lines.append(
        "  Ratings separate stocks only when the first group beats the market more often than the second. If nearly all recent ratings fall on one side, they are not separating stronger stocks from weaker ones."
    )
    return "\n".join(lines)

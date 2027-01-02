"""Scored context must contain only information available before the run."""

import json
from datetime import date, timedelta
from unittest.mock import MagicMock

import pytest

from tradingagents.agents.managers.portfolio_manager import create_portfolio_manager
from tradingagents.agents.managers.research_manager import create_research_manager
from tradingagents.agents.schemas import PortfolioDecision, ResearchPlan
from tradingagents.agents.track_record import render_track_record
from tradingagents.dataflows.config import run_config
from tradingagents.default_config import build_default_config

AS_OF = "2026-10-01"


@pytest.fixture
def record():
    outcomes = (
        [("Buy", 0.04)] * 20 + [("Overweight", -0.02)] * 10
        + [("Underweight", 0.01)] * 10 + [("Sell", -0.03)] * 10
        + [("Hold", 0.02), ("Hold", 0.02), ("Hold", 0.0), ("Hold", -0.02)]
    )
    rows = [
        {"ticker": "NVDA" if i >= 52 else "AMD", "model": "fixture",
         "date": (date(2026, 7, 1) + timedelta(days=i)).isoformat(),
         "end_date": "2026-09-15", "rating": rating, "adjusted": adjusted}
        for i, (rating, adjusted) in enumerate(outcomes)
    ]
    for i, rating in enumerate(("Buy", "Buy", "Overweight", "Hold", "Underweight", "Sell")):
        rows.append({"ticker": "NVDA", "model": "another-model",
                     "date": f"2026-09-0{i + 1}", "end_date": None,
                     "rating": rating, "adjusted": None})
    return {"sessions": 42, "through": "2026-12-31", "rows": rows}


def test_exact_text(record):
    assert render_track_record(record, "nvda", AS_OF) == (
        "- Track record of this process's published ratings. Each one is scored 42 trading sessions later as the stock's return minus its beta times the S&P 500's. Only results known before 2026-10-01 are used:\n"
        "  - 54 ratings from 2026-07-01 to 2026-08-23. Across all of them the stock beat the market 59% of the time.\n"
        "  - After Buy or Overweight (30) the stock beat the market 67% of the time, by +2.0% on average. After Underweight or Sell (20) it beat the market 50% of the time, by -1.0% on average.\n"
        "  - The last 60 ratings before this run: Buy 37%, Overweight 18%, Hold 8%, Underweight 18%, Sell 18%.\n"
        "  - NVDA: 2026-08-23 Hold, then -2.0% against the market; 2026-08-22 Hold, then +0.0% against the market.\n"
        "  Ratings separate stocks only when the first group beats the market more often than the second. If nearly all recent ratings fall on one side, they are not separating stronger stocks from weaker ones."
    )


def test_date_boundaries_and_replay(record):
    # Known ratings can enter the mix while their same-day results stay hidden.
    boundary = {"ticker": "NVDA", "model": "fixture", "date": "2026-09-30",
                "end_date": AS_OF, "rating": "Sell", "adjusted": 0.99}
    record["rows"].append(boundary)
    october = json.loads(json.dumps(record))
    october["through"] = "2026-09-30"
    october["rows"][-1].update(end_date=None, adjusted=None)
    expected = render_track_record(october, "NVDA", AS_OF)
    assert "54 ratings from" in expected
    assert "last 61 ratings" in expected
    assert "+99.0%" not in expected
    # A December file contains later ratings and outcomes for previously pending rows.
    for row in record["rows"]:
        if row["end_date"] is None:
            row.update(end_date="2026-11-01", adjusted=0.88)
    record["rows"].extend([
        dict(boundary, date=AS_OF, end_date="2026-09-01", adjusted=0.77),
        dict(boundary, date="2026-12-01", end_date="2026-12-31", adjusted=0.66),
    ])
    assert render_track_record(record, "NVDA", AS_OF) == expected


def test_minimum_and_both_sides(record):
    rows = record["rows"]
    record["rows"] = rows[:49] + rows[50:54]  # Holds do not meet the minimum.
    assert render_track_record(record, "NVDA", AS_OF) == ""
    record["rows"] = rows[:50]
    assert render_track_record(record, "NVDA", AS_OF)
    for row in record["rows"]:
        row["rating"] = "Buy"
    assert render_track_record(record, "NVDA", AS_OF) == ""
    for row in record["rows"]:
        row["rating"] = "Sell"
    assert render_track_record(record, "NVDA", AS_OF) == ""


def test_latest_200_and_five_ticker_results(record):
    for row in record["rows"][:54]:
        row["ticker"] = "NVDA"
    record["rows"].extend([
        {"ticker": "NVDA", "date": "2026-09-30", "rating": "Hold",
         "end_date": None, "adjusted": None}
        for _ in range(200)
    ])
    record["rows"].reverse()  # Input ordering must not replace date ordering.
    block = render_track_record(record, "NVDA", AS_OF)
    assert "last 200 ratings before this run: Buy 0%, Overweight 0%, Hold 100%, Underweight 0%, Sell 0%." in block
    ticker_line = next(line for line in block.splitlines() if "- NVDA:" in line)
    assert ticker_line.count("against the market") == 5
    assert "2026-08-23 Hold" in ticker_line
    assert "2026-08-19 Sell" in ticker_line
    assert "2026-08-18" not in ticker_line
    assert "  - MISSING:" not in render_track_record(record, "MISSING", AS_OF)


def test_models_rating_a_ticker_on_one_date_share_a_line(record):
    last = record["rows"][53]
    record["rows"].append(dict(last, model="another-model", rating="Underweight"))
    block = render_track_record(record, "NVDA", AS_OF)
    assert "2026-08-23 Hold/Underweight, then -2.0% against the market; 2026-08-22 Hold" in block


@pytest.fixture(params=["research", "portfolio"])
def capture_prompt(request):
    """The prompt one of the two managers sends under a given setting."""
    answers = {
        "research": ResearchPlan(recommendation="Hold", rationale="Balanced.", strategic_actions="Wait."),
        "portfolio": PortfolioDecision(rating="Hold", executive_summary="Wait.", investment_thesis="Balanced.",
                                       price_target=120, time_horizon="3 months"),
    }
    factory = {"research": create_research_manager, "portfolio": create_portfolio_manager}[request.param]
    state = {
        "company_of_interest": "NVDA", "trade_date": AS_OF, "past_context": "Prior lesson.",
        "investment_plan": "Research", "trader_investment_plan": "Trade",
        "market_report": "Market", "fundamentals_report": "Fundamentals",
        "investment_debate_state": {"history": "Debate", "count": 2},
        "risk_debate_state": dict.fromkeys((
            "history", "aggressive_history", "conservative_history", "neutral_history",
            "current_aggressive_response", "current_conservative_response",
            "current_neutral_response", "count",
        ), ""),
    }

    def capture(path, **changes):
        llm = MagicMock()
        llm.with_structured_output.return_value.invoke.return_value = answers[request.param]
        with run_config({"track_record_path": path}):
            factory(llm)({**state, **changes})
        return llm.with_structured_output.return_value.invoke.call_args.args[0]

    return capture


def test_an_unusable_file_changes_nothing_and_warns_once(tmp_path, capture_prompt, caplog):
    off = capture_prompt("")
    assert "Track record" not in off
    assert not caplog.records
    path = tmp_path / "record.json"
    for contents in (None, b"{broken", b"[]", b'{"sessions":42,"rows":[{}]}', b"\xff"):
        if contents is not None:
            path.write_bytes(contents)
        caplog.clear()
        assert capture_prompt(str(path)) == off
        assert [r.levelname for r in caplog.records] == ["WARNING"]


def test_both_managers_see_the_record_and_nothing_else_changes(tmp_path, record, capture_prompt):
    path = tmp_path / "record.json"
    path.write_text(json.dumps(record))
    block = render_track_record(record, "NVDA", AS_OF)
    on = capture_prompt(str(path))
    assert on.count(block) == 1
    assert on.replace(block, "").split() == capture_prompt("").split()
    assert capture_prompt(str(path), company_of_interest="SPY") == capture_prompt("", company_of_interest="SPY")


@pytest.mark.parametrize("value", ["", "/tmp/local-record.json"])
def test_environment_setting(monkeypatch, value):
    monkeypatch.setenv("TRADINGAGENTS_TRACK_RECORD", value)
    assert build_default_config()["track_record_path"] == value

"""New forecasts must name the scored quantity and a bounded expiry."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from cli.report_fields import (
    ForecastContractError,
    MissingPriceTargetError,
    parse_horizon,
    require_forecast_contract,
)
from tradingagents.agents.context import rating_scale
from tradingagents.agents.managers.portfolio_manager import create_portfolio_manager
from tradingagents.agents.managers.research_manager import create_research_manager
from tradingagents.agents.schemas import PortfolioDecision, ResearchPlan, render_pm_decision
from tradingagents.dataflows.config import run_config, set_config
from tradingagents.reporting import write_report_tree


@pytest.mark.parametrize("text, expected", [
    ("60d", ("days", 60)),
    ("3-6m", ("months", 6)),
    ("1 quarter", ("months", 3)),
    ("6w tactical; 12m target", ("months", 12)),
    ("6–8 weeks", ("days", 56)),
    ("1—3 months", ("months", 3)),
    ("21 trading days", ("sessions", 21)),
    ("21 calendar days", ("days", 21)),
    ("42 sessions", ("sessions", 42)),
    ("63 full trading days", ("sessions", 63)),
    ("2+ years", ("months", 24)),
    ("3-month", ("months", 3)),
    ("6 WEEKS; 2 MONTHS", ("months", 2)),
    ("30 sessions; 40 days", ("sessions", 30)),
    ("30 days; 1 month", ("months", 1)),
    ("next earnings", None),
    ("not provided", None),
    ("", None),
])
def test_horizon_matches_quant_research_scoring_rules(text, expected):
    assert parse_horizon(text) == expected


@pytest.mark.parametrize("horizon", [
    "3 months", "6-8 weeks", "21 trading days", "1-3 months", "90 days",
    "28 days", "93 days", "20 sessions", "1 quarter",
])
def test_contract_accepts_scoreable_horizons(horizon):
    require_forecast_contract(f"**Price Target**: 120\n**Time Horizon**: {horizon}")


@pytest.mark.parametrize("horizon", [
    "3-6 months", "36 months", "2 weeks", "next earnings", "not provided",
    "6 weeks tactical; 12 months for the target", "27 days", "94 days", "19 sessions", "",
])
def test_contract_rejects_unscoreable_horizons(horizon):
    with pytest.raises(ForecastContractError, match="Time Horizon"):
        require_forecast_contract(f"**Price Target**: 120\n**Time Horizon**: {horizon}")


def test_contract_checks_target_first_and_requires_the_horizon_field():
    with pytest.raises(MissingPriceTargetError):
        require_forecast_contract("**Price Target**: not provided\n**Time Horizon**: 36 months")
    with pytest.raises(ForecastContractError):
        require_forecast_contract("**Price Target**: 120\nThesis: 3 months")
    require_forecast_contract("| Price Target | 120 |\n| Time Horizon | 6-8 weeks |")


def _state(ticker="NVDA"):
    return {
        "company_of_interest": ticker,
        "investment_plan": "Research plan.",
        "trader_investment_plan": "Trader plan.",
        "investment_debate_state": {"history": "Bull and bear cases.", "count": 1},
        "risk_debate_state": dict.fromkeys((
            "history", "aggressive_history", "conservative_history", "neutral_history",
            "current_aggressive_response", "current_conservative_response",
            "current_neutral_response", "latest_speaker",
        ), "") | {"count": 1},
    }


def _decision(horizon):
    return PortfolioDecision(
        rating="Overweight", executive_summary="Build gradually.",
        investment_thesis="Report EPS 10 times a central multiple of 12 supports 120.",
        price_target=120, time_horizon=horizon,
    )


@pytest.mark.parametrize("ticker, config, benchmark, own_direction", [
    ("NVDA", {}, "SPY", False),
    ("7203.T", {}, "^N225", False),
    ("SPY", {}, "SPY", True),
    (" spy ", {}, "SPY", True),
    ("NVDA", {"benchmark_ticker": "QQQ"}, "QQQ", False),
    ("7203.T", {"benchmark_map": {".T": "TOPIX"}}, "TOPIX", False),
    ("JP225", {"benchmark_ticker": "^N225"}, "^N225", True),
])
def test_managers_send_the_same_benchmark_scale(ticker, config, benchmark, own_direction):
    prompts = []
    # A run's config wins over the process-wide fallback.
    set_config({"benchmark_ticker": "DIA"})
    with run_config({"benchmark_ticker": None, **config}):
        scale = rating_scale(ticker)
        for factory, answer in (
            (create_research_manager, ResearchPlan(
                recommendation="Overweight", rationale="Stronger case.", strategic_actions="Build.")),
            (create_portfolio_manager, _decision("3 months")),
        ):
            llm = MagicMock()
            llm.with_structured_output.return_value.invoke.return_value = answer
            factory(llm)(_state(ticker))
            prompts.append(llm.with_structured_output.return_value.invoke.call_args.args[0])
            llm.invoke.assert_not_called()

    for prompt in prompts:
        assert prompt.count(scale) == 1
    assert ("is the market benchmark itself" in scale) is own_direction
    assert (f"its beta times the return of {benchmark}" in scale) is not own_direction


@pytest.mark.parametrize("structured", [True, False], ids=["structured", "free-text"])
@pytest.mark.parametrize("corrected", [True, False], ids=["corrected", "still-bad"])
def test_portfolio_manager_corrects_horizon_once(structured, corrected):
    first = _decision("3-6 months")
    second = _decision("3 months" if corrected else "36 months")
    llm = MagicMock()
    if structured:
        llm.with_structured_output.return_value.invoke.return_value = first
        llm.invoke.return_value = SimpleNamespace(content=render_pm_decision(second))
    else:
        llm.with_structured_output.side_effect = NotImplementedError
        llm.invoke.side_effect = [SimpleNamespace(content=render_pm_decision(d)) for d in (first, second)]

    manager = create_portfolio_manager(llm)
    if corrected:
        result = manager(_state())
        assert result["final_trade_decision"] == render_pm_decision(second)
        assert result["final_rating"] == "Overweight"
    else:
        with pytest.raises(ForecastContractError):
            manager(_state())
    structured_calls = llm.with_structured_output.return_value.invoke.call_count
    assert structured_calls + llm.invoke.call_count == 2
    correction = llm.invoke.call_args.args[0]
    assert "Correction required:" in correction
    correction = correction.split("Correction required:")[1]
    assert "Price Target" in correction and "one positive absolute number" in correction
    assert "Time Horizon" in correction and "between 1 and 3 months" in correction
    assert "with a number and a unit" in correction


@pytest.mark.parametrize("horizon", [None, "3-6 months"])
def test_older_decisions_can_still_be_written(tmp_path, horizon):
    text = render_pm_decision(_decision(horizon))
    out = write_report_tree({"final_trade_decision": text}, "NVDA", tmp_path)
    assert text in out.read_text()

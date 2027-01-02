"""Saved evidence is replayed without fetching data or updating live-run logs."""

import copy
import json
import socket
import subprocess
import sys
from types import SimpleNamespace

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from langgraph.errors import GraphRecursionError
from pydantic import Field
from typer.testing import CliRunner

import cli.main as cli
from tradingagents import replay
from tradingagents.agents import (
    context as agent_context,
    create_bear_researcher,
    create_bull_researcher,
    schemas,
)
from tradingagents.dataflows import router
from tradingagents.dataflows.config import get_config, run_config
from tradingagents.default_config import build_default_config
from tradingagents.graph import setup, trading_graph
from tradingagents.graph.propagation import Propagator
from tradingagents.reporting import _header, report_settings, write_report_tree

DATE = "2026-10-14"
CELL = "NVDA/20261014_claude-opus-5-5_20261014_151138"
ORIGINAL = ("Rating: Hold\nCurrent Price: 221.30\nPrice Target: 245\n"
            "Confidence: Medium\nTime Horizon: 3-6 months")
REPLAYED = ("Rating: Overweight\nCurrent Price: 999\nPrice Target: 280\n"
            "Confidence: High\nTime Horizon: 6-12 months")


def _settings(mixed=False):
    config = build_default_config()
    config.update(llm_provider="anthropic", deep_think_provider="anthropic",
                  deep_think_llm="claude-opus-5-5", quick_think_llm="claude-sonnet-5-5",
                  quick_think_provider="openai" if mixed else "anthropic",
                  max_debate_rounds=2, max_risk_discuss_rounds=2)
    return report_settings(config, ["market", "social", "news", "fundamentals"])


def _saved_run(tmp_path, mixed=False):
    run_dir = tmp_path / "docs" / CELL
    state = Propagator().create_initial_state("NVDA", DATE)
    for key in ("market_report", "sentiment_report", "news_report", "fundamentals_report"):
        state[key] = f"Saved {key}\nCurrent Price: 221.30"
    # Trailing whitespace belongs to the model's answer, not to the separator.
    model = FakeListChatModel(responses=["Opening bull\n\n", "Opening bear\n",
                                         "Second bull\nwith detail  ", "Second bear\n\n"])
    for _ in range(2):
        state.update(create_bull_researcher(model)(state))
        state.update(create_bear_researcher(model)(state))
    state.update(investment_plan="ORIGINAL MANAGER", trader_investment_plan="ORIGINAL TRADER",
                 final_trade_decision=ORIGINAL, final_rating="Hold")
    state["risk_debate_state"].update(aggressive_history="OLD AGGRESSIVE",
                                     conservative_history="OLD CONSERVATIVE",
                                     neutral_history="OLD NEUTRAL", count=6)
    write_report_tree(state, "NVDA", run_dir, _settings(mixed), html=False)
    return run_dir, state


@pytest.mark.parametrize("mixed", [False, True])
def test_header_both_provider_forms(mixed):
    header = replay.parse_header(_header("NVDA", {"trade_date": DATE}, _settings(mixed)))
    assert header == {
        "ticker": "NVDA", "date": DATE,
        "llm_provider": "anthropic", "deep_think_provider": "anthropic",
        "deep_think_llm": "claude-opus-5-5",
        "quick_think_provider": "openai" if mixed else "anthropic",
        "quick_think_llm": "claude-sonnet-5-5",
        "max_debate_rounds": 2, "max_risk_discuss_rounds": 2,
        "analysts": ["market", "social", "news", "fundamentals"],
    }


@pytest.mark.parametrize("before,after,field", [
    ("# Trading Analysis Report: NVDA", "", "ticker"),
    (f"- Analysis date: {DATE}", "", "analysis date"),
    ("anthropic, deep claude-opus-5-5", "deep claude-opus-5-5", "provider/model"),
    ("quick claude-sonnet-5-5", "quick ?", "provider/model"),
    ("research debate rounds 2", "research debate rounds ?", "research debate rounds"),
    ("risk debate rounds 2", "risk debate rounds ?", "risk debate rounds"),
])
def test_broken_header_is_a_clear_error(before, after, field):
    text = _header("NVDA", {"trade_date": DATE}, _settings()).replace(before, after)
    with pytest.raises(ValueError, match=field):
        replay.parse_header(text)


def test_research_debate_round_trip_is_exact(tmp_path):
    run_dir, original = _saved_run(tmp_path)
    restored = replay.load_state(run_dir)
    assert restored["investment_debate_state"] == original["investment_debate_state"]
    for key in ("market_report", "sentiment_report", "news_report", "fundamentals_report"):
        assert restored[key] == original[key]
    fresh = Propagator().create_initial_state("NVDA", DATE)
    for key in ("messages", "past_context", "memory_note", "portfolio_context", "risk_debate_state"):
        assert restored[key] == fresh[key]
    assert "Resolved identity" not in restored["instrument_context"]
    assert not {"investment_plan", "trader_investment_plan", "final_trade_decision", "final_rating"} & restored.keys()


def test_unequal_turns_are_rejected(tmp_path):
    run_dir, _ = _saved_run(tmp_path)
    (run_dir / "2_research" / "bear.md").write_text("\nBear Analyst: just one", encoding="utf-8")
    with pytest.raises(ValueError, match="Unequal debate turn counts: bull=2, bear=1"):
        replay.load_state(run_dir)


class DecisionModel(BaseChatModel):
    structured: bool = False
    visits: list = Field(default_factory=list)
    languages: list = Field(default_factory=list)

    @property
    def _llm_type(self):
        return "replay-test"

    def bind_tools(self, tools, **kwargs):
        return self

    def with_structured_output(self, schema, **kwargs):
        if not self.structured:
            raise NotImplementedError
        responses = {
            schemas.ResearchPlan: {"recommendation": "Overweight", "rationale": "Evidence",
                                   "strategic_actions": "Gradually add"},
            schemas.TraderProposal: {"action": "Buy", "reasoning": "Evidence"},
            schemas.PortfolioDecision: {"rating": "Overweight", "executive_summary": "Gradually add",
                                        "investment_thesis": "Evidence", "current_price": 999,
                                        "price_target": 280, "confidence": "high", "time_horizon": "6-12 months"},
        }
        return self | RunnableLambda(lambda _: schema(**responses[schema]))

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        prompt = messages[0].content
        names = ("Research Manager", "Aggressive Risk Analyst", "Conservative Risk Analyst",
                 "Neutral Risk Analyst", "Portfolio Manager")
        name = next((n for n in names if prompt.startswith(f"As the {n}")), None)
        if name is None:
            assert prompt.startswith("You are a trading agent")
            name = "Trader"
        self.visits.append(name)
        self.languages.append(get_config()["output_language"])
        return ChatResult(generations=[ChatGeneration(message=AIMessage(
            content=REPLAYED, usage_metadata={"input_tokens": 7, "output_tokens": 3, "total_tokens": 10},
        ))])


def _fake_clients(monkeypatch, model):
    configs = []

    def client(config, tier, **kwargs):
        configs.append((copy.deepcopy(config), tier))
        llm = model.model_copy(update={"callbacks": kwargs.get("callbacks")})
        return SimpleNamespace(get_llm=lambda: llm)

    monkeypatch.setattr(trading_graph, "create_tier_client", client)
    return configs


def _snapshot(path):
    return {str(p.relative_to(path)): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in path.rglob("*") if p.is_file()}


@pytest.mark.parametrize("structured", [False, True])
def test_replay_is_only_decisions_and_cannot_leak_or_write_live_logs(tmp_path, monkeypatch, structured):
    run_dir, _ = _saved_run(tmp_path, mixed=True)
    source_before = _snapshot(run_dir)
    memory = tmp_path / "live" / "memory.md"
    memory.parent.mkdir()
    memory.write_text("existing memory", encoding="utf-8")
    state_log = memory.parent / "logs" / "NVDA" / "TradingAgentsStrategy_logs" / f"full_states_log_{DATE}.json"
    state_log.parent.mkdir(parents=True)
    state_log.write_text("existing state", encoding="utf-8")
    live_before = _snapshot(memory.parent)
    monkeypatch.setenv("TRADINGAGENTS_MEMORY_LOG_PATH", str(memory))
    monkeypatch.setenv("TRADINGAGENTS_RESULTS_DIR", str(memory.parent / "logs"))
    monkeypatch.setenv("TRADINGAGENTS_LLM_BACKEND_URL", "https://llm.example/v1")
    monkeypatch.setenv("TRADINGAGENTS_OUTPUT_LANGUAGE", "French")
    monkeypatch.setenv("TRADINGAGENTS_DEEP_THINK_LLM", "today-deep")
    monkeypatch.setenv("TRADINGAGENTS_QUICK_THINK_PROVIDER", "today-provider")
    blocked = []

    def forbidden(*args, **kwargs):
        blocked.append((args, kwargs))
        raise AssertionError("Replay tried to fetch data or update a live log")

    # Patch imported router aliases too, so a future tool call cannot evade the guard.
    route = router.route_to_vendor
    for module_name, module in list(sys.modules.items()):
        if module_name.startswith("tradingagents."):
            for attr, value in list(vars(module).items()):
                if value is route:
                    monkeypatch.setattr(module, attr, forbidden)
    monkeypatch.setattr(agent_context, "resolve_instrument_identity", forbidden)
    monkeypatch.setattr(trading_graph, "resolve_instrument_identity", forbidden)
    for method in ("_memory_step", "_log_state", "record_decision", "begin_checkpoint"):
        monkeypatch.setattr(trading_graph.TradingAgentsGraph, method, forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    model = DecisionModel(structured=structured)
    configs = _fake_clients(monkeypatch, model)
    with run_config({"output_language": "English"}):
        row = replay.replay_run(run_dir, "K1", tmp_path / "replays")
        assert get_config()["output_language"] == "English"
    assert row["error"] is None, row
    assert not blocked
    assert model.visits == ["Research Manager", "Trader", *[
        "Aggressive Risk Analyst", "Conservative Risk Analyst", "Neutral Risk Analyst",
    ] * 2, "Portfolio Manager"]
    assert model.languages == ["French"] * 9
    assert row == {
        "cell": CELL, "version": "K1", "ticker": "NVDA", "date": DATE,
        "made": "2026-10-14T15:11:38", "model": "claude-opus-5-5",
        "rating": "Overweight", "price": 221.3, "target": 280.0,
        "confidence": "High", "horizon_text": "6-12 months", "llm_calls": 9,
        "tokens_in": 63, "tokens_out": 27, "seconds": row["seconds"], "error": None,
    }
    assert row["seconds"] > 0
    config, _ = configs[0]
    assert config["deep_think_llm"] == "claude-opus-5-5"
    assert config["quick_think_provider"] == "openai"
    assert config["backend_url"] == "https://llm.example/v1"
    assert _snapshot(run_dir) == source_before
    assert _snapshot(memory.parent) == live_before
    saved = tmp_path / "replays" / CELL
    assert (saved / "2_research" / "manager.md").is_file()
    assert (saved / "4_risk" / "neutral.md").is_file()
    assert (saved / "5_portfolio" / "decision.md").is_file()
    assert not (saved / "complete_report.html").exists()


def test_replay_uses_typed_rating(tmp_path, monkeypatch):
    import tradingagents.agents.managers.portfolio_manager as pm

    run_dir, _ = _saved_run(tmp_path)
    _fake_clients(monkeypatch, DecisionModel(structured=True))
    monkeypatch.setattr(pm, "render_pm_decision", lambda _: REPLAYED.replace("Overweight", "Sell"))
    row = replay.replay_run(run_dir, "K1", tmp_path / "replays")
    assert row["error"] is None
    assert row["rating"] == "Overweight"


def test_a_vendor_call_added_to_decision_stages_is_caught(tmp_path, monkeypatch):
    run_dir, _ = _saved_run(tmp_path)
    _fake_clients(monkeypatch, DecisionModel())

    def vendor(*args, **kwargs):
        raise RuntimeError("vendor call in decision stage")

    monkeypatch.setattr(router, "route_to_vendor", vendor)
    monkeypatch.setattr(setup, "create_research_manager", lambda _: lambda state: router.route_to_vendor("get_news"))
    row = replay.replay_run(run_dir, "K1", tmp_path / "replays")
    assert row["error"] == "RuntimeError: vendor call in decision stage"


def test_recursion_limit_applies_to_replay(tmp_path, monkeypatch):
    run_dir, _ = _saved_run(tmp_path)
    _fake_clients(monkeypatch, DecisionModel())
    config = build_default_config()
    config.update(results_dir=str(tmp_path), data_cache_dir=str(tmp_path), memory_log_path="")
    graph = trading_graph.TradingAgentsGraph(config=config)
    graph.propagator.max_recur_limit = 2
    with pytest.raises(GraphRecursionError):
        graph.replay_decision(replay.load_state(run_dir))


def test_output_cannot_replace_the_original(tmp_path, monkeypatch):
    run_dir, _ = _saved_run(tmp_path)
    before = _snapshot(run_dir)
    _fake_clients(monkeypatch, DecisionModel())
    row = replay.replay_run(run_dir, "K1", tmp_path / "docs")
    assert row["error"] == "ValueError: Replay output must not overlap the saved run"
    assert _snapshot(run_dir) == before


def test_collect_and_missing_values(tmp_path):
    run_dir, _ = _saved_run(tmp_path)
    row = replay.collect_run(run_dir, "K0")
    assert row["error"] is None
    assert (row["rating"], row["price"], row["target"], row["confidence"], row["horizon_text"]) == (
        "Hold", 221.3, 245.0, "Medium", "3-6 months")
    assert all(row[key] is None for key in ("llm_calls", "tokens_in", "tokens_out", "seconds"))
    (run_dir / "5_portfolio" / "decision.md").write_text(
        "Rating: not provided\nCurrent Price: not provided\nPrice Target: not provided\nConfidence: not provided\nTime Horizon: not provided",
        encoding="utf-8",
    )
    row = replay.collect_run(run_dir, "K0")
    assert row["error"] is None
    assert all(row[key] is None for key in ("rating", "price", "target", "confidence"))
    assert row["horizon_text"] == ""


def test_replay_errors_are_rows(tmp_path):
    run_dir, _ = _saved_run(tmp_path)
    (run_dir / "complete_report.md").write_text("broken", encoding="utf-8")
    for row in (replay.replay_run(run_dir, "K1", tmp_path / "out"), replay.collect_run(run_dir, "K0")):
        assert row["error"] == "ValueError: Missing or invalid ticker in run header"
        assert row["cell"] == CELL
        assert row["made"] == "2026-10-14T15:11:38"


def test_cli_run_skips_success_and_retries_failure(tmp_path, monkeypatch):
    docs, out = tmp_path / "docs", tmp_path / "out"
    docs.mkdir()
    path = out / "decisions.jsonl"
    failed = CELL.replace("151138", "151139")
    cli._append_decision(path, {"cell": CELL, "error": None})
    cli._append_decision(path, {"cell": failed, "error": "RuntimeError: try again"})
    calls = []

    def replay_cell(run_dir, version, out_dir):
        calls.append((run_dir, version, out_dir))
        return {"cell": failed, "rating": "Hold", "error": None}

    monkeypatch.setattr(cli, "replay_run", replay_cell)
    args = ["replay", "run", CELL, failed, failed, "--docs", str(docs), "--version", "K1", "--out", str(out)]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert calls == [(docs / failed, "K1", out)]
    assert len(path.read_text().splitlines()) == 3
    assert CliRunner().invoke(cli.app, args).exit_code == 0
    assert len(calls) == 1


def test_cli_collect_selects_date_model_and_finished_runs(tmp_path):
    run_dir, _ = _saved_run(tmp_path)
    for folder in (run_dir.name.replace("151138", "151139"), run_dir.name.replace("20261014_", "20261013_", 1),
                   run_dir.name.replace("claude-opus-5-5", "other-model")):
        (run_dir.parent / folder).mkdir()
    out = tmp_path / "out"
    args = ["replay", "collect", "--docs", str(tmp_path / "docs"), "--date", DATE,
            "--model", "claude-opus-5-5", "--version", "K0", "--out", str(out)]
    for _ in range(2):
        result = CliRunner().invoke(cli.app, args)
        assert result.exit_code == 0, result.output
    rows = [json.loads(line) for line in (out / "decisions.jsonl").read_text().splitlines()]
    assert len(rows) == 1
    assert rows[0]["cell"] == CELL


@pytest.mark.parametrize("command", ["run", "collect"])
def test_cli_cannot_append_decisions_inside_a_source_run(tmp_path, command):
    run_dir, _ = _saved_run(tmp_path)
    before = _snapshot(run_dir)
    args = ["replay", command, "--docs", str(tmp_path / "docs"), "--version", "K0", "--out", str(run_dir)]
    args += [CELL] if command == "run" else ["--date", DATE, "--model", "claude-opus-5-5"]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code != 0
    assert "outside every saved run" in result.output
    assert _snapshot(run_dir) == before


def test_two_processes_append_whole_json_lines(tmp_path):
    path = tmp_path / "decisions.jsonl"
    script = """
import sys
from pathlib import Path
from cli.main import _append_decision
print('ready', flush=True)
input()
for i in range(30):
    _append_decision(Path(sys.argv[1]), {'cell': f'{sys.argv[2]}/{i}', 'text': '字' * 20000})
"""
    processes = [subprocess.Popen([sys.executable, "-c", script, str(path), str(i)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, encoding="utf-8") for i in range(2)]
    try:
        for process in processes:
            assert process.stdout.readline().strip() == "ready"
        for process in processes:
            process.stdin.write("\n")
            process.stdin.flush()
        for process in processes:
            _, stderr = process.communicate(timeout=60)
            assert process.returncode == 0, stderr
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait()
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert {row["cell"] for row in rows} == {f"{i}/{j}" for i in range(2) for j in range(30)}
    assert all(row["text"] == "字" * 20000 for row in rows)

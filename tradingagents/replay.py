"""Replay decisions against the evidence saved by a past run."""

import re
from datetime import datetime
from pathlib import Path
from time import perf_counter

from cli.report_fields import extract_price_target, field, parse_money
from cli.stats_handler import StatsCallbackHandler
from tradingagents.agents.context import build_instrument_context
from tradingagents.agents.schemas import PortfolioRating
from tradingagents.default_config import build_default_config
from tradingagents.graph.propagation import Propagator
from tradingagents.graph.trading_graph import TradingAgentsGraph
from tradingagents.reporting import _SECTIONS, write_report_tree


def parse_header(text: str) -> dict:
    """Require recorded settings rather than silently replaying with today's models."""
    text = text.split("\n## ", 1)[0]

    def required(pattern, name):
        match = re.search(pattern, text, re.M)
        if not match or match[1].strip().lower() in {"", "?", "none", "null"}:
            raise ValueError(f"Missing or invalid {name} in run header")
        return match[1].strip()

    ticker = required(r"^# Trading Analysis Report: (.+)$", "ticker")
    date = required(r"^- Analysis date: (.+)$", "analysis date")
    if datetime.strptime(date, "%Y-%m-%d").strftime("%Y-%m-%d") != date:
        raise ValueError("Invalid analysis date in run header")
    models = required(r"^- TradingAgents [^:]+: (.+)$", "provider/model tiers")
    single = re.fullmatch(r"(\S+), deep (\S+), quick (\S+)", models)
    mixed = re.fullmatch(r"deep (\S+) (\S+), quick (\S+) (\S+)", models)
    if single:
        deep_provider, deep_model, quick_model = single.groups()
        quick_provider = deep_provider
    elif mixed:
        deep_provider, deep_model, quick_provider, quick_model = mixed.groups()
    else:
        raise ValueError("Missing or invalid provider/model tiers in run header")
    if any(v.lower() in {"?", "none", "null"}
           for v in (deep_provider, deep_model, quick_provider, quick_model)):
        raise ValueError("Missing or invalid provider/model tiers in run header")
    debate = required(r"^- Analysts: .*; research debate rounds (\d+),", "research debate rounds")
    risk = required(r"^- Analysts: .*; research debate rounds \d+, risk debate rounds (\d+)$",
                    "risk debate rounds")
    analysts = required(r"^- Analysts: (.*); research debate rounds", "analysts")
    return {
        "ticker": ticker, "date": date,
        "llm_provider": deep_provider,
        "deep_think_provider": deep_provider, "deep_think_llm": deep_model,
        "quick_think_provider": quick_provider, "quick_think_llm": quick_model,
        "max_debate_rounds": int(debate), "max_risk_discuss_rounds": int(risk),
        "analysts": ["social" if a.strip() == "sentiment" else a.strip()
                     for a in analysts.split(",")],
    }


def read_header(run_dir) -> dict:
    with (Path(run_dir) / "complete_report.md").open(encoding="utf-8") as report:
        lines = []
        for line in report:
            if line.startswith("## "):
                break
            lines.append(line)
    return parse_header("".join(lines))


def _stage_text(run_dir: Path, state_path: tuple) -> str:
    for _heading, folder, agents in _SECTIONS:
        for _agent, filename, path in agents:
            if path == state_path:
                file = run_dir / folder / filename
                return file.read_text(encoding="utf-8") if file.is_file() else ""
    raise ValueError(f"Unknown report state path: {state_path}")


def _turns(text: str, side: str) -> list[str]:
    starts = [m.start() for m in re.finditer(rf"^{side} Analyst: ", text, re.M)]
    if not starts or text[:starts[0]] not in {"", "\n"}:
        raise ValueError(f"Missing or invalid {side} debate turns")
    # Each node appends one separator newline; all other whitespace is model output.
    return [text[start:starts[i + 1] - 1] if i + 1 < len(starts) else text[start:]
            for i, start in enumerate(starts)]


def load_state(run_dir, header: dict | None = None) -> dict:
    """Rebuild only saved inputs; fresh defaults exclude memory and portfolio."""
    run_dir = Path(run_dir)
    header = header if header is not None else read_header(run_dir)
    ticker, date = header["ticker"], header["date"]
    state = Propagator().create_initial_state(
        ticker, date, instrument_context=build_instrument_context(ticker, trade_date=date),
    )
    for _heading, _folder, agents in _SECTIONS:
        for _agent, _filename, path in agents:
            if path[0] not in state or path[0] == "risk_debate_state":
                continue
            value = _stage_text(run_dir, path)
            if len(path) == 1:
                state[path[0]] = value
            else:
                state[path[0]][path[1]] = value
    debate = state["investment_debate_state"]
    bull = _turns(debate["bull_history"], "Bull")
    bear = _turns(debate["bear_history"], "Bear")
    if len(bull) != len(bear):
        raise ValueError(f"Unequal debate turn counts: bull={len(bull)}, bear={len(bear)}")
    debate.update(
        history="".join("\n" + turn for pair in zip(bull, bear, strict=True) for turn in pair),
        current_response=bear[-1], count=len(bull) + len(bear),
    )
    return state


def _empty_row(run_dir: Path, version: str) -> dict:
    return {
        "cell": f"{run_dir.parent.name}/{run_dir.name}", "version": version,
        "ticker": None, "date": None, "made": None, "model": None,
        "rating": None, "price": None, "target": None, "confidence": None,
        "horizon_text": "", "llm_calls": None, "tokens_in": None, "tokens_out": None,
        "seconds": None, "error": None,
    }


def _source_fields(row: dict, run_dir: Path) -> dict:
    match = re.fullmatch(r"\d{8}_(.+)_(\d{8}_\d{6})", run_dir.name)
    if not match:
        raise ValueError(f"Invalid run folder name: {run_dir.name}")
    row.update(model=match[1], made=datetime.strptime(match[2], "%Y%m%d_%H%M%S").isoformat())
    header = read_header(run_dir)
    row.update(ticker=header["ticker"], date=header["date"])
    original = _stage_text(run_dir, ("final_trade_decision",))
    if not original.strip():
        raise ValueError("Missing final decision in saved run")
    row["price"] = parse_money(field(original, "Current Price"))
    return header


def _decision_fields(row: dict, decision: str, rating: str | None):
    row["rating"] = rating if rating in tuple(PortfolioRating) else None
    row["target"] = extract_price_target(decision)
    confidence = field(decision, "Confidence")
    horizon = field(decision, "Time Horizon")
    row["confidence"] = None if confidence.lower() in {"", "not provided", "n/a"} else confidence
    row["horizon_text"] = "" if horizon.lower() in {"not provided", "n/a"} else horizon


def replay_run(run_dir, version, out_dir) -> dict:
    run_dir = Path(run_dir)
    row = _empty_row(run_dir, version)
    stats = StatsCallbackHandler()
    start = perf_counter()
    try:
        header = _source_fields(row, run_dir)
        destination = (Path(out_dir) / row["cell"]).resolve()
        source = run_dir.resolve()
        if destination.is_relative_to(source) or source.is_relative_to(destination):
            raise ValueError("Replay output must not overlap the saved run")
        state = load_state(run_dir, header)
        config = build_default_config()
        config.update({key: value for key, value in header.items()
                       if key not in {"ticker", "date", "analysts"}})
        # The constructor creates these directories; keep every replay write in its output.
        config.update(results_dir=str(destination), data_cache_dir=str(destination),
                      memory_log_path="", checkpoint_enabled=False)
        graph = TradingAgentsGraph(config=config, callbacks=[stats],
                                   selected_analysts=header["analysts"])
        final = graph.replay_decision(state)
        _decision_fields(row, final["final_trade_decision"], final.get("final_rating"))
        write_report_tree(final, row["ticker"], destination, graph.run_settings(), html=False)
    except Exception as exc:
        row["error"] = f"{type(exc).__name__}: {exc}"
    row.update({key: value for key, value in stats.get_stats().items() if key != "tool_calls"})
    row["seconds"] = perf_counter() - start
    return row


def collect_run(run_dir, version) -> dict:
    run_dir = Path(run_dir)
    row = _empty_row(run_dir, version)
    try:
        _source_fields(row, run_dir)
        decision = _stage_text(run_dir, ("final_trade_decision",))
        _decision_fields(row, decision, field(decision, "Rating"))
    except Exception as exc:
        row["error"] = f"{type(exc).__name__}: {exc}"
    return row

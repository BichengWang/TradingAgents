"""Dependency-free decision fields shared by generation, reports and launchers."""

from __future__ import annotations

import math
import re

# The scoring repo's rule (BichengWang/quant-research, forecast_evaluation.forecasts.parse_horizon),
# so a run and its score agree on when a forecast ends.
DURATION = re.compile(r"(\d+)(?:\s*[-–—]\s*(\d+))?\+?[\s-]*(?:full\s+)?(trading|calendar)?\s*"
                      r"(sessions?|days?|d|weeks?|w|months?|m|quarters?|years?)\b", re.IGNORECASE)


def parse_horizon(text: str) -> tuple[str, int] | None:
    """The longest duration stated, as ("sessions" | "days" | "months", count); None without one."""
    durations = []
    for match in DURATION.finditer(text):
        count = int(match[2] or match[1])
        qualifier, unit = (match[3] or "").lower(), match[4].lower()
        if unit.startswith("s") or (qualifier == "trading" and unit.startswith("d")):
            kind = "sessions"
        elif unit.startswith("d"):
            kind = "days"
        elif unit.startswith("w"):
            kind, count = "days", count * 7
        else:
            kind = "months"
            if unit.startswith("q"):
                count *= 3
            elif unit.startswith("y"):
                count *= 12
        durations.append((kind, count))
    return max(durations, key=lambda duration: duration[1] * {
        "sessions": 1.4, "days": 1, "months": 30.4,
    }[duration[0]], default=None)


def field(text: str, name: str) -> str:
    m = re.search(
        rf"^[ \t]*(?:[-*][ \t]+|\d+[.)][ \t]+)?(?:\*\*)?{re.escape(name)}"
        rf"(?:\*\*)?[ \t]*:[ \t]*(?:\*\*)?(?:\n[ \t]*)?([^\n]+)$",
        text, flags=re.I | re.M,
    )
    if m:
        value = clean_field_value(m.group(1))
        if not re.match(r"(?:\*\*)?[A-Za-z][^\n:]*?(?:\*\*)?\s*:", value):
            return value
    m = re.search(
        rf"^\|\s*\*{{0,2}}{re.escape(name)}\*{{0,2}}\s*\|\s*(.+?)\s*\|",
        text,
        flags=re.I | re.M,
    )
    return clean_field_value(m.group(1)) if m else ""


def clean_field_value(value: str) -> str:
    return value.strip().strip("*").strip()


def parse_money(value: str) -> float | None:
    value = value.strip().replace("**", "").replace(",", "")
    m = re.match(r"^(?:[$€£¥]\s*)?([0-9]+(?:\.\d+)?(?:[eE][+-]?\d+)?)(?=$|\s|[();!?]|\.(?!\d))", value)
    if not m or re.match(
        r"\s*(?:%|(?:[-–—/]|to\b)\s*(?:[$€£¥]\s*)?\d|"
        r"(?:[-–—]\s*)?(?:(?:business|trading)\s+)?"
        r"(?:days?|weeks?|months?|quarters?|years?|hours?|minutes?|seconds?|[dwmqy]|"
        r"percent(?:age)?|basis\s+points?|bps?|times|multiple)\b)",
        value[m.end():], flags=re.I,
    ):
        return None
    number = float(m.group(1))
    return number if math.isfinite(number) and number > 0 else None


def extract_price_target(decision_text: str) -> float | None:
    for name in (
        "Price Target",
        "Target Price",
        "Near-term target",
        "Medium-term target",
        "Base-case target",
        "Fair Value",
        "Valuation Target",
    ):
        value = field(decision_text, name)
        if value:
            target = parse_money(value)
            if target is not None:
                return target
    return None


class MissingPriceTargetError(ValueError):
    """A decision cannot be completed without an absolute numeric target."""


def require_price_target(decision_text: str) -> None:
    if extract_price_target(decision_text) is None:
        raise MissingPriceTargetError(
            "Portfolio decision requires a positive numeric Price Target supported by "
            "the supplied evidence; report remains incomplete."
        )


class ForecastContractError(ValueError):
    """A decision states no horizon between 1 and 3 months, so it could not be scored in time."""


def require_forecast_contract(decision_text: str) -> None:
    """Require a target and a bounded horizon before completing a new decision."""
    require_price_target(decision_text)
    horizon = parse_horizon(field(decision_text, "Time Horizon"))
    if horizon is not None:
        unit, count = horizon
        days = count * {"sessions": 1.4, "days": 1, "months": 30.4}[unit]
        if 28 <= days <= 93:
            return
    raise ForecastContractError(
        "Portfolio decision requires a Time Horizon between 1 and 3 months "
        "with a number and a unit; report remains incomplete."
    )

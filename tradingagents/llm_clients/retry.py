"""Long-horizon retry for provider rate limits and explicit overloads.

The provider SDKs already retry rate-limited requests in-process
(``llm_max_retries``, opt-in via TRADINGAGENTS_LLM_MAX_RETRIES) — but with a seconds-scale exponential
backoff that gives up after roughly a minute. That is enough for a burst
limit, yet useless against a drained per-minute token bucket or a busy
subscription window: every quick retry fails, the SDK raises, and a deep
multi-agent run dies half-way, losing every report produced so far.

``call_with_rate_limit_retry`` adds a second, minutes-scale layer on top of
the SDK retries. Each wait honors the server's ``retry-after`` header when
present, otherwise an exponential schedule (20s, 40s, ... capped at 5 min by
default), so a long run rides out the limit instead of crashing.

Two error families are deliberately *not* retried:

* OpenAI's ``insufficient_quota`` 429 — the account is out of credits.
  That is a billing problem; no amount of waiting fixes it.
* Other failures, including generic 5xx and authentication errors. A gateway
  can also forward an explicit upstream overload as a 502 or 503.

A 429 whose ``retry-after`` exceeds the whole remaining wait budget
(``max_wait`` x retries left) also raises at once: a subscription usage
limit that resets in hours cannot be ridden out by capped waits.

Env overrides (read at call time so batch scripts can export them without
code changes; set retries to 0 to disable the layer entirely):

* ``TRADINGAGENTS_RATE_LIMIT_RETRIES``   — extra attempts (default 5)
* ``TRADINGAGENTS_RATE_LIMIT_BASE_WAIT`` — first wait, seconds (default 20)
* ``TRADINGAGENTS_RATE_LIMIT_MAX_WAIT``  — cap per wait, seconds (default 300)
"""

from __future__ import annotations

import logging
import os
import random
import time
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import TypeVar

from google.genai.errors import ClientError as GoogleClientError

logger = logging.getLogger(__name__)

T = TypeVar("T")

# 429 = rate limited (every provider); 529 = Anthropic "overloaded_error",
# which Anthropic documents as retry-with-backoff just like a 429.
_RATE_LIMIT_STATUS_CODES = frozenset({429, 529})

_QUOTA_MARKER = "insufficient_quota"

_DEFAULT_RETRIES = 5
_DEFAULT_BASE_WAIT = 20.0
_DEFAULT_MAX_WAIT = 300.0


def _env_number(name: str, default: float, cast) -> float:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return cast(raw)
    except ValueError:
        logger.warning("%s=%r is not a number; using default %s", name, raw, default)
        return default


def _sdk_error(exc: BaseException) -> BaseException:
    # LangChain's Gemini wrapper keeps the HTTP response on the original error.
    if isinstance(exc.__cause__, GoogleClientError):
        return exc.__cause__
    return exc


def _status_code(exc: BaseException) -> int | None:
    """HTTP status of an SDK error, from the exception or its response."""
    exc = _sdk_error(exc)
    if isinstance(exc, GoogleClientError):
        return exc.code
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


def _error_detail(exc: BaseException) -> dict:
    body = getattr(_sdk_error(exc), "body", None)
    detail = body.get("error", body) if isinstance(body, dict) else None
    return detail if isinstance(detail, dict) else {}


def is_rate_limit_error(exc: BaseException) -> bool:
    """Recognize rate limits and overloads forwarded through CLIProxyAPI."""
    status = _status_code(exc)
    if status in (502, 503):
        detail = _error_detail(exc)
        return (detail.get("code") == "server_is_overloaded"
                or "last upstream error: server_is_overloaded" in str(detail.get("message", "")))
    return status in _RATE_LIMIT_STATUS_CODES


def is_quota_exhausted(exc: BaseException) -> bool:
    """True for OpenAI's permanent out-of-credits 429 (``insufficient_quota``).

    The openai SDK exposes the error code as ``exc.code``; older versions and
    proxies only carry it in the JSON body or message, so all three are
    checked.
    """
    if getattr(exc, "code", None) == _QUOTA_MARKER:
        return True
    detail = _error_detail(exc)
    if _QUOTA_MARKER in (detail.get("code"), detail.get("type")):
        return True
    return _QUOTA_MARKER in str(exc)


def is_retryable_rate_limit(exc: BaseException) -> bool:
    """True when waiting and retrying has a chance of succeeding."""
    return is_rate_limit_error(exc) and not is_quota_exhausted(exc)


def _retry_after_seconds(exc: BaseException) -> float | None:
    """Server-suggested wait from the ``retry-after`` header, if any.

    Both the delta-seconds and the HTTP-date form are accepted. httpx
    headers are case-insensitive, so the lowercase lookup matches however
    the server spelled it.
    """
    headers = getattr(getattr(_sdk_error(exc), "response", None), "headers", None)
    value = headers.get("retry-after") if headers else None
    if not value:
        upstream = _error_detail(exc).get("headers")
        if isinstance(upstream, dict):
            value = next((v for k, v in upstream.items() if k.lower() == "retry-after"), None)
    if not value:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    try:
        when = parsedate_to_datetime(str(value))
    except (TypeError, ValueError):
        return None
    return (when - datetime.now(UTC)).total_seconds()


def call_with_rate_limit_retry(fn: Callable[[], T], *, description: str = "LLM call") -> T:
    """Call ``fn``, sleeping through retryable rate limits before retrying.

    ``description`` names the caller (e.g. the model) in the wait warnings so
    a stalled run is distinguishable from a hung one in the logs.
    """
    max_retries = int(_env_number("TRADINGAGENTS_RATE_LIMIT_RETRIES", _DEFAULT_RETRIES, int))
    base_wait = _env_number("TRADINGAGENTS_RATE_LIMIT_BASE_WAIT", _DEFAULT_BASE_WAIT, float)
    max_wait = _env_number("TRADINGAGENTS_RATE_LIMIT_MAX_WAIT", _DEFAULT_MAX_WAIT, float)

    attempt = 0
    while True:
        try:
            return fn()
        except Exception as exc:
            if attempt >= max_retries or not is_retryable_rate_limit(exc):
                raise
            wait = _retry_after_seconds(exc)
            # A subscription cooldown (e.g. CLIProxyAPI's usage_limit_reached,
            # Retry-After of hours) outlasts every remaining capped wait; fail
            # now instead of sleeping through retries that cannot succeed.
            budget = max_wait * (max_retries - attempt)
            if wait is not None and wait > budget:
                logger.error(
                    "%s: provider rate limit resets in %.0fs, beyond the %.0fs retry budget; giving up",
                    description, wait, budget,
                )
                raise
            if wait is None:
                wait = base_wait * (2 ** attempt)
            wait = min(max(wait, 1.0), max_wait)
            # Up-only jitter: parallel runs (run_missing_today.sh fans out
            # 20-wide) all hit the limit together and must not all come
            # back in the same second.
            wait *= 1.0 + random.uniform(0.0, 0.1)
            attempt += 1
            logger.warning(
                "%s: provider rate limited (%s); waiting %.0fs before retry %d/%d",
                description, exc, wait, attempt, max_retries,
            )
            time.sleep(wait)

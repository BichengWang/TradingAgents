"""Tests for the long-horizon rate-limit retry layer (llm_clients.retry).

Covers the three pieces added after a deep run died on back-to-back 429s:

* error classification (retryable rate limit vs. permanent quota exhaustion),
* the wait/retry loop itself (schedule, retry-after, env knobs),
* the wiring: ``Normalized*`` chat clients retry through ``invoke``, and
  ``invoke_structured_or_freetext`` re-raises rate limits instead of
  burning its free-text fallback on a saturated provider.
"""

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tradingagents.llm_clients import retry
from tradingagents.llm_clients.retry import (
    call_with_rate_limit_retry,
    is_quota_exhausted,
    is_rate_limit_error,
    is_retryable_rate_limit,
)

_ENV_KNOBS = (
    "TRADINGAGENTS_RATE_LIMIT_RETRIES",
    "TRADINGAGENTS_RATE_LIMIT_BASE_WAIT",
    "TRADINGAGENTS_RATE_LIMIT_MAX_WAIT",
)


class _FakeResponse:
    def __init__(self, status_code=429, headers=None):
        self.status_code = status_code
        self.headers = headers or {}


class _FakeStatusError(Exception):
    """Duck-typed stand-in for openai/anthropic APIStatusError."""

    def __init__(self, message="Error code: 429 - rate limited",
                 status_code=429, headers=None, code=None, body=None):
        super().__init__(message)
        self.status_code = status_code
        self.response = _FakeResponse(status_code, headers)
        if code is not None:
            self.code = code
        if body is not None:
            self.body = body


@pytest.fixture()
def sleeps(monkeypatch):
    """Neutralise time.sleep/jitter and record requested waits."""
    recorded = []
    monkeypatch.setattr(retry, "time", SimpleNamespace(sleep=recorded.append))
    monkeypatch.setattr(retry, "random", SimpleNamespace(uniform=lambda a, b: 0.0))
    for knob in _ENV_KNOBS:
        monkeypatch.delenv(knob, raising=False)
    return recorded


# ---------------------------------------------------------------------------
# Error classification
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestClassification:
    def test_429_is_rate_limit(self):
        assert is_rate_limit_error(_FakeStatusError(status_code=429))

    def test_529_overloaded_is_rate_limit(self):
        assert is_rate_limit_error(_FakeStatusError(status_code=529))

    def test_other_status_is_not(self):
        assert not is_rate_limit_error(_FakeStatusError(status_code=500))

    def test_plain_exception_is_not(self):
        assert not is_rate_limit_error(ValueError("boom"))

    def test_status_read_from_response_when_missing_on_exc(self):
        exc = Exception("indirect")
        exc.response = _FakeResponse(status_code=429)
        assert is_rate_limit_error(exc)

    def test_quota_via_code_attribute(self):
        exc = _FakeStatusError(message="429", code="insufficient_quota")
        assert is_quota_exhausted(exc)
        assert not is_retryable_rate_limit(exc)

    def test_quota_via_flattened_body(self):
        # openai SDK sets exc.body to the inner error dict
        exc = _FakeStatusError(message="429", body={"code": "insufficient_quota"})
        assert is_quota_exhausted(exc)

    def test_quota_via_nested_body(self):
        exc = _FakeStatusError(
            message="429", body={"error": {"type": "insufficient_quota"}}
        )
        assert is_quota_exhausted(exc)

    def test_quota_via_message_only(self):
        exc = _FakeStatusError(message="429 insufficient_quota: check billing")
        assert is_quota_exhausted(exc)

    def test_ordinary_429_is_retryable(self):
        assert is_retryable_rate_limit(_FakeStatusError())


# ---------------------------------------------------------------------------
# Retry loop
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestCallWithRateLimitRetry:
    def test_passthrough_on_success(self, sleeps):
        assert call_with_rate_limit_retry(lambda: "ok") == "ok"
        assert sleeps == []

    def test_retries_with_exponential_schedule(self, sleeps):
        calls = []

        def fn():
            calls.append(1)
            if len(calls) < 3:
                raise _FakeStatusError()
            return "ok"

        assert call_with_rate_limit_retry(fn) == "ok"
        assert sleeps == [20.0, 40.0]

    def test_honors_retry_after_header(self, sleeps):
        calls = []

        def fn():
            calls.append(1)
            if len(calls) == 1:
                raise _FakeStatusError(headers={"retry-after": "7"})
            return "ok"

        assert call_with_rate_limit_retry(fn) == "ok"
        assert sleeps == [7.0]

    def test_retry_after_http_date(self, sleeps):
        when = datetime.now(UTC) + timedelta(seconds=60)
        calls = []

        def fn():
            calls.append(1)
            if len(calls) == 1:
                raise _FakeStatusError(
                    headers={"retry-after": format_datetime(when, usegmt=True)}
                )
            return "ok"

        assert call_with_rate_limit_retry(fn) == "ok"
        assert len(sleeps) == 1 and 50.0 <= sleeps[0] <= 70.0

    @pytest.mark.parametrize("status,body,headers,seconds", [
        (502, {"error": {"code": "server_is_overloaded", "headers": {"retry-after": "356"}}}, {}, 356),
        (502, {"code": "server_is_overloaded", "headers": {"Retry-After": "84"}}, {}, 84),
        (503, {"message": "auth_unavailable; last upstream error: server_is_overloaded"},
         {"retry-after": "83"}, 83),
    ])
    def test_proxy_overload_retries(self, sleeps, monkeypatch, status, body, headers, seconds):
        monkeypatch.setenv("TRADINGAGENTS_RATE_LIMIT_MAX_WAIT", "600")
        error = _FakeStatusError(status_code=status, body=body, headers=headers)
        fn = MagicMock(side_effect=[error, "ok"])
        assert call_with_rate_limit_retry(fn) == "ok"
        assert sleeps == [seconds]

    @pytest.mark.parametrize("status,message", [(502, "bad gateway"), (503, "auth_unavailable: no auth")])
    def test_other_gateway_failures_propagate(self, sleeps, status, message):
        error = _FakeStatusError(status_code=status, body={"message": message})
        with pytest.raises(_FakeStatusError):
            call_with_rate_limit_retry(MagicMock(side_effect=error))
        assert sleeps == []

    def test_retry_after_capped_at_max_wait(self, sleeps, monkeypatch):
        monkeypatch.setenv("TRADINGAGENTS_RATE_LIMIT_MAX_WAIT", "30")
        calls = []

        def fn():
            calls.append(1)
            if len(calls) == 1:
                raise _FakeStatusError(headers={"retry-after": "120"})
            return "ok"

        assert call_with_rate_limit_retry(fn) == "ok"
        assert sleeps == [30.0]

    def test_retry_after_beyond_budget_fails_fast(self, sleeps):
        # CLIProxyAPI usage_limit_reached cooldown: Retry-After of hours.
        fn = MagicMock(side_effect=_FakeStatusError(headers={"retry-after": "13528"}))
        with pytest.raises(_FakeStatusError):
            call_with_rate_limit_retry(fn)
        assert fn.call_count == 1
        assert sleeps == []

    def test_retry_after_beyond_remaining_budget_stops_retrying(self, sleeps, monkeypatch):
        monkeypatch.setenv("TRADINGAGENTS_RATE_LIMIT_MAX_WAIT", "30")
        fn = MagicMock(side_effect=[
            _FakeStatusError(headers={"retry-after": "130"}),
            _FakeStatusError(headers={"retry-after": "130"}),
        ])
        with pytest.raises(_FakeStatusError):
            call_with_rate_limit_retry(fn)
        # 130s fits 5x30s, then exceeds the 4x30s left after one wait.
        assert fn.call_count == 2
        assert sleeps == [30.0]

    def test_quota_exhaustion_never_retried(self, sleeps):
        fn = MagicMock(side_effect=_FakeStatusError(code="insufficient_quota"))
        with pytest.raises(_FakeStatusError):
            call_with_rate_limit_retry(fn)
        assert fn.call_count == 1
        assert sleeps == []

    def test_non_rate_limit_error_propagates(self, sleeps):
        fn = MagicMock(side_effect=ValueError("schema"))
        with pytest.raises(ValueError):
            call_with_rate_limit_retry(fn)
        assert fn.call_count == 1
        assert sleeps == []

    def test_raises_after_budget_exhausted(self, sleeps, monkeypatch):
        monkeypatch.setenv("TRADINGAGENTS_RATE_LIMIT_RETRIES", "2")
        fn = MagicMock(side_effect=_FakeStatusError())
        with pytest.raises(_FakeStatusError):
            call_with_rate_limit_retry(fn)
        assert fn.call_count == 3  # initial + 2 retries
        assert len(sleeps) == 2

    def test_zero_retries_disables_layer(self, sleeps, monkeypatch):
        monkeypatch.setenv("TRADINGAGENTS_RATE_LIMIT_RETRIES", "0")
        fn = MagicMock(side_effect=_FakeStatusError())
        with pytest.raises(_FakeStatusError):
            call_with_rate_limit_retry(fn)
        assert fn.call_count == 1
        assert sleeps == []


# ---------------------------------------------------------------------------
# structured-output fallback interaction
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestStructuredFallbackInteraction:
    def test_rate_limit_reraises_without_freetext_fallback(self):
        from tradingagents.agents.utils.structured import invoke_structured_or_freetext

        structured = MagicMock()
        structured.invoke.side_effect = _FakeStatusError()
        plain = MagicMock()

        with pytest.raises(_FakeStatusError):
            invoke_structured_or_freetext(
                structured, plain, "prompt", lambda r: "rendered", "Research Manager"
            )
        plain.invoke.assert_not_called()

    def test_format_errors_still_fall_back(self):
        from tradingagents.agents.utils.structured import invoke_structured_or_freetext

        structured = MagicMock()
        structured.invoke.side_effect = ValueError("malformed JSON")
        plain = MagicMock()
        plain.invoke.return_value = SimpleNamespace(content="free text")

        out = invoke_structured_or_freetext(
            structured, plain, "prompt", lambda r: "rendered", "Trader"
        )
        assert out == "free text"
        plain.invoke.assert_called_once_with("prompt")


# ---------------------------------------------------------------------------
# Client wiring: Normalized*.invoke rides out a 429
# ---------------------------------------------------------------------------


def _flaky_parent_invoke(returned_message):
    """Parent invoke that 429s once, then returns ``returned_message``."""
    state = {"calls": 0}

    def fake_invoke(self, input, config=None, **kwargs):
        state["calls"] += 1
        if state["calls"] == 1:
            raise _FakeStatusError()
        return returned_message

    return fake_invoke, state


@pytest.mark.unit
class TestClientWiring:
    @pytest.mark.parametrize("finish_reason,second_answer,expected_calls", [
        (None, "ok", 2), (None, "", 2), ("length", "", 1), ("content_filter", "", 1),
    ])
    def test_incomplete_completion(self, monkeypatch, finish_reason, second_answer, expected_calls):
        from langchain_core.messages import AIMessage
        from langchain_openai import ChatOpenAI

        from tradingagents.llm_clients.base_client import EmptyModelResponseError
        from tradingagents.llm_clients.openai_client import NormalizedChatOpenAI

        parent = MagicMock(side_effect=[
            AIMessage(content="", response_metadata={"finish_reason": finish_reason}),
            AIMessage(content=second_answer),
        ])
        monkeypatch.setattr(ChatOpenAI, "invoke", parent)
        llm = NormalizedChatOpenAI(model="gpt-test", api_key="test", use_responses_api=False)
        if second_answer:
            assert llm.invoke("hello").content == second_answer
        else:
            with pytest.raises(EmptyModelResponseError):
                llm.invoke("hello")
        assert parent.call_count == expected_calls

    @pytest.mark.parametrize("responses,fields", [
        (True, {}),
        (False, {"additional_kwargs": {"refusal": "denied"}}),
        (False, {"invalid_tool_calls": [{"name": "quote", "args": "{"}]}),
    ])
    def test_other_empty_messages_raise_without_replay(self, monkeypatch, responses, fields):
        from langchain_core.messages import AIMessage
        from langchain_openai import ChatOpenAI

        from tradingagents.llm_clients.base_client import EmptyModelResponseError
        from tradingagents.llm_clients.openai_client import NormalizedChatOpenAI

        parent = MagicMock(return_value=AIMessage(content="", **fields))
        monkeypatch.setattr(ChatOpenAI, "invoke", parent)
        llm = NormalizedChatOpenAI(model="gpt-test", api_key="test", use_responses_api=responses)
        with pytest.raises(EmptyModelResponseError):
            llm.invoke("hello")
        parent.assert_called_once()

    def test_empty_replay_shares_rate_limit_budget(self, sleeps, monkeypatch):
        from langchain_core.messages import AIMessage
        from langchain_openai import ChatOpenAI

        from tradingagents.llm_clients.openai_client import NormalizedChatOpenAI

        monkeypatch.setenv("TRADINGAGENTS_RATE_LIMIT_RETRIES", "1")
        parent = MagicMock(side_effect=[_FakeStatusError(), AIMessage(content=""), _FakeStatusError()])
        monkeypatch.setattr(ChatOpenAI, "invoke", parent)
        llm = NormalizedChatOpenAI(model="gpt-test", api_key="test", use_responses_api=False)
        with pytest.raises(_FakeStatusError):
            llm.invoke("hello")
        assert parent.call_count == 3
        assert sleeps == [20.0]

    def test_anthropic_invoke_retries_and_normalizes(self, sleeps, monkeypatch):
        from langchain_anthropic import ChatAnthropic
        from langchain_core.messages import AIMessage

        from tradingagents.llm_clients.anthropic_client import NormalizedChatAnthropic

        message = AIMessage(content=[{"type": "text", "text": "ok"}])
        fake_invoke, state = _flaky_parent_invoke(message)
        monkeypatch.setattr(ChatAnthropic, "invoke", fake_invoke)

        llm = NormalizedChatAnthropic(model="claude-sonnet-4-5", api_key="test")
        result = llm.invoke("hello")

        assert state["calls"] == 2
        assert sleeps == [20.0]
        assert result.content == "ok"

    def test_openai_invoke_retries_and_normalizes(self, sleeps, monkeypatch):
        from langchain_core.messages import AIMessage
        from langchain_openai import ChatOpenAI

        from tradingagents.llm_clients.openai_client import NormalizedChatOpenAI

        message = AIMessage(content=[{"type": "text", "text": "ok"}])
        fake_invoke, state = _flaky_parent_invoke(message)
        monkeypatch.setattr(ChatOpenAI, "invoke", fake_invoke)

        llm = NormalizedChatOpenAI(model="gpt-5.5", api_key="test")
        result = llm.invoke("hello")

        assert state["calls"] == 2
        assert sleeps == [20.0]
        assert result.content == "ok"

    @pytest.mark.parametrize("retry_after", [9, 604800])
    def test_google_structured_output_handles_proxy_cooldown(self, sleeps, retry_after):
        import httpx
        from langchain_google_genai.chat_models import ChatGoogleGenerativeAIError
        from pydantic import BaseModel

        from tradingagents.llm_clients.google_client import NormalizedChatGoogleGenerativeAI

        class Reply(BaseModel):
            answer: str

        requests = []

        def respond(request):
            requests.append(request)
            if len(requests) == 1:
                return httpx.Response(
                    429, headers={"Retry-After": str(retry_after)},
                    json={"error": {"code": "model_cooldown", "message": "Model cooling down"}},
                )
            return httpx.Response(200, json={"candidates": [{
                "content": {"role": "model", "parts": [{"text": '{"answer": "ok"}'}]},
                "finishReason": "STOP",
            }]})

        llm = NormalizedChatGoogleGenerativeAI(
            model="gemini-4-hydrogen-xhigh", api_key="test", vertexai=False, max_retries=1,
            client_args={"transport": httpx.MockTransport(respond)},
        ).with_structured_output(Reply)

        if retry_after == 9:
            assert llm.invoke("hello") == Reply(answer="ok")
            assert sleeps == [9.0]
            assert len(requests) == 2
        else:
            with pytest.raises(ChatGoogleGenerativeAIError) as caught:
                llm.invoke("hello")
            assert is_rate_limit_error(caught.value)
            assert sleeps == []
            assert len(requests) == 1

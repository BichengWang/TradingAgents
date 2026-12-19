"""Default ``max_tokens`` for Claude IDs newer than the installed SDK.

langchain-anthropic sizes ``max_tokens`` from its bundled model profiles and
falls back to 4096 for any ID it does not list. Adaptive thinking at xhigh
effort spends that whole budget before answering (stop reason: max_tokens),
so a point release such as ``claude-fable-5-2`` borrows the output limit of
its longest known prefix (``claude-fable-5``).
"""

import pytest
from langchain_core.messages import HumanMessage

from tradingagents.batch.adapters import AnthropicBatchAdapter
from tradingagents.llm_clients import anthropic_client as mod


def _profiles(monkeypatch, profiles):
    monkeypatch.setattr(mod, "_sdk_profile", lambda model: dict(profiles.get(model, {})))


@pytest.mark.unit
class TestFamilyMaxTokens:
    def test_unknown_point_release_inherits_family_output_limit(self, monkeypatch):
        _profiles(monkeypatch, {"claude-fable-5": {"max_output_tokens": 128000}})
        assert mod.NormalizedChatAnthropic(model="claude-fable-5-2", api_key="x").max_tokens == 128000

    def test_dated_snapshot_uses_its_point_release(self, monkeypatch):
        _profiles(monkeypatch, {"claude-opus-4-7": {"max_output_tokens": 128000}})
        llm = mod.NormalizedChatAnthropic(model="claude-opus-4-7-20260416", api_key="x")
        assert llm.max_tokens == 128000

    def test_dated_snapshot_of_unknown_release_inherits_family_limit(self, monkeypatch):
        _profiles(monkeypatch, {"claude-opus-5": {"max_output_tokens": 128000}})
        llm = mod.NormalizedChatAnthropic(model="claude-opus-5-7-20270101", api_key="x")
        assert llm.max_tokens == 128000

    def test_known_model_keeps_its_own_limit(self, monkeypatch):
        _profiles(monkeypatch, {
            "claude-haiku-4-5": {"max_output_tokens": 64000},
            "claude-haiku-4": {"max_output_tokens": 999999},
        })
        assert mod._family_max_output_tokens("claude-haiku-4-5") is None

    def test_explicit_max_tokens_wins(self, monkeypatch):
        _profiles(monkeypatch, {"claude-fable-5": {"max_output_tokens": 128000}})
        llm = mod.NormalizedChatAnthropic(model="claude-fable-5-2", api_key="x", max_tokens=2048)
        assert llm.max_tokens == 2048

    def test_no_family_profile_keeps_sdk_fallback(self, monkeypatch):
        _profiles(monkeypatch, {})
        assert mod.NormalizedChatAnthropic(model="claude-newfamily-1-2", api_key="x").max_tokens == 4096

    def test_configured_max_tokens_reaches_the_client(self):
        llm = mod.AnthropicClient(model="claude-fable-5-2", api_key="x", max_tokens=8192).get_llm()
        assert llm.max_tokens == 8192


@pytest.mark.unit
class TestInstalledSdk:
    """Against the real bundled profiles: the incident's model on both paths."""

    def test_live_client_gives_fable_5_2_a_full_budget(self):
        llm = mod.AnthropicClient(model="claude-fable-5-2", api_key="x", effort="xhigh").get_llm()
        assert llm.max_tokens > 4096

    def test_batch_payload_gives_fable_5_2_a_full_budget(self):
        payload = AnthropicBatchAdapter({"anthropic_effort": "max", "api_key": "x"}).build_payload(
            model="claude-fable-5-2", messages=[HumanMessage("hi")], request_kwargs={},
        )
        assert payload["max_tokens"] > 4096

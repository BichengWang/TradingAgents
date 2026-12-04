"""The Responses API only exists on native OpenAI; a custom base_url on the
openai provider must fall back to Chat Completions (#1024)."""

from __future__ import annotations

import httpx
import pytest

from tradingagents.llm_clients.openai_client import (
    OpenAIClient,
    _is_native_openai_base_url,
)


@pytest.mark.unit
class TestNativeBaseUrl:
    def test_unset_is_native(self):
        assert _is_native_openai_base_url(None) is True
        assert _is_native_openai_base_url("") is True

    def test_openai_hosts_are_native(self):
        assert _is_native_openai_base_url("https://api.openai.com/v1") is True
        assert _is_native_openai_base_url("api.openai.com/v1") is True

    def test_custom_endpoints_are_not_native(self):
        assert _is_native_openai_base_url("http://localhost:1234/v1") is False
        assert _is_native_openai_base_url("https://my-gateway.example.com/v1") is False
        assert _is_native_openai_base_url("https://api.openai.com.evil.com/v1") is False


@pytest.mark.unit
class TestResponsesApiSelection:
    def test_native_openai_enables_responses_api(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        monkeypatch.delenv("OPENAI_API_BASE", raising=False)
        monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
        llm = OpenAIClient("gpt-5.5", provider="openai").get_llm()
        assert llm.use_responses_api is True

    @pytest.mark.parametrize("provider,model,url_source", [
        ("openai", "gpt-5.5", "argument"),
        ("openai", "gpt-6.2-sol", "argument"),
        ("openai", "gpt-6.2-sol", "OPENAI_API_BASE"),
        ("openai", "gpt-6.2-sol", "OPENAI_BASE_URL"),
        ("openai_compatible", "gpt-6.2-sol", "argument"),
    ])
    def test_custom_endpoint_receives_tool_call(self, monkeypatch, provider, model, url_source):
        url = "https://gateway.invalid/v1"
        monkeypatch.delenv("OPENAI_API_BASE", raising=False)
        monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
        if url_source != "argument":
            monkeypatch.setenv(url_source, url)

        def respond(request):
            assert str(request.url) == url + "/chat/completions"
            return httpx.Response(200, json={"choices": [{
                "index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop",
            }]})

        with httpx.Client(transport=httpx.MockTransport(respond)) as transport:
            llm = OpenAIClient(
                model, base_url=url if url_source == "argument" else None,
                provider=provider, api_key="fixture", http_client=transport,
            ).get_llm()
            tool = {"name": "quote", "description": "Get a quote", "parameters": {"type": "object"}}
            assert llm.bind_tools([tool]).invoke("Get a quote").content == "ok"

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app.cache import EmbeddedSemanticCache
from app.router import LLMRouter


@pytest.fixture
def client(tmp_path, monkeypatch):
    router = LLMRouter()
    for provider in router.providers:
        monkeypatch.delenv(provider.api_key_env, raising=False)
    monkeypatch.setattr(main, "router", router)
    monkeypatch.setattr(main, "cache", EmbeddedSemanticCache(str(tmp_path / "test.db")))
    with TestClient(main.app) as client:
        yield client


endpoint = "/v1/chat/completions"
payload = {"messages": [{"role": "user", "content": "Olá"}]}


@pytest.mark.parametrize("failure", [429, 502, "timeout", "invalid"])
def test_fallback_and_metrics(client, monkeypatch, failure):
    monkeypatch.setenv("GROQ_API_KEY", "test")
    monkeypatch.setenv("GEMINI_API_KEY", "test")

    async def post(url, **kwargs):
        if "groq" in url:
            if failure == "timeout":
                raise httpx.ReadTimeout("simulação")
            if failure == "invalid":
                return httpx.Response(200, json={})
            return httpx.Response(failure, headers={"Retry-After": "120"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(main.http_client, "post", post)
    data = client.post(endpoint, json=payload).json()["_router_metadata"]
    assert data["provider"] == "gemini"
    assert [item["provider"] for item in data["attempts"]] == ["groq", "gemini"]
    stats = client.get("/health").json()["providers"]
    assert stats[0]["success_rate"] == 0 and not stats[0]["available"]
    assert stats[1]["success_rate"] == 1 and stats[1]["mean_latency_ms"] >= 0
    assert stats[2]["mean_latency_ms"] is None
    client.post(endpoint, json={**payload, "max_tokens": 20})
    assert main.router.providers[1].attempts == 2
    assert main.router.providers[0].attempts == 1


def test_unavailable_is_never_cached(client, monkeypatch):
    assert client.post(endpoint, json=payload).status_code == 503
    monkeypatch.setenv("GROQ_API_KEY", "test")
    main.router.providers[0].mark_rate_limited()
    assert client.post(endpoint, json=payload).status_code == 503
    assert main.cache.stats["hits"] == 0 and not main.cache.l1_cache
    assert main.router.providers[0].attempts == 0


@pytest.mark.parametrize("choices", ["ok", [None], [{}], [{"message": {"content": " "}}],
                                    [{"message": {"tool_calls": [None]}}]])
def test_malformed_success_is_not_cached(client, monkeypatch, choices):
    monkeypatch.setenv("GROQ_API_KEY", "test")

    async def post(url, **kwargs):
        return httpx.Response(200, json={"choices": choices})

    monkeypatch.setattr(main.http_client, "post", post)
    assert client.post(endpoint, json=payload).status_code == 503
    assert main.router.providers[0].successes == 0
    assert not main.cache.l1_cache


def test_tool_call_without_text_is_valid(client, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test")
    message = {"content": None, "tool_calls": [{"function": {"name": "horario", "arguments": "{}"}}]}

    async def post(url, **kwargs):
        return httpx.Response(200, json={"choices": [{"message": message}]})

    monkeypatch.setattr(main.http_client, "post", post)
    assert client.post(endpoint, json=payload).json()["choices"][0]["message"] == message


def test_invalid_json_never_reaches_provider(client):
    assert client.post(endpoint, content=b"{").status_code == 400
    assert not any(p.attempts for p in main.router.providers)

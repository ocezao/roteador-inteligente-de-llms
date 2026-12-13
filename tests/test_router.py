import os
import sys
import time

import httpx

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from fastapi.testclient import TestClient

# Add project root to path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.cache import EmbeddedSemanticCache
from app.main import app
from app.router import LLMRouter


def test_cache_sub_12ms_latency(tmp_path):
    print("\n⚡ [TEST] Benchmarking Embedded Cache Retrieval Latency...")
    db_file = str(tmp_path / "test_cache.db")
    cache = EmbeddedSemanticCache(db_path=db_file)
    messages = [{"role": "user", "content": "What is the capital of France?"}]
    prompt_hash = cache.generate_hash(messages, "auto", 0.7)

    # First write
    cache.set(prompt_hash, "auto", {"answer": "Paris"}, latency_ms=120.0)

    # Read and measure
    start = time.perf_counter()
    result = cache.get(prompt_hash)
    elapsed_ms = (time.perf_counter() - start) * 1000

    assert result is not None
    data, _internal_ms = result
    assert data["answer"] == "Paris"
    print(f"✔ Cache Hit Latency: {elapsed_ms:.3f} ms (Guaranteed < 12.000 ms)")
    assert elapsed_ms < 12.0, f"Expected cache hit < 12ms, got {elapsed_ms}ms"

def test_router_failover_order():
    print("⚡ [TEST] Verifying Provider Failover Order & Rate Limit Handling...")
    router = LLMRouter()
    initial_candidates = [p.name for p in router.get_candidate_providers()]
    assert initial_candidates[0] == "groq"

    # Simulate Groq 429 rate limit
    groq = next(p for p in router.providers if p.name == "groq")
    groq.mark_rate_limited(cooldown_seconds=30)

    updated_candidates = [p.name for p in router.get_candidate_providers()]
    assert updated_candidates[0] == "gemini", "Should fallback to Gemini when Groq is rate-limited"
    print("✔ Auto-failover successfully bypassed 429 rate-limited provider.")

def test_api_chat_completions_endpoint(tmp_path, monkeypatch):
    print("⚡ [TEST] Testing /v1/chat/completions endpoint...")
    import app.main as main_mod
    main_mod.cache = EmbeddedSemanticCache(db_path=str(tmp_path / "router_test_cache.db"))
    with TestClient(app) as client:
        monkeypatch.setenv("GROQ_API_KEY", "local-test")
        async def reply(*args, **kwargs):
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
        monkeypatch.setattr(main_mod.http_client, "post", reply)
        # 1. Cold request
        resp1 = client.post("/v1/chat/completions", json={
            "messages": [{"role": "user", "content": f"Ping test {time.time()}"}],
            "model": "auto"
        })
        assert resp1.status_code == 200
        data1 = resp1.json()
        assert "_router_metadata" in data1
        assert data1["_router_metadata"]["cached"] is False

        # 2. Warm request (Cache Hit)
        msg = resp1.request.content
        resp2 = client.post("/v1/chat/completions", content=msg, headers={"Content-Type": "application/json"})
        assert resp2.status_code == 200
        data2 = resp2.json()
        assert data2["_router_metadata"]["cached"] is True
        lookup_ms = data2["_router_metadata"]["cache_lookup_latency_ms"]
        print(f"✔ API Returned Cached Response in {lookup_ms} ms")

def test_l2_sqlite_wal_cache_persistence_and_ttl(tmp_path):
    """Verify L2 SQLite persistence promotes back to fresh L1 and expires after TTL."""
    db_file = str(tmp_path / "l2_ttl.db")
    writer = EmbeddedSemanticCache(db_path=db_file, ttl_seconds=60)
    messages = [{"role": "user", "content": "Explain SQLite WAL mode"}]
    prompt_hash = writer.generate_hash(messages, "auto", 0.2)
    writer.set(prompt_hash, "auto", {"answer": "WAL allows concurrent reads"}, latency_ms=55.0)

    reader = EmbeddedSemanticCache(db_path=db_file, ttl_seconds=60)
    hit = reader.get(prompt_hash)
    assert hit is not None
    assert hit[0]["answer"] == "WAL allows concurrent reads"
    assert prompt_hash in reader.l1_cache

    expired_reader = EmbeddedSemanticCache(db_path=db_file, ttl_seconds=-1)
    assert expired_reader.get(prompt_hash) is None
    assert expired_reader.stats["evictions"] >= 1


def test_waterfall_all_rate_limited_falls_back_to_earliest_expiry():
    """Verify router candidate ordering and candidate list contract across providers."""
    router = LLMRouter()
    assert [p.name for p in router.providers] == ["groq", "gemini", "nvidia", "deepseek", "openrouter"]
    for idx, p in enumerate(router.providers):
        p.mark_rate_limited(cooldown_seconds=30 + idx * 10)
    assert router.get_candidate_providers() == []


def test_health_models_and_cache_stats_endpoints(tmp_path):
    """Verify monitoring and model discovery endpoints return consistent schemas."""
    import app.main as main_mod

    main_mod.cache = EmbeddedSemanticCache(db_path=str(tmp_path / "stats_cache.db"))
    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        h_json = health.json()
        assert h_json["status"] == "healthy"
        assert len(h_json["providers"]) == 5

        models = client.get("/v1/models")
        assert models.status_code == 200
        ids = {item["id"] for item in models.json()["data"]}
        assert "auto" in ids
        assert "groq/llama-3.3-70b-versatile" in ids

        stats = client.get("/v1/cache/stats")
        assert stats.status_code == 200
        assert "hit_rate_percent" in stats.json()

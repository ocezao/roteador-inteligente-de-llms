import os
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .cache import EmbeddedSemanticCache
from .router import LLMRouter, ProvidersUnavailable

# Module-level state
cache = EmbeddedSemanticCache(db_path=os.path.join(os.path.dirname(__file__), "..", "cache.db"))
router = LLMRouter()
http_client: httpx.AsyncClient = None
_start_time: float = 0.0
_request_count: int = 0

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Modern lifespan handler (replaces deprecated on_event)."""
    global http_client, _start_time
    http_client = httpx.AsyncClient()
    _start_time = time.time()
    yield
    await http_client.aclose()

app = FastAPI(
    title="Roteador inteligente de LLMs",
    description="Roteamento por prioridade com contingência e métricas por provedor",
    version="0.1.0",
    lifespan=lifespan
)

@app.get("/health")
def health_check():
    uptime_seconds = round(time.time() - _start_time, 1) if _start_time else 0
    return {
        "status": "healthy",
        "service": "roteador-inteligente-de-llms",
        "version": "0.1.0",
        "uptime_seconds": uptime_seconds,
        "total_requests": _request_count,
        "cache_stats": cache.stats,
        "providers": [
            p.stats()
            for p in router.providers
        ]
    }

@app.get("/v1/cache/stats")
def cache_stats():
    """Dedicated cache monitoring endpoint."""
    total = cache.stats["hits"] + cache.stats["misses"]
    hit_rate = round((cache.stats["hits"] / total * 100), 1) if total > 0 else 0.0
    return {
        "hits": cache.stats["hits"],
        "misses": cache.stats["misses"],
        "total_lookups": total,
        "hit_rate_percent": hit_rate,
        "l1_cache_size": len(cache.l1_cache),
        "max_l1_items": cache.max_l1_items,
        "cache_ttl_seconds": cache.ttl_seconds
    }

@app.get("/v1/models")
def list_models():
    return {
        "object": "list",
        "data": [{"id": "auto", "object": "model", "owned_by": "m4st"}]
        + [
            {"id": f"{p.name}/{p.default_model}", "object": "model", "owned_by": p.name}
            for p in router.providers
        ],
    }

@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    global _request_count
    _request_count += 1

    try:
        payload = await request.json()
    except ValueError:
        return JSONResponse({"error": "JSON inválido."}, status_code=400)
    if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
        return JSONResponse({"error": "Informe uma lista de mensagens."}, status_code=422)
    if payload.get("stream"):
        return JSONResponse({"error": "Streaming indisponível."}, status_code=422)
    model = payload.get("model", "auto")
    prompt_hash = cache.request_hash(payload)
    cached_result = cache.get(prompt_hash)

    if cached_result:
        data, lookup_latency_ms = cached_result
        # Inject cache hit metadata
        response_copy = data.copy()
        response_copy["_router_metadata"] = {
            "cached": True,
            "cache_lookup_latency_ms": round(lookup_latency_ms, 3),
            "provider": data.get("_router_metadata", {}).get("provider"),
        }
        return JSONResponse(content=response_copy)

    # 2. Cache Miss: Execute Router with Waterfall Failover
    try:
        data, _provider, latency_ms = await router.execute_with_fallback(payload, http_client)
    except ProvidersUnavailable:
        return JSONResponse({"error": "Nenhum provedor disponível."}, status_code=503)

    # 3. Store into Cache for future requests
    cache.set(prompt_hash, model, data, latency_ms)

    return JSONResponse(content=data)

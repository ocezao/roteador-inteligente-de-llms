from __future__ import annotations

import os
import time
from typing import Any

import httpx


def usable_choices(data: Any) -> bool:
    """Accept chat messages with text, a refusal, or a structured tool call."""
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices:
        return False
    for choice in choices:
        message = choice.get("message") if isinstance(choice, dict) else None
        if not isinstance(message, dict):
            return False
        if any(isinstance(message.get(k), str) and message[k].strip() for k in ("content", "refusal")):
            continue
        calls = message.get("tool_calls")
        if not isinstance(calls, list) or not calls:
            return False
        for call in calls:
            func = call.get("function") if isinstance(call, dict) else None
            if not isinstance(func, dict) or not isinstance(func.get("name"), str) or not func["name"].strip():
                return False
            if not isinstance(func.get("arguments"), str):
                return False
    return True


class ProvidersUnavailable(Exception):
    """All configured providers failed or are cooling down."""


class ProviderConfig:
    def __init__(
        self,
        name: str,
        base_url: str,
        api_key_env: str,
        default_model: str,
        priority: int,
    ):
        self.name = name
        self.base_url = base_url
        self.api_key_env = api_key_env
        self.default_model = default_model
        self.priority = priority
        self.rate_limited_until = 0.0
        self.attempts = 0
        self.successes = 0
        self.total_ms = 0.0

    def stats(self) -> dict:
        return {
            "name": self.name,
            "priority": self.priority,
            "available": bool(self.api_key) and self.is_available,
            "attempts": self.attempts,
            "successes": self.successes,
            "mean_latency_ms": round(self.total_ms / self.attempts, 2) if self.attempts else None,
            "success_rate": self.successes / self.attempts if self.attempts else None,
        }

    @property
    def api_key(self) -> str:
        return os.environ.get(self.api_key_env, "")

    @property
    def is_available(self) -> bool:
        return time.time() >= self.rate_limited_until

    def mark_rate_limited(self, cooldown_seconds: int = 60) -> None:
        self.rate_limited_until = time.time() + cooldown_seconds


class LLMRouter:
    """
    Cloud-First Waterfall Failover Engine for High-Throughput APIs.
    Priority: Groq -> Gemini -> NVIDIA NIM -> DeepSeek -> OpenRouter
    """

    def __init__(self):
        self.providers: list[ProviderConfig] = [
            ProviderConfig(
                name="groq",
                base_url="https://api.groq.com/openai/v1",
                api_key_env="GROQ_API_KEY",
                default_model="llama-3.3-70b-versatile",
                priority=1,
            ),
            ProviderConfig(
                name="gemini",
                base_url="https://generativelanguage.googleapis.com/v1beta/openai",
                api_key_env="GEMINI_API_KEY",
                default_model="gemini-2.5-flash",
                priority=2,
            ),
            ProviderConfig(
                name="nvidia",
                base_url="https://integrate.api.nvidia.com/v1",
                api_key_env="NVIDIA_API_KEY",
                default_model="nvidia/llama-3.3-70b-instruct",
                priority=3,
            ),
            ProviderConfig(
                name="deepseek",
                base_url="https://api.deepseek.com/v1",
                api_key_env="DEEPSEEK_API_KEY",
                default_model="deepseek-chat",
                priority=4,
            ),
            ProviderConfig(
                name="openrouter",
                base_url="https://openrouter.ai/api/v1",
                api_key_env="OPENROUTER_API_KEY",
                default_model="google/gemini-2.5-flash",
                priority=5,
            ),
        ]

    def get_candidate_providers(self) -> list[ProviderConfig]:
        available = [p for p in self.providers if p.is_available]
        available.sort(key=lambda x: x.priority)
        return available

    async def execute_with_fallback(
        self, payload: dict[str, Any], client: httpx.AsyncClient
    ) -> tuple[dict[str, Any], str, float]:
        candidates = self.get_candidate_providers()
        attempts = []

        for provider in candidates:
            if not provider.api_key:
                continue

            headers = {
                "Authorization": f"Bearer {provider.api_key}",
                "Content-Type": "application/json",
            }

            req_payload = payload.copy()
            if req_payload.get("model") in ["default", "auto", None]:
                req_payload["model"] = provider.default_model

            start_t = time.perf_counter()
            try:
                response = await client.post(
                    f"{provider.base_url}/chat/completions",
                    headers=headers,
                    json=req_payload,
                    timeout=15.0,
                )

                if response.status_code == 429 or response.status_code >= 500:
                    retry = response.headers.get("Retry-After", "")
                    delay = int(retry) if retry.isascii() and retry.isdigit() and len(retry) <= 6 else 60
                    provider.mark_rate_limited(min(3600, max(1, delay)))
                    continue

                if response.status_code == 200:
                    latency = (time.perf_counter() - start_t) * 1000
                    data = response.json()
                    if not usable_choices(data):
                        provider.mark_rate_limited(30)
                        continue
                    provider.successes += 1
                    data["_router_metadata"] = {
                        "attempts": attempts,
                        "provider": provider.name,
                        "model": req_payload["model"],
                        "latency_ms": round(latency, 2),
                        "cached": False,
                    }
                    return data, provider.name, latency
            except (httpx.HTTPError, ValueError, RuntimeError):
                provider.mark_rate_limited(30)
            finally:
                elapsed = (time.perf_counter() - start_t) * 1000
                provider.total_ms += elapsed
                provider.attempts += 1
                attempts.append({"provider": provider.name, "latency_ms": round(elapsed, 2)})

        raise ProvidersUnavailable

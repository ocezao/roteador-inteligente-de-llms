"""Tempos de consulta da mesma chave em memória e no SQLite local."""

import json
import platform
import sqlite3
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from app.cache import EmbeddedSemanticCache


def measure(cache, key, expected, n, *, force_sqlite=False):
    samples = []
    for _ in range(n):
        if force_sqlite:
            cache.l1_cache.clear()
            cache._l1_timestamps.clear()
        start = perf_counter_ns()
        result = cache.get(key)
        samples.append(perf_counter_ns() - start)
        if result is None or result[0] != expected:
            raise RuntimeError("O cache não devolveu a resposta gravada.")
    samples.sort()
    return {f"p{p}_us": samples[ceil(n * p / 100) - 1] / 1000 for p in (50, 95)}


def run(n=500):
    with TemporaryDirectory() as directory:
        db = str(Path(directory) / "medicao.db")
        writer = EmbeddedSemanticCache(db)
        key = writer.request_hash({"messages": [{"role": "user", "content": "Qual o prazo?"}]})
        expected = {"choices": [{"message": {"content": "Dez dias."}}]}
        writer.set(key, "auto", expected, latency_ms=0.0)
        # Evict the in-memory entry outside the timed interval.
        reader = EmbeddedSemanticCache(db)
        return {
            "sistema": platform.system(), "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version, "amostras_por_camada": n,
            "memoria": measure(writer, key, expected, n),
            "sqlite_wal": measure(reader, key, expected, n, force_sqlite=True),
        }


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))

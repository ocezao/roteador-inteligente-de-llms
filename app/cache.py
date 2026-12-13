from contextlib import closing
import hashlib
import json
import sqlite3
import time
from typing import Optional, Tuple, Dict, Any

class EmbeddedSemanticCache:
    """
    Exact-match cache. Class name retained for compatibility.
    Uses SQLite in WAL (Write-Ahead-Logging) mode with an in-memory L1 FIFO layer.
    Zero-Redis, zero-Docker dependency.
    Supports configurable TTL for automatic cache expiry.
    """
    def __init__(self, db_path: str = "cache.db", max_l1_items: int = 500, ttl_seconds: int = 3600):
        self.db_path = db_path
        self.max_l1_items = max_l1_items
        self.ttl_seconds = ttl_seconds
        self.l1_cache: Dict[str, Dict[str, Any]] = {}
        self._l1_timestamps: Dict[str, float] = {}
        self.stats = {"hits": 0, "misses": 0, "evictions": 0}
        self._init_db()

    def _init_db(self):
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS prompt_cache (
                    prompt_hash TEXT PRIMARY KEY,
                    model TEXT,
                    response_json TEXT,
                    created_at REAL,
                    latency_ms REAL
                )
            """)
            conn.commit()

    @staticmethod
    def request_hash(payload: dict) -> str:
        # Include all generation parameters and message boundaries in the key.
        encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def generate_hash(self, messages: list, model: str, temperature: float = 0.7) -> str:
        # Normalize messages to avoid whitespace/casing drift
        normalized = []
        for m in messages:
            role = m.get("role", "").strip().lower()
            content = m.get("content", "").strip()
            normalized.append(f"{role}:{content}")
        payload = f"{model}|{temperature:.2f}|{'|'.join(normalized)}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _is_expired(self, created_at: float) -> bool:
        """Check if a cache entry has exceeded its TTL."""
        return (time.time() - created_at) > self.ttl_seconds

    def get(self, prompt_hash: str) -> Optional[Tuple[Dict[str, Any], float]]:
        start_t = time.perf_counter()

        # Check L1 memory first
        if prompt_hash in self.l1_cache:
            # Check TTL
            if self._is_expired(self._l1_timestamps.get(prompt_hash, 0)):
                del self.l1_cache[prompt_hash]
                del self._l1_timestamps[prompt_hash]
                self.stats["evictions"] += 1
            else:
                elapsed_ms = (time.perf_counter() - start_t) * 1000
                self.stats["hits"] += 1
                return self.l1_cache[prompt_hash], elapsed_ms

        # Check L2 SQLite WAL
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            cursor = conn.cursor()
            cursor.execute("SELECT response_json, created_at FROM prompt_cache WHERE prompt_hash = ?", (prompt_hash,))
            row = cursor.fetchone()
            if row:
                # Check TTL
                if self._is_expired(row[1]):
                    conn.execute("DELETE FROM prompt_cache WHERE prompt_hash = ?", (prompt_hash,))
                    conn.commit()
                    self.stats["evictions"] += 1
                    self.stats["misses"] += 1
                    return None

                data = json.loads(row[0])
                # Promote to L1
                if len(self.l1_cache) >= self.max_l1_items:
                    evict_key = next(iter(self.l1_cache))
                    del self.l1_cache[evict_key]
                    del self._l1_timestamps[evict_key]
                self.l1_cache[prompt_hash] = data
                self._l1_timestamps[prompt_hash] = row[1]
                elapsed_ms = (time.perf_counter() - start_t) * 1000
                self.stats["hits"] += 1
                return data, elapsed_ms

        self.stats["misses"] += 1
        return None

    def set(self, prompt_hash: str, model: str, response_data: Dict[str, Any], latency_ms: float):
        now = time.time()

        # Update L1
        if len(self.l1_cache) >= self.max_l1_items:
            evict_key = next(iter(self.l1_cache))
            del self.l1_cache[evict_key]
            del self._l1_timestamps[evict_key]
        self.l1_cache[prompt_hash] = response_data
        self._l1_timestamps[prompt_hash] = now

        # Write L2
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                "INSERT OR REPLACE INTO prompt_cache (prompt_hash, model, response_json, created_at, latency_ms) VALUES (?, ?, ?, ?, ?)",
                (prompt_hash, model, json.dumps(response_data), now, latency_ms)
            )
            conn.commit()

    def cleanup_expired(self) -> int:
        """Remove all expired entries from L2 storage. Returns count of removed entries."""
        cutoff = time.time() - self.ttl_seconds
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM prompt_cache WHERE created_at < ?", (cutoff,))
            count = cursor.fetchone()[0]
            if count > 0:
                conn.execute("DELETE FROM prompt_cache WHERE created_at < ?", (cutoff,))
                conn.commit()
            return count

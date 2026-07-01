"""Observability: structured logging + lightweight metrics (spec 14, R3/R4/R6).

- `get_logger(name)` — a leveled logger (level from `DT_LOG_LEVEL`, default INFO) so the
  chain is traceable and fallbacks/retries are visible instead of swallowed.
- `metrics` — a tiny thread-safe registry (counters + latency sums) surfaced in the twin
  scorecard and the dashboard's `/metrics` (Prometheus text). Notably the **model-fallback
  rate** (SLM/LLM → rules), which used to be silently swallowed.

Pure stdlib.
"""
from __future__ import annotations

import logging
import os
import threading

_configured = False


def get_logger(name: str = "dt") -> logging.Logger:
    global _configured
    if not _configured:
        logging.basicConfig(
            level=os.environ.get("DT_LOG_LEVEL", "INFO").upper(),
            format="%(asctime)s %(levelname)s %(name)s %(message)s",
        )
        _configured = True
    return logging.getLogger(name)


class Metrics:
    """Counters and latency accumulators. `incr` / `observe`, read via `snapshot` / prometheus."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, float] = {}
        self._latency: dict[str, list] = {}   # name -> [sum, count]

    def incr(self, name: str, n: float = 1) -> None:
        with self._lock:
            self._counters[name] = self._counters.get(name, 0) + n

    def observe(self, name: str, seconds: float) -> None:
        with self._lock:
            acc = self._latency.setdefault(name, [0.0, 0])
            acc[0] += seconds
            acc[1] += 1

    def snapshot(self) -> dict:
        with self._lock:
            out = dict(self._counters)
            for name, (total, count) in self._latency.items():
                out[f"{name}_avg_s"] = round(total / count, 3) if count else 0.0
                out[f"{name}_count"] = count
            # Convenience rate: model fallbacks / triages.
            tri = self._counters.get("edge_triage_total", 0)
            if tri:
                out["edge_model_fallback_rate"] = round(
                    self._counters.get("edge_model_fallback_total", 0) / tri, 3)
            return out

    def prometheus(self) -> str:
        lines = []
        for k, v in self.snapshot().items():
            lines.append(f"dt_{k} {v}")
        return "\n".join(lines) + "\n"


metrics = Metrics()

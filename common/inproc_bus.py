"""A tiny in-process pub/sub bus with MQTT-style topic matching (no broker, stdlib).

Lets the whole twin (sim → edge → central → state mirror) run wired together in one
process — the same `publish(topic, payload, qos, retain)` the agents already take, plus
`subscribe(filter, cb)` with `+` (single level) and `#` (multi level) wildcards. Delivery
is synchronous and re-entrant (a callback may publish), which mirrors how the agents chain
(telemetry → triage → escalation → diagnosis → control) without threads or serialization.

This is a convenience for the offline/demo twin (spec 05); the real deployments still use
MQTT via common/mqtt_helpers.py.
"""
from __future__ import annotations

import sys
from typing import Callable


def _matches(filter_parts: list[str], topic_parts: list[str]) -> bool:
    i = 0
    for fp in filter_parts:
        if fp == "#":
            return True
        if i >= len(topic_parts):
            return False
        if fp != "+" and fp != topic_parts[i]:
            return False
        i += 1
    return i == len(topic_parts)


class InProcBus:
    def __init__(self) -> None:
        self._subs: list[tuple[list[str], Callable]] = []
        self.retained: dict[str, dict] = {}
        self.count = 0  # messages published (bus volume metric)

    def subscribe(self, topic_filter: str, callback: Callable[[str, dict], None]) -> None:
        self._subs.append((topic_filter.split("/"), callback))
        # Replay any retained message that matches (MQTT semantics for late subscribers).
        for topic, payload in self.retained.items():
            if _matches(topic_filter.split("/"), topic.split("/")):
                callback(topic, payload)

    def unsubscribe(self, callback: Callable) -> int:
        """Remove every subscription bound to ``callback`` (used by the resilience tests to
        'kill' a node mid-run). Returns how many were removed. Uses ``==`` so a freshly
        re-bound method (``obj.method``, a new object each access) still matches."""
        before = len(self._subs)
        self._subs = [(f, cb) for f, cb in self._subs if cb != callback]
        return before - len(self._subs)

    def publish(self, topic: str, payload: dict, qos: int = 0, retain: bool = False) -> None:
        self.count += 1
        if retain:
            # Bounded by the (small, fixed) set of retained topics in this deployment.
            self.retained[topic] = payload
        parts = topic.split("/")
        for filt, cb in list(self._subs):
            if _matches(filt, parts):
                # Isolate subscribers (spec 13 R3): one failing handler must not abort
                # delivery to the others — mirrors a real broker's independent deliveries.
                try:
                    cb(topic, payload)
                except Exception as exc:  # noqa: BLE001 — deliberately broad
                    print(f"[inproc_bus] subscriber error on {topic}: "
                          f"{type(exc).__name__}: {exc}", file=sys.stderr)

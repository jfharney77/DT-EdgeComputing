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

    def publish(self, topic: str, payload: dict, qos: int = 0, retain: bool = False) -> None:
        self.count += 1
        if retain:
            self.retained[topic] = payload
        parts = topic.split("/")
        for filt, cb in list(self._subs):
            if _matches(filt, parts):
                cb(topic, payload)

"""Rule-based triage classifier (Phase 2 — spec 02, "rules first").

This is the deterministic stand-in for the SLM. It produces the *same* JSON verdict
schema the SLM will later produce, so Phase 3 can swap the model in behind the same
interface. Pure stdlib.
"""
from __future__ import annotations

from statistics import mean
from typing import Dict, Iterable, List

STATE_ORDER = {"NORMAL": 0, "WATCH": 1, "ANOMALY": 2}


def compute_trends(window: List[dict], sensor_names: Iterable[str]) -> Dict[str, str]:
    """Per-sensor trend over the window: rising / falling / stable."""
    trends: Dict[str, str] = {}
    n = len(window)
    if n < 4:
        return {s: "stable" for s in sensor_names}
    k = max(1, n // 3)
    for s in sensor_names:
        head = [w[s] for w in window[:k] if s in w]
        tail = [w[s] for w in window[-k:] if s in w]
        if not head or not tail:      # sensor absent from the window (spec 16 R5): no trend
            trends[s] = "stable"
            continue
        first = mean(head)
        last = mean(tail)
        eps = max(0.01, 0.02 * abs(first))
        d = last - first
        trends[s] = "rising" if d > eps else "falling" if d < -eps else "stable"
    return trends


def sensor_state(value: float, direction: str, warn: float, alarm: float) -> str:
    if direction == "high":
        if value >= alarm:
            return "ANOMALY"
        if value >= warn:
            return "WATCH"
    else:  # "low" — bad when the value drops
        if value <= alarm:
            return "ANOMALY"
        if value <= warn:
            return "WATCH"
    return "NORMAL"


def classify(latest: dict, trends: Dict[str, str], rules: dict,
             cause_map: dict) -> dict:
    """Return {state, confidence, summary, suspected_cause, recommend_escalate}."""
    flagged = []  # (sensor, state, value, direction, alarm)
    worst = "NORMAL"
    for s, r in rules.items():
        v = latest.get(s)
        if v is None:
            continue
        st = sensor_state(v, r["direction"], r["warn"], r["alarm"])
        if STATE_ORDER[st] > 0:
            flagged.append((s, st, v, r["direction"], r["alarm"]))
        if STATE_ORDER[st] > STATE_ORDER[worst]:
            worst = st

    if worst == "NORMAL":
        return {
            "state": "NORMAL",
            "confidence": 0.9,
            "summary": "all sensors within normal range",
            "suspected_cause": None,
            "recommend_escalate": False,
        }

    # Pick the most severe flagged sensor (largest relative margin past its alarm).
    def margin(item) -> float:
        _s, _st, v, direction, alarm = item
        if alarm == 0:
            return 0.0
        return (v - alarm) / abs(alarm) if direction == "high" else (alarm - v) / abs(alarm)

    flagged.sort(key=lambda it: (STATE_ORDER[it[1]], margin(it)), reverse=True)
    worst_sensor = flagged[0][0]

    anom = [f for f in flagged if f[1] == "ANOMALY"]
    if worst == "WATCH":
        confidence = 0.5
        recommend_escalate = False
    else:  # ANOMALY
        confidence = 0.55 + 0.1 * (len(anom) - 1) + min(0.2, max(0.0, margin(flagged[0])) * 0.2)
        confidence = round(min(0.9, confidence), 2)
        recommend_escalate = True  # rules defer hard cases to the central LLM

    parts = []
    for s, st, v, _d, _a in flagged[:3]:
        parts.append(f"{s} {st.lower()} ({v:.2f}, {trends.get(s, 'stable')})")
    summary = "; ".join(parts)

    suspected = cause_map.get(worst_sensor, f"abnormal {worst_sensor}")
    return {
        "state": worst,
        "confidence": confidence,
        "summary": summary,
        "suspected_cause": suspected,
        "recommend_escalate": recommend_escalate,
    }

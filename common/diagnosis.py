"""The one central-diagnosis schema (spec 12, R1).

The central node's output is a *different* shape from the edge verdict, so it gets its own
module. Defined once here; `central/llm.py` (rule + LLM backends) validates against it.
"""
from __future__ import annotations

import json

SCHEMA_VERSION = 1
VALID_SCOPES = ("single_machine", "line_wide")
VALID_SEVERITY = ("low", "medium", "high")
KEYS = ("root_cause", "confidence", "scope", "correlated_devices", "recommended_action",
        "severity", "threshold_updates", "explanation")


def coerce(raw: str | dict | None, default_devices: list[str]) -> dict | None:
    """Parse + validate + normalize a diagnosis. ``None`` if the scope is missing/invalid.

    ``default_devices`` fills ``correlated_devices`` when the model omits it.
    """
    d = raw
    if isinstance(raw, str):
        try:
            d = json.loads(raw)
        except (ValueError, TypeError):
            return None
    if not isinstance(d, dict) or d.get("scope") not in VALID_SCOPES:
        return None
    try:
        conf = round(max(0.0, min(1.0, float(d.get("confidence", 0.6)))), 2)
    except (TypeError, ValueError):
        conf = 0.6
    updates = d.get("threshold_updates")
    sev = d.get("severity")
    return {
        "root_cause": str(d.get("root_cause") or "unspecified")[:300],
        "confidence": conf,
        "scope": d["scope"],
        "correlated_devices": d.get("correlated_devices") or default_devices,
        "recommended_action": str(d.get("recommended_action") or "")[:500],
        "severity": sev if sev in VALID_SEVERITY else "medium",
        "threshold_updates": updates if isinstance(updates, dict) else {},
        "explanation": str(d.get("explanation") or "")[:600],
    }

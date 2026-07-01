"""The one edge-verdict schema (spec 12, R1).

Every backend — the rule classifier (`edge/rules.py`), the SLM (`edge/slm.py`), and the
fine-tuning label exporter (`finetune/export_dataset.py`) — produces and validates this exact
shape. Defining it here once means the schema can't silently drift across those copies.
"""
from __future__ import annotations

import json

SCHEMA_VERSION = 1
VALID_STATES = ("NORMAL", "WATCH", "ANOMALY")
KEYS = ("state", "confidence", "summary", "suspected_cause", "recommend_escalate")


def normal(confidence: float = 0.9,
           summary: str = "all sensors within normal range") -> dict:
    """The canonical NORMAL verdict."""
    return {"state": "NORMAL", "confidence": confidence, "summary": summary,
            "suspected_cause": None, "recommend_escalate": False}


def is_valid(v: object) -> bool:
    return isinstance(v, dict) and v.get("state") in VALID_STATES


def normalize(v: dict) -> dict:
    """Coerce a dict into a clean, in-range verdict (assumes state is already valid)."""
    try:
        conf = float(v.get("confidence", 0.0))
    except (TypeError, ValueError):
        conf = 0.0
    return {
        "state": v["state"],
        "confidence": round(max(0.0, min(1.0, conf)), 2),
        "summary": str(v.get("summary") or "")[:200],
        "suspected_cause": v.get("suspected_cause") or None,
        "recommend_escalate": bool(v.get("recommend_escalate", v["state"] == "ANOMALY")),
    }


def coerce(raw: str | dict | None) -> dict | None:
    """Parse (if a JSON string) + validate + normalize. ``None`` if not a valid verdict."""
    v = raw
    if isinstance(raw, str):
        try:
            v = json.loads(raw)
        except (ValueError, TypeError):
            return None
    if not is_valid(v):
        return None
    return normalize(v)

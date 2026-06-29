"""Topic derivation from a configurable root (spec 04).

All topics live under a single `{root}` (e.g. `factory` or `home`) so each
deployment is isolated. Telemetry can be overridden explicitly because the Phase-1
sim configs use non-uniform telemetry segments (e.g. `factory/pump/telemetry`).
"""
from __future__ import annotations


def topics_for(cfg: dict) -> dict:
    root = cfg["root"]
    dev = cfg["device_id"]
    machine = cfg["machine"]
    return {
        "telemetry": cfg.get("telemetry_topic") or f"{root}/{machine}/telemetry",
        "status": f"{root}/{dev}/status",
        "escalation": f"{root}/escalation",
        "control": f"{root}/control/{dev}",
        "peer": f"{root}/peer/alert",
    }


def control_for(root: str, device_id: str) -> str:
    """Per-device control topic the central node pushes to (matches the edge's
    `topics_for(cfg)['control']`)."""
    return f"{root}/control/{device_id}"


def diagnosis_for(root: str) -> str:
    """Topic the central node records each diagnosis on (for the twin/dashboard)."""
    return f"{root}/central/diagnosis"


def telemetry_wildcard(root: str) -> str:
    """All telemetry under a root, for the central node's context subscription."""
    return f"{root}/+/telemetry"


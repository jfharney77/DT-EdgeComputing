"""Topic derivation from a configurable root (spec 04).

All topics live under a single `{root}` (e.g. `factory` or `home`) so each
deployment is isolated. Telemetry can be overridden explicitly because the Phase-1
sim configs use non-uniform telemetry segments (e.g. `factory/pump/telemetry`).
"""
from __future__ import annotations

# Bus message envelope version (spec 14 R5). Bump the major when a payload shape changes
# incompatibly; consumers flag an unknown major rather than mis-parsing silently.
MESSAGE_SCHEMA_VERSION = 1


def schema_ok(payload: dict, logger=None) -> bool:
    """True if the payload's major schema version is understood. Absent ⇒ assume current;
    unknown or malformed ⇒ warn and return False (never raise) so handlers can drop the
    message instead of mis-parsing it (spec 16 R6)."""
    raw = payload.get("schema_version", MESSAGE_SCHEMA_VERSION)
    try:
        ver = int(raw)
    except (TypeError, ValueError):
        if logger is not None:
            logger.warning("malformed schema_version %r — dropping", raw)
        return False
    if ver != MESSAGE_SCHEMA_VERSION and logger is not None:
        logger.warning("message schema_version %s != %s (expected)", ver, MESSAGE_SCHEMA_VERSION)
    return ver == MESSAGE_SCHEMA_VERSION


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
        "degraded": f"{root}/{dev}/degraded",
    }


def degraded_for(root: str, device_id: str) -> str:
    """Where an edge announces that its model tier is out (improvement spec #2). Retained,
    so a dashboard that connects later still learns the device is on rules."""
    return f"{root}/{device_id}/degraded"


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


def status_for(root: str, device_id: str) -> str:
    return f"{root}/{device_id}/status"


def offline_payload(device_id: str, machine: str | None = None, note: str = "") -> dict:
    """Retained OFFLINE status (spec 16 R3): set as every client's MQTT Last Will and
    published on clean shutdown, so a dead node is visibly offline instead of frozen at
    its last healthy status.

    Built through the ``EdgeStatus`` contract (improvement #3). Imported lazily because
    ``common.messages`` imports this module for the envelope version.
    """
    from common.messages import EdgeStatus

    return EdgeStatus(device_id=device_id, machine=machine, state="OFFLINE",
                      note=note or "connection lost").to_payload()


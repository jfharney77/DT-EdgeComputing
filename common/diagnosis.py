"""The one central-diagnosis schema (spec 12, R1) + the actuation envelope (spec 16, R2).

The central node's output is a *different* shape from the edge verdict, so it gets its own
module. Defined once here; `central/llm.py` (rule + LLM backends) validates against it.

`validate_updates` is the safety net on the one path where a language model actuates the
system: every threshold update must target a device that actually escalated, name a sensor
that device reported, be numeric, and stay inside the push envelope relative to the
device's **configured baseline** — a hallucinated `{"vibration": 0}` is dropped (and
counted), never published.
"""
from __future__ import annotations

import json
import math

from common import obs

_LOG = obs.get_logger("central.diagnosis")

SCHEMA_VERSION = 1
# Push envelope (spec 16 R1/R2): a pushed alarm may tighten at most this far past the
# configured baseline (never loosen past it). direction=high ⇒ [floor·base, base];
# direction=low ⇒ [base, base/floor].
PUSH_FLOOR = 0.7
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


# ------------------------------------------------------------ actuation envelope (R2)
def in_envelope(value: float, baseline: float, direction: str,
                floor: float = PUSH_FLOOR) -> bool:
    """Is a pushed alarm inside the allowed band around the configured baseline?"""
    if not baseline:
        return False
    if direction == "low":
        return baseline <= value <= baseline / floor
    return baseline * floor <= value <= baseline


def validate_updates(updates: dict | None, escalation: dict,
                     correlated: list | None = None,
                     floor: float = PUSH_FLOOR) -> dict:
    """Filter a diagnosis's ``threshold_updates`` down to what may safely actuate.

    Kept: numeric values for a sensor listed in the target device's own escalation
    ``baseline_thresholds``, inside the push envelope — plus explicit ``None`` (= revert
    this sensor's override). Everything else is dropped with a WARNING and counted in
    ``central_updates_rejected_total``. Both the rule and LLM diagnosers pass through
    here, and the edge independently re-checks (defense in depth, spec 16 R2).
    """
    baselines = {}   # device_id -> its escalation's baseline_thresholds
    for esc in [escalation, *(correlated or [])]:
        dev = esc.get("device_id")
        if dev:
            baselines[dev] = esc.get("baseline_thresholds") or {}

    valid: dict = {}
    for dev, sensor_updates in (updates or {}).items():
        if dev not in baselines or not isinstance(sensor_updates, dict):
            _reject(f"device {dev!r} did not escalate (or updates not a mapping)")
            continue
        keep = {}
        for s, v in sensor_updates.items():
            base = baselines[dev].get(s)
            if base is None:
                _reject(f"{dev}: sensor {s!r} not in its escalation baselines")
                continue
            if v is None:                        # explicit revert — always allowed
                keep[s] = None
                continue
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                _reject(f"{dev}/{s}: non-numeric value {v!r}")
                continue
            if not in_envelope(float(v), float(base.get("alarm", 0.0)),
                               base.get("direction", "high"), floor):
                _reject(f"{dev}/{s}: {v} outside push envelope of baseline "
                        f"{base.get('alarm')} ({base.get('direction', 'high')})")
                continue
            keep[s] = round(float(v), 2)
        if keep:
            valid[dev] = keep
    return valid


def _reject(why: str) -> None:
    obs.metrics.incr("central_updates_rejected_total")
    _LOG.warning("rejected threshold update: %s", why)

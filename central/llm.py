"""Central-node diagnoser (Phase 4 — spec 03).

Turns one (or several correlated) edge escalation(s) into a single diagnosis with the
spec-03 JSON schema. Two backends behind one ``diagnose(escalation, correlated,
relationships) -> diagnosis`` interface:

  * ``rule_diagnose`` — deterministic, dependency-free. Correlates by shared subsystem,
    derives severity, and proposes a tightened threshold for the implicated sensor. Used
    as the default and as the validated fallback.
  * ``make_llm_diagnoser`` — the large Ollama model (e.g. llama3.1:8b) over the same
    stdlib HTTP path as the edge SLM, forced to JSON, validated, retried once, falling
    back to ``rule_diagnose`` if it misbehaves.

Mirrors the edge's rules↔SLM design (edge/slm.py) so the central node is testable with no
broker and no model.
"""
from __future__ import annotations

import json
from typing import Callable, List

from common import diagnosis, obs, ollama

_LOG = obs.get_logger("central.llm")

_CORRECTIVE = ("Your previous reply was not a valid JSON object for the required schema. "
               "Return ONLY the JSON diagnosis object now, no prose.")


# ------------------------------------------------------------------ relationships
def _relationship_groups(relationships: dict) -> List[set]:
    """Normalize the config's machine_relationships into a list of machine-name sets.

    Accepts both the factory form ``{shared_coolant_loop: [cnc_mill, hydraulic_pump]}``
    and the smart-home form ``{shared_supply: {devices: [hvac, ev_charger], ...}}``.
    """
    groups = []
    for v in (relationships or {}).values():
        members = v.get("devices") if isinstance(v, dict) else v
        if members:
            groups.append(set(members))
    return groups


def _shared_subsystem(machines: List[str], relationships: dict) -> set | None:
    distinct = set(machines)
    if len(distinct) < 2:
        return None
    for g in _relationship_groups(relationships):
        if len(distinct & g) >= 2:
            return distinct & g
    return None


# --------------------------------------------------------------- deterministic path
def rule_diagnose(escalation: dict, correlated: List[dict], relationships: dict,
                  tighten: float = 0.9) -> dict:
    dev = escalation["device_id"]
    machine = escalation["machine"]
    triage = escalation.get("triage", {})
    cause = triage.get("suspected_cause") or triage.get("summary") or "unspecified anomaly"
    conf = float(triage.get("confidence", 0.6) or 0.6)

    devices = [dev] + [c["device_id"] for c in correlated]
    machines = [machine] + [c["machine"] for c in correlated]
    shared = _shared_subsystem(machines, relationships)
    line_wide = shared is not None
    scope = "line_wide" if line_wide else "single_machine"

    if line_wide or conf >= 0.8:
        severity = "high"
    elif triage.get("state") == "ANOMALY":
        severity = "medium"
    else:
        severity = "low"

    # Propose a tightened alarm for the implicated sensor so the edge trips earlier.
    # Tighten relative to the CONFIGURED baseline, never the effective (possibly already
    # pushed) alarm — that was a 0.9ⁿ ratchet (spec 16 R1) — and clamp to the push floor.
    updates: dict = {}
    impl = escalation.get("implicated") or {}
    s = impl.get("sensor")
    base = (escalation.get("baseline_thresholds") or {}).get(s) or {}
    alarm = base.get("alarm", impl.get("alarm"))          # fall back for old-shape escalations
    direction = base.get("direction", impl.get("direction", "high"))
    if s and alarm is not None:
        floor = max(tighten, diagnosis.PUSH_FLOOR)        # one bounded step, never past floor
        new = alarm * floor if direction == "high" else alarm / floor
        updates[dev] = {s: round(new, 2)}

    if line_wide:
        root_cause = f"shared-subsystem fault across {', '.join(sorted(shared))} ({cause})"
        action = (f"Inspect the subsystem linking {', '.join(sorted(shared))}; "
                  f"correlated escalations suggest a common root: {cause}.")
        ts = [escalation.get("ts")] + [c.get("ts") for c in correlated]
        explanation = (f"Escalations from {', '.join(sorted(set(devices)))} arrived within "
                       f"the correlation window ({'; '.join(t for t in ts if t)}) and the "
                       f"machines share a subsystem, so this reads as one line-wide cause.")
    else:
        root_cause = cause
        action = f"Inspect {machine}: {cause}."
        explanation = (f"Only {dev} escalated ({triage.get('state','?')}, "
                       f"conf {conf}); no correlated escalation from another machine, so "
                       f"this is scoped to the single machine.")

    return {
        "root_cause": root_cause,
        "confidence": round(min(1.0, conf + (0.1 if line_wide else 0.0)), 2),
        "scope": scope,
        "correlated_devices": sorted(set(devices)),
        "recommended_action": action,
        "severity": severity,
        "threshold_updates": updates,
        "explanation": explanation,
    }


# --------------------------------------------------------------------- llm path
def _system_prompt(cfg: dict) -> str:
    if cfg.get("root") == "home":
        role = ("You are the Home Energy Hub reasoning over multiple appliances. You see "
                "escalations and recent telemetry snapshots, the shared electrical supply, "
                "the main-breaker limit, and the current tariff.")
    else:
        role = ("You are the plant supervisor reasoning over multiple machines. You see "
                "escalations and recent telemetry snapshots.")
    return (
        role + "\n"
        "Correlate the escalation(s) and respond with ONLY a JSON object, exactly:\n"
        '{"root_cause": str, "confidence": 0.0-1.0, "scope": "single_machine|line_wide", '
        '"correlated_devices": [str], "recommended_action": str, '
        '"severity": "low|medium|high", '
        '"threshold_updates": {"<device_id>": {"<sensor>": number}}, '
        '"explanation": str}\n'
        "Use scope=line_wide ONLY when escalations from more than one machine line up in "
        "time AND those machines share a subsystem; otherwise single_machine. "
        "To make a device trip earlier, put a tightened threshold in threshold_updates "
        "keyed by device id; use {} if none. Reference the timing in the explanation."
    )


def _user_prompt(escalation: dict, correlated: List[dict], relationships: dict) -> str:
    payload = {
        "triggering_escalation": escalation,
        "correlated_escalations": correlated,
        "machine_relationships": relationships,
    }
    return ("Diagnose the following. Return the JSON verdict now.\n"
            + json.dumps(payload, indent=2, default=str))


def _default_devices(escalation: dict, correlated: List[dict]) -> list[str]:
    return sorted({escalation["device_id"], *(c["device_id"] for c in correlated)})


def make_llm_diagnoser(cfg: dict) -> Callable:
    host = cfg.get("ollama_host") or ollama.default_host()
    model = cfg.get("model", "llama3.1:8b")
    timeout = cfg.get("llm_timeout_s", 60)
    system = _system_prompt(cfg)

    def diagnose(escalation: dict, correlated: List[dict], relationships: dict) -> dict:
        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": _user_prompt(escalation, correlated, relationships)}]
        obs.metrics.incr("central_diagnose_total")
        result = None
        raw = ""
        # One call + one corrective retry on invalid JSON (never an identical resend at
        # temperature 0, spec 16 R6); transport errors fall straight back to the rules.
        call_messages = messages
        for corrective in (None, _CORRECTIVE):
            if corrective is not None:
                call_messages = messages + [{"role": "assistant", "content": raw},
                                            {"role": "user", "content": corrective}]
            try:
                raw = ollama.chat(host, model, call_messages, timeout)
            except ollama.CALL_ERRORS as exc:
                _LOG.warning("LLM call failed (%s: %s) — falling back to rule_diagnose",
                             type(exc).__name__, exc)
                break
            result = diagnosis.coerce(raw, _default_devices(escalation, correlated))
            if result is not None:
                break
        if result is None:  # the deterministic engine is the safety net
            obs.metrics.incr("central_model_fallback_total")
            result = rule_diagnose(escalation, correlated, relationships)
        return result

    return diagnose


__all__ = ["rule_diagnose", "make_llm_diagnoser"]

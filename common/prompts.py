"""Shared edge-agent prompt rendering (spec 12, R4).

The system prompt and window rendering the edge SLM sends at inference (`edge/slm.py`) and
the dataset exporter uses for training labels (`finetune/export_dataset.py`) must be *identical*
so train == inference. They live here so both provably share one renderer. Pure stdlib.
"""
from __future__ import annotations

from typing import Dict


def edge_system_prompt(cfg: dict) -> str:
    machine = cfg["machine"]
    if cfg.get("root") == "home":
        role = (f"You are an on-device controller for a {machine}; triage its health and "
                f"manage its energy use within the limits you are given. You only have "
                f"this appliance's data.")
    else:
        role = (f"You are an on-device maintenance triage agent for a {machine}. You only "
                f"have this machine's data.")
    return (
        role + "\n"
        "Decide the operating state from the current sensor values, their short-term "
        "trends, and the active alarm thresholds provided. Respond with ONLY a JSON "
        "object, no prose, exactly this schema:\n"
        '{"state": "NORMAL|WATCH|ANOMALY", "confidence": 0.0-1.0, '
        '"summary": "one short sentence", "suspected_cause": "string or null", '
        '"recommend_escalate": true|false}\n'
        "Use ANOMALY when a sensor is at/over its alarm threshold (or at/under it for a "
        "'low' direction sensor), WATCH when it is past the warn level, else NORMAL. "
        "Set recommend_escalate=true for any ANOMALY you cannot confidently resolve "
        "locally."
    )


def render_window(latest: dict, trends: Dict[str, str], rules_eff: dict,
                  cause_map: dict) -> str:
    """Compact, model-friendly rendering of the current window (spec 02)."""
    lines = ["Current readings (value, trend, warn, alarm, direction):"]
    for s, r in rules_eff.items():
        v = latest.get(s)
        if v is None:
            continue
        lines.append(
            f"- {s}: {v:.2f}, {trends.get(s, 'stable')}, "
            f"warn={r['warn']}, alarm={r['alarm']}, direction={r['direction']}"
        )
    lines.append("If every sensor is below its warn level, the state is NORMAL — do not "
                 "infer a fault. Only name a suspected_cause when a sensor is past warn; "
                 "reference (sensor→likely cause): "
                 + ("; ".join(f"{k}→{v}" for k, v in cause_map.items()) or "n/a") + ".")
    lines.append("Return the JSON verdict now.")
    return "\n".join(lines)

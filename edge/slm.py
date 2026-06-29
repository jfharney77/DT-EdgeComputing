"""Ollama SLM triage classifier (Phase 3 — spec 02, "add the SLM to the edge").

Drop-in replacement for ``edge.rules.classify`` with the *same* verdict schema, so
the edge agent swaps backends without any change to its decision logic. The SLM is
called over Ollama's HTTP API using **stdlib urllib only** (no `ollama` package, no
heavy deps — same ethos as the rest of the core).

Robustness per spec 02: force JSON output, validate the schema, retry once, and fall
back to the rule classifier (`edge.rules`) if the model still misbehaves. The rule
engine is therefore never removed — it is the safety net.

Optionally, each triage call also exports the *exact* messages it sent the model as a
Context Visualizer ``state.json`` (spec 10), so you can watch each edge SLM's context
window live in the context_window app.
"""
from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.request
from typing import Callable, Dict, Iterable

from edge import rules

# Base-model -> context window (tokens), mirroring context_window/cv_export.py so the
# Visualizer bar is sized correctly. Keyed by the model name with the tag stripped.
CONTEXT_WINDOWS: Dict[str, int] = {
    "llama3.2": 131_072,
    "llama3.1": 131_072,
    "llama3": 8_192,
    "qwen2.5": 32_768,
    "qwen2.5max": 32_768,
    "qwen2.5-coder": 32_768,
    "mistral": 32_768,
    "phi3": 131_072,
    "phi3.5": 131_072,
    "gemma2": 8_192,
    "gemma3": 131_072,
    "glm-4.7-flash": 131_072,
    "gpt-oss": 131_072,
}
DEFAULT_CONTEXT_WINDOW = 8_192

VERDICT_KEYS = {"state", "confidence", "summary", "suspected_cause", "recommend_escalate"}
VALID_STATES = {"NORMAL", "WATCH", "ANOMALY"}


# --------------------------------------------------------------------- host / model
def default_ollama_host() -> str:
    """Resolve the Ollama base URL: env → WSL gateway (Windows host) → localhost.

    On WSL2, Ollama typically runs on the Windows host, reachable at the WSL gateway
    IP, not ``localhost``. We autodetect it from the default route (see the
    ``ollama-wsl`` skill) so the common case needs no config.
    """
    env = os.environ.get("OLLAMA_HOST")
    if env:
        return env if env.startswith("http") else f"http://{env}"
    try:  # WSL gateway == Windows host IP
        out = subprocess.run(
            ["ip", "route", "show", "default"], capture_output=True, text=True, timeout=2
        ).stdout.split()
        if "via" in out:
            gw = out[out.index("via") + 1]
            return f"http://{gw}:11434"
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return "http://localhost:11434"


def context_window_for(model: str) -> int:
    base = model.split(":", 1)[0]
    return CONTEXT_WINDOWS.get(base, DEFAULT_CONTEXT_WINDOW)


def list_models(host: str | None = None, timeout: float = 3.0) -> list[str]:
    """Return the model names available in the target Ollama install (`/api/tags`).

    Used by the dashboard (spec 09). Returns [] if Ollama is unreachable.
    """
    host = host or default_ollama_host()
    try:
        with urllib.request.urlopen(f"{host}/api/tags", timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return sorted(m["name"] for m in data.get("models", []))
    except (urllib.error.URLError, OSError, ValueError, KeyError):
        return []


# --------------------------------------------------------------------- prompt build
def _system_prompt(cfg: dict) -> str:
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


def _render_window(latest: dict, trends: Dict[str, str], rules_eff: dict,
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


# ---------------------------------------------------------------------- ollama call
def _call_ollama(host: str, model: str, messages: list[dict], timeout: float) -> str:
    body = json.dumps({
        "model": model,
        "messages": messages,
        "format": "json",          # force strict JSON
        "stream": False,
        "options": {"temperature": 0},
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{host}/api/chat", data=body, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["message"]["content"]


def _coerce_verdict(raw: str) -> dict | None:
    """Parse + validate the model's JSON against the verdict schema. None if invalid."""
    try:
        v = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(v, dict) or v.get("state") not in VALID_STATES:
        return None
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


# ------------------------------------------------------------------ factory builder
def make_slm_classifier(cfg: dict, cv_writer: Callable | None = None) -> Callable:
    """Build a ``classify(latest, trends, rules_eff, cause_map) -> verdict`` callable
    backed by an Ollama SLM, with the rule classifier as the validated fallback.

    ``cv_writer(messages, model, window)`` — optional Context Visualizer hook (spec 10);
    called with the exact messages sent to the model so its context window can be watched.
    """
    host = cfg.get("ollama_host") or default_ollama_host()
    model = cfg.get("model", "llama3.2")
    timeout = cfg.get("slm_timeout_s", 30)
    system = _system_prompt(cfg)
    window_tokens = context_window_for(model)

    def classify(latest: dict, trends: Dict[str, str], rules_eff: dict,
                 cause_map: dict) -> dict:
        user = _render_window(latest, trends, rules_eff, cause_map)
        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": user}]

        verdict = None
        assistant = ""
        for _ in range(2):  # one call + one retry
            try:
                assistant = _call_ollama(host, model, messages, timeout)
            except (urllib.error.URLError, OSError, KeyError, ValueError):
                break  # unreachable / bad response → fall back to rules
            verdict = _coerce_verdict(assistant)
            if verdict is not None:
                break

        if verdict is None:  # fallback: deterministic rule engine never goes away
            verdict = rules.classify(latest, trends, rules_eff, cause_map)
            assistant = json.dumps(verdict)

        if cv_writer is not None:
            try:
                cv_writer(messages + [{"role": "assistant", "content": assistant}],
                          model, window_tokens)
            except Exception:  # cv-export must never break triage
                pass
        return verdict

    return classify


def make_cv_writer(cfg: dict, out_dir: str | None = None) -> Callable:
    """Build a Context Visualizer writer that overwrites ``{out_dir}/{device_id}.json``
    with the latest triage's messages (spec 10). Each triage is a stateless call, so
    that file *is* the model's context window for the most recent cycle.
    """
    from common import cv_export  # local import keeps the core import-light

    cw = cfg.get("context_window") or {}
    out_dir = out_dir or cw.get("out_dir") or "twin/cv_states"
    path = os.path.join(out_dir, f"{cfg.get('device_id', 'edge')}.json")

    def writer(messages: list, model: str, window: int) -> None:
        cv_export.export_state(messages, path, model=model,
                               context_window_tokens=window, tools=[])

    return writer


def build_classifier(cfg: dict, backend: str | None = None,
                     cv_export: bool = False) -> Callable | None:
    """Return a classify callable for the edge agent, or ``None`` to use the default
    rule classifier. Honours ``cfg['triage_backend']`` unless ``backend`` overrides it.
    """
    backend = backend or cfg.get("triage_backend", "rules")
    if backend != "slm":
        return None
    cw_enabled = cv_export or bool((cfg.get("context_window") or {}).get("enabled"))
    writer = make_cv_writer(cfg) if cw_enabled else None
    return make_slm_classifier(cfg, writer)

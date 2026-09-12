"""Ollama SLM triage classifier (Phase 3 — spec 02, "add the SLM to the edge").

Drop-in replacement for ``edge.rules.classify`` with the *same* verdict schema, so the edge
agent swaps backends without any change to its decision logic. The HTTP call, verdict schema,
and prompt rendering now come from the shared core (spec 12): ``common.ollama`` /
``common.verdict`` / ``common.prompts``.

Robustness per spec 02: force JSON output, validate the schema, retry once, and fall back to
the rule classifier (`edge.rules`) if the model still misbehaves — the rule engine is never
removed. Optionally exports each triage's exact messages as a Context Visualizer ``state.json``
(spec 10).
"""
from __future__ import annotations

import json
import os
import time
from typing import Callable, Dict

from common import obs, ollama, prompts, verdict
from edge import rules

_LOG = obs.get_logger("edge.slm")

_CORRECTIVE = ("Your previous reply was not a valid JSON object for the required schema. "
               "Return ONLY the JSON verdict object now, no prose.")


# ------------------------------------------------------------------ factory builder
def make_slm_classifier(cfg: dict, cv_writer: Callable | None = None) -> Callable:
    """Build a ``classify(latest, trends, rules_eff, cause_map) -> verdict`` callable backed
    by an Ollama SLM, with the rule classifier as the validated fallback.

    ``cv_writer(messages, model, window)`` — optional Context Visualizer hook (spec 10).
    """
    host = cfg.get("ollama_host") or ollama.default_host()
    model = cfg.get("model", "llama3.2")
    timeout = cfg.get("slm_timeout_s", 30)
    system = prompts.edge_system_prompt(cfg)
    window_tokens = ollama.context_window_for(model)

    def classify(latest: dict, trends: Dict[str, str], rules_eff: dict,
                 cause_map: dict) -> dict:
        user = prompts.render_window(latest, trends, rules_eff, cause_map)
        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": user}]

        obs.metrics.incr("edge_triage_total")
        result = None
        assistant = ""
        # One call; if the reply is invalid JSON, retry once WITH a corrective turn —
        # resending identical messages at temperature 0 would just repeat the same bad
        # output (spec 16 R6). Transport errors go straight to the rule fallback.
        call_messages = messages
        for corrective in (None, _CORRECTIVE):
            if corrective is not None:
                call_messages = messages + [{"role": "assistant", "content": assistant},
                                            {"role": "user", "content": corrective}]
            try:
                t0 = time.perf_counter()
                assistant = ollama.chat(host, model, call_messages, timeout)
                obs.metrics.observe("edge_slm_latency", time.perf_counter() - t0)
            except ollama.CALL_ERRORS as exc:
                _LOG.warning("SLM call failed (%s: %s) — will fall back to rules",
                             type(exc).__name__, exc)
                break  # unreachable / bad response → fall back to rules
            result = verdict.coerce(assistant)
            if result is not None:
                break

        if result is None:  # fallback: deterministic rule engine never goes away
            obs.metrics.incr("edge_model_fallback_total")   # surfaced, not swallowed (R6)
            result = rules.classify(latest, trends, rules_eff, cause_map)
            assistant = json.dumps(result)

        if cv_writer is not None:
            try:
                cv_writer(messages + [{"role": "assistant", "content": assistant}],
                          model, window_tokens)
            except Exception:  # cv-export must never break triage
                pass
        return result

    return classify


def make_cv_writer(cfg: dict, out_dir: str | None = None) -> Callable:
    """Build a Context Visualizer writer that overwrites ``{out_dir}/{device_id}.json`` with
    the latest triage's messages (spec 10)."""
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
    """Return a classify callable for the edge agent, or ``None`` to use the default rule
    classifier. Honours ``cfg['triage_backend']`` unless ``backend`` overrides it."""
    backend = backend or cfg.get("triage_backend", "rules")
    if backend != "slm":
        return None
    cw_enabled = cv_export or bool((cfg.get("context_window") or {}).get("enabled"))
    writer = make_cv_writer(cfg) if cw_enabled else None
    return make_slm_classifier(cfg, writer)

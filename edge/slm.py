"""Ollama SLM triage classifier (Phase 3 — spec 02, "add the SLM to the edge").

Drop-in replacement for ``edge.rules.classify`` with the *same* verdict schema, so the edge
agent swaps backends without any change to its decision logic. The HTTP call, verdict schema,
and prompt rendering now come from the shared core (spec 12): ``common.ollama`` /
``common.verdict`` / ``common.prompts``.

Robustness per spec 02: force JSON output, validate the schema, retry once, and fall back to
the rule classifier (`edge.rules`) if the model still misbehaves — the rule engine is never
removed. Optionally exports each triage's exact messages as a Context Visualizer ``state.json``
(spec 10).

**Fail-safe (improvement spec 2026-09-11 #2).** A model call sits on the hot path of a
control loop, so it gets a hard per-call deadline (``slm.timeout_s``, default 8) and a
``SlmBreaker``: after N consecutive deadline misses / unreachable calls the classifier stops
calling Ollama entirely and serves the rule agent, announces itself DEGRADED on
``{root}/{device}/degraded``, and re-probes the model every ``slm.retry_after_s`` (60 s).
One good probe closes the breaker — no process restart.
"""
from __future__ import annotations

import json
import os
import time
from typing import Callable, Dict

from common import obs, ollama, prompts, verdict
from edge import rules

_LOG = obs.get_logger("edge.slm")

DEFAULT_TIMEOUT_S = 8.0      # per-call deadline: a control loop cannot wait on a cold load
DEFAULT_FAILURE_THRESHOLD = 3  # consecutive bad calls before we stop asking
DEFAULT_RETRY_AFTER_S = 60.0   # how often a tripped breaker re-probes the model

_CORRECTIVE = ("Your previous reply was not a valid JSON object for the required schema. "
               "Return ONLY the JSON verdict object now, no prose.")


class SlmBreaker:
    """Circuit breaker around the edge SLM (improvement #2).

    ``N`` consecutive deadline misses / unreachable calls open the circuit: ``allow()`` then
    returns False (so triage runs on rules with no model latency at all) until
    ``retry_after_s`` has passed, at which point exactly one probe call is allowed through.
    A probe that produces a usable verdict closes the circuit again.

    Transport-agnostic on purpose — it records state and hands transitions to the agent,
    which owns publishing. Clock is injected so the harnesses can drive it on virtual time.
    """

    def __init__(self, timeout_s: float = DEFAULT_TIMEOUT_S,
                 failure_threshold: int = DEFAULT_FAILURE_THRESHOLD,
                 retry_after_s: float = DEFAULT_RETRY_AFTER_S,
                 clock: Callable[[], float] = time.monotonic):
        self.timeout_s = float(timeout_s)
        self.failure_threshold = max(1, int(failure_threshold))
        self.retry_after_s = float(retry_after_s)
        self.clock = clock
        self.consecutive_failures = 0
        self.degraded = False
        self.reason = ""
        self._next_probe = 0.0
        self.transitions: list[dict] = []   # drained by the agent to publish degraded notices

    def allow(self) -> bool:
        """True if this triage may call the model. Open circuit ⇒ only one probe per window."""
        if not self.degraded:
            return True
        if self.clock() < self._next_probe:
            return False
        self._next_probe = self.clock() + self.retry_after_s   # one probe, then wait again
        _LOG.info("SLM breaker: probing the model again after %.0fs", self.retry_after_s)
        return True

    def on_success(self) -> None:
        self.consecutive_failures = 0
        if self.degraded:
            self.degraded = False
            self.reason = ""
            _LOG.info("SLM breaker CLOSED — model answering again, leaving rules mode")
            obs.metrics.incr("edge_slm_breaker_closed_total")
            self._note(False, "model answering again")

    def on_failure(self, reason: str) -> None:
        self.consecutive_failures += 1
        obs.metrics.incr("edge_slm_call_failures_total")
        if self.degraded or self.consecutive_failures < self.failure_threshold:
            return
        self.degraded = True
        self.reason = reason
        self._next_probe = self.clock() + self.retry_after_s
        _LOG.warning("SLM breaker OPEN after %d consecutive failures (%s) — "
                     "serving the rule agent, re-probing in %.0fs",
                     self.consecutive_failures, reason, self.retry_after_s)
        obs.metrics.incr("edge_slm_breaker_open_total")
        self._note(True, reason)

    def _note(self, degraded: bool, reason: str) -> None:
        self.transitions.append({"degraded": degraded, "reason": reason,
                                 "consecutive_failures": self.consecutive_failures})

    def drain_transitions(self) -> list[dict]:
        out, self.transitions = self.transitions, []
        return out


def breaker_config(cfg: dict) -> dict:
    """Read the ``slm:`` block, honouring the older flat ``slm_timeout_s`` key."""
    blk = cfg.get("slm") or {}
    return {
        "timeout_s": blk.get("timeout_s", cfg.get("slm_timeout_s", DEFAULT_TIMEOUT_S)),
        "failure_threshold": blk.get("failure_threshold", DEFAULT_FAILURE_THRESHOLD),
        "retry_after_s": blk.get("retry_after_s", DEFAULT_RETRY_AFTER_S),
    }


# ------------------------------------------------------------------ factory builder
def make_slm_classifier(cfg: dict, cv_writer: Callable | None = None,
                        clock: Callable[[], float] = time.monotonic) -> Callable:
    """Build a ``classify(latest, trends, rules_eff, cause_map) -> verdict`` callable backed
    by an Ollama SLM, with the rule classifier as the validated fallback.

    ``cv_writer(messages, model, window)`` — optional Context Visualizer hook (spec 10).
    The returned callable carries a ``.breaker`` (see ``SlmBreaker``) that the edge agent
    reads to publish degraded notices.
    """
    host = cfg.get("ollama_host") or ollama.default_host()
    model = cfg.get("model", "llama3.2")
    bc = breaker_config(cfg)
    breaker = SlmBreaker(clock=clock, **bc)
    system = prompts.edge_system_prompt(cfg)
    window_tokens = ollama.context_window_for(model)

    def classify(latest: dict, trends: Dict[str, str], rules_eff: dict,
                 cause_map: dict) -> dict:
        timeout = breaker.timeout_s      # read per call: tunable without a rebuild
        user = prompts.render_window(latest, trends, rules_eff, cause_map)
        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": user}]

        obs.metrics.incr("edge_triage_total")
        result = None
        assistant = ""
        if not breaker.allow():
            # Open circuit: no model call at all, so a stopped Ollama costs zero latency.
            obs.metrics.incr("edge_model_fallback_total")
            obs.metrics.incr("edge_slm_skipped_degraded_total")
            return rules.classify(latest, trends, rules_eff, cause_map)
        # One call; if the reply is invalid JSON, retry once WITH a corrective turn —
        # resending identical messages at temperature 0 would just repeat the same bad
        # output (spec 16 R6). Transport errors go straight to the rule fallback.
        call_messages = messages
        for corrective in (None, _CORRECTIVE):
            if corrective is not None:
                call_messages = messages + [{"role": "assistant", "content": assistant},
                                            {"role": "user", "content": corrective}]
            t0 = time.perf_counter()
            try:
                assistant = ollama.chat(host, model, call_messages, timeout)
            except ollama.CALL_ERRORS as exc:
                elapsed = time.perf_counter() - t0
                # A deadline miss and an unreachable server both mean "the SLM is not
                # serving this control loop" — both feed the breaker (improvement #2).
                late = isinstance(exc, TimeoutError) or elapsed >= timeout
                reason = (f"deadline {timeout:.0f}s exceeded ({elapsed:.1f}s)" if late
                          else f"{type(exc).__name__}: {exc}")
                _LOG.warning("SLM call failed (%s) — will fall back to rules", reason)
                breaker.on_failure(reason)
                break  # unreachable / too slow / bad response → fall back to rules
            elapsed = time.perf_counter() - t0
            obs.metrics.observe("edge_slm_latency", elapsed)
            if elapsed >= timeout:   # answered, but past the deadline: still a miss
                reason = f"deadline {timeout:.0f}s exceeded ({elapsed:.1f}s)"
                _LOG.warning("SLM answered late (%s) — treating as a failure", reason)
                breaker.on_failure(reason)
                break
            result = verdict.coerce(assistant)
            if result is not None:
                breaker.on_success()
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

    classify.breaker = breaker   # the edge agent publishes its transitions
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


def build_classifier(cfg: dict, backend: str | None = None, cv_export: bool = False,
                     clock: Callable[[], float] = time.monotonic) -> Callable | None:
    """Return a classify callable for the edge agent, or ``None`` to use the default rule
    classifier. Honours ``cfg['triage_backend']`` unless ``backend`` overrides it."""
    backend = backend or cfg.get("triage_backend", "rules")
    if backend != "slm":
        return None
    cw_enabled = cv_export or bool((cfg.get("context_window") or {}).get("enabled"))
    writer = make_cv_writer(cfg) if cw_enabled else None
    return make_slm_classifier(cfg, writer, clock=clock)

"""CentralAgent — the central-node agent (spec 03, Phase 4).

Consumes edge escalations, correlates near-simultaneous ones, runs a diagnoser (the
large LLM, or the deterministic fallback), and pushes decisions back down: control
messages (threshold updates) to the implicated edge devices, an acknowledgement to the
escalating device, and a diagnosis record for the twin/dashboard.

Transport-agnostic like EdgeAgent: it takes an injected ``publish(topic, payload, qos,
retain)`` and exposes ``on_escalation / on_telemetry`` handlers. MQTT wiring lives only in
run_central.py; the self-test feeds it directly with no broker. Pure stdlib + central.llm.
"""
from __future__ import annotations

import time
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Callable

from central import llm
from common import diagnosis as diag_schema
from common import bus, messages, obs, topics

_LOG = obs.get_logger("central.agent")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class CentralAgent:
    def __init__(self, cfg: dict, publish: Callable, clock: Callable[[], float] = time.monotonic,
                 diagnose: Callable | None = None):
        self.cfg = cfg
        self.publish = publish
        self.clock = clock
        # Pluggable diagnosis backend (spec 03). Defaults to the deterministic engine so
        # the broker-free self-test needs no model; run_central injects the LLM when asked.
        self.diagnose = diagnose or (lambda esc, corr, rel: llm.rule_diagnose(esc, corr, rel))

        self.device_id = cfg.get("device_id", "central-01")
        self.root = cfg["root"]
        self.relationships = cfg.get("machine_relationships", {})
        self.window_s = cfg.get("correlation_window_s", 60)

        # recent escalations within the correlation window, plus a de-dupe set of msg_ids
        # (bounded: pruned alongside the window so a long-running central doesn't leak,
        # spec 16 R6 — it only needs to cover the edges' re-escalation cooldown).
        self.recent = deque()              # (mono_ts, escalation)
        self._seen: set[str] = set()
        self._seen_q = deque()             # (mono_ts, msg_id) in arrival order
        self.latest_telemetry: dict = {}   # machine -> last sensor sample (context)
        self.last_diagnosis: dict | None = None

    # ------------------------------------------------------------------ logging
    def _log(self, msg: str) -> None:
        _LOG.info("central %s: %s", self.device_id, msg)

    # ----------------------------------------------------------- inbound handlers
    def on_telemetry(self, _topic: str, sample: dict) -> None:
        msg = bus.consume(sample, messages.Telemetry, _LOG, _topic)
        if msg is None:
            return
        if msg.sensors and msg.machine:
            self.latest_telemetry[msg.machine] = msg.sensors

    def on_escalation(self, _topic: str, raw: dict) -> None:
        # Validated against the Escalation contract on the way in (improvement #3): a
        # malformed or unknown-schema escalation is rejected loudly by common.bus, so it
        # can never reach the diagnoser or the actuation path.
        model = bus.consume(raw, messages.Escalation, _LOG, _topic)
        if model is None:
            return
        # Work with the validated wire dict downstream: the diagnosers (central/llm.py) and
        # the actuation envelope (common/diagnosis.py) read escalations as plain mappings.
        esc = model.to_payload()
        now = self.clock()
        self._prune(now)
        msg_id = esc.get("msg_id")
        if msg_id and msg_id in self._seen:
            return  # idempotent: ignore duplicate escalations (edge retries on cooldown)
        if msg_id:
            self._seen.add(msg_id)
            self._seen_q.append((now, msg_id))

        correlated = [e for _, e in self.recent if e["device_id"] != esc["device_id"]]
        self.recent.append((now, esc))

        self._log(f"escalation from {esc['device_id']} ({esc.get('triage', {}).get('suspected_cause')})"
                  + (f"; {len(correlated)} correlated" if correlated else ""))

        diagnosis = self.diagnose(esc, correlated, self.relationships)
        self._act(diagnosis, esc, correlated)

    # --------------------------------------------------------------- correlation
    def _prune(self, now: float) -> None:
        while self.recent and (now - self.recent[0][0]) > self.window_s:
            self.recent.popleft()
        while self._seen_q and (now - self._seen_q[0][0]) > 2 * self.window_s:
            _, old = self._seen_q.popleft()
            self._seen.discard(old)

    # ------------------------------------------------------------------ outbound
    def _act(self, diagnosis: dict, esc: dict, correlated: list | None = None) -> None:
        self.last_diagnosis = diagnosis
        msg_id = esc.get("msg_id")
        action = diagnosis.get("recommended_action", "")

        # 1) Control push to each device with a threshold update (spec 04 shape: the edge's
        #    on_control expects a flat {sensor: value} under "threshold_updates").
        #    Validated first (spec 16 R2): only escalated devices, known sensors, numeric
        #    values inside the push envelope — an LLM hallucination stops here, not on the bus.
        updated = diag_schema.validate_updates(diagnosis.get("threshold_updates"),
                                               esc, correlated)
        ttl = self.cfg.get("push_ttl_s", 300)
        for device_id, sensor_updates in updated.items():
            if not sensor_updates:
                continue
            bus.publish(self.publish, topics.control_for(self.root, device_id),
                        messages.ControlPush(**{
                            "from": self.device_id,
                            "ts": _now_iso(),
                            "ack_of": msg_id,
                            "threshold_updates": sensor_updates,
                            "ttl_s": ttl,       # edge reverts to baseline after this (R1)
                            "instruction": action,
                        }), qos=1, retain=False)
            self._log(f"pushed thresholds to {device_id}: {sensor_updates} (ttl={ttl}s)")

        # 2) Always acknowledge the escalating device (even if no threshold change).
        if esc["device_id"] not in updated:
            bus.publish(self.publish, topics.control_for(self.root, esc["device_id"]),
                        messages.ControlPush(**{
                            "from": self.device_id,
                            "ts": _now_iso(),
                            "ack_of": msg_id,
                            "instruction": action,
                        }), qos=1, retain=False)

        # 3) Record the full diagnosis for the twin/dashboard (retained = latest is live).
        bus.publish(self.publish, topics.diagnosis_for(self.root),
                    messages.DiagnosisRecord(**{
                        "from": self.device_id,
                        "ts": _now_iso(),
                        "ack_of": msg_id,
                        "trigger_device": esc["device_id"],
                        "diagnosis": diagnosis,
                    }), qos=1, retain=True)

        self._log(f"diagnosis [{diagnosis['scope']}/{diagnosis['severity']}] "
                  f"{diagnosis['root_cause']}")

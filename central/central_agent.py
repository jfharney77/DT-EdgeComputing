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
from common import obs, topics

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
        self.recent = deque()              # (mono_ts, escalation)
        self._seen: set[str] = set()
        self.latest_telemetry: dict = {}   # machine -> last sensor sample (context)
        self.last_diagnosis: dict | None = None

    # ------------------------------------------------------------------ logging
    def _log(self, msg: str) -> None:
        _LOG.info("central %s: %s", self.device_id, msg)

    # ----------------------------------------------------------- inbound handlers
    def on_telemetry(self, _topic: str, sample: dict) -> None:
        sensors = sample.get("sensors")
        machine = sample.get("machine") or sample.get("machine_id")
        if sensors and machine:
            self.latest_telemetry[machine] = sensors

    def on_escalation(self, _topic: str, esc: dict) -> None:
        topics.schema_ok(esc, _LOG)                       # flag unknown schema (spec 14 R5)
        msg_id = esc.get("msg_id")
        if msg_id and msg_id in self._seen:
            return  # idempotent: ignore duplicate escalations (edge retries on cooldown)
        if msg_id:
            self._seen.add(msg_id)

        now = self.clock()
        self._prune(now)
        correlated = [e for _, e in self.recent if e["device_id"] != esc["device_id"]]
        self.recent.append((now, esc))

        self._log(f"escalation from {esc['device_id']} ({esc.get('triage', {}).get('suspected_cause')})"
                  + (f"; {len(correlated)} correlated" if correlated else ""))

        diagnosis = self.diagnose(esc, correlated, self.relationships)
        self._act(diagnosis, esc)

    # --------------------------------------------------------------- correlation
    def _prune(self, now: float) -> None:
        while self.recent and (now - self.recent[0][0]) > self.window_s:
            self.recent.popleft()

    # ------------------------------------------------------------------ outbound
    def _act(self, diagnosis: dict, esc: dict) -> None:
        self.last_diagnosis = diagnosis
        msg_id = esc.get("msg_id")
        action = diagnosis.get("recommended_action", "")

        # 1) Control push to each device with a threshold update (spec 04 shape: the edge's
        #    on_control expects a flat {sensor: value} under "threshold_updates").
        updated = diagnosis.get("threshold_updates") or {}
        for device_id, sensor_updates in updated.items():
            if not sensor_updates:
                continue
            self.publish(topics.control_for(self.root, device_id), {
                "schema_version": topics.MESSAGE_SCHEMA_VERSION,
                "from": self.device_id,
                "ts": _now_iso(),
                "ack_of": msg_id,
                "threshold_updates": sensor_updates,
                "instruction": action,
            }, qos=1, retain=False)
            self._log(f"pushed thresholds to {device_id}: {sensor_updates}")

        # 2) Always acknowledge the escalating device (even if no threshold change).
        if esc["device_id"] not in updated:
            self.publish(topics.control_for(self.root, esc["device_id"]), {
                "schema_version": topics.MESSAGE_SCHEMA_VERSION,
                "from": self.device_id,
                "ts": _now_iso(),
                "ack_of": msg_id,
                "instruction": action,
            }, qos=1, retain=False)

        # 3) Record the full diagnosis for the twin/dashboard (retained = latest is live).
        self.publish(topics.diagnosis_for(self.root), {
            "schema_version": topics.MESSAGE_SCHEMA_VERSION,
            "from": self.device_id,
            "ts": _now_iso(),
            "ack_of": msg_id,
            "trigger_device": esc["device_id"],
            "diagnosis": diagnosis,
        }, qos=1, retain=True)

        self._log(f"diagnosis [{diagnosis['scope']}/{diagnosis['severity']}] "
                  f"{diagnosis['root_cause']}")

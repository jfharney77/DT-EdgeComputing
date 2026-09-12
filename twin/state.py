"""TwinState — the digital-twin state mirror (spec 05).

Subscribes (logically) to everything on the bus under one `{root}/#` and aggregates it
into a single live state object: per-machine sensors/trend/edge-verdict/thresholds, the
central node's latest diagnosis, a recent-events timeline, the active injected faults, and
a per-machine **scorecard** (time-to-detect, time-to-escalate, root-cause correctness vs.
ground truth). Persists to `state.json` on demand.

Transport-agnostic: feed it with `apply(topic, payload)` from either the in-process bus
(twin/engine.py) or a live MQTT subscription (twin/run_twin.py). Pure stdlib + edge.rules
for the trend computation (reused so the dashboard's trend matches the edge's).
"""
from __future__ import annotations

import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Callable

from common import obs
from common.jsonio import atomic_write_json
from edge import rules

MAX_EVENTS = 50
TREND_WINDOW = 15


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _fault_matches_cause(fault: str | None, root_cause: str | None) -> bool:
    """Loose match: do the fault-name tokens show up in the diagnosis root cause?"""
    if not fault or not root_cause:
        return False
    rc = root_cause.lower()
    return any(tok in rc for tok in fault.lower().split("_") if len(tok) > 2)


class _MachineView:
    def __init__(self) -> None:
        self.device_id: str | None = None
        self.latest_sensors: dict = {}
        self._window: deque = deque(maxlen=TREND_WINDOW)
        self.edge_state = "NORMAL"
        self.edge_confidence = None
        self.active_thresholds: dict = {}
        self.summary = ""
        self.ground_truth_fault: str | None = None
        self.ground_truth_severity = 0.0
        self.last_seen: float | None = None   # liveness (spec 16 R3)
        self.degraded = False                 # model tier out, running on rules (improv. #2)
        self.degraded_reason = ""
        # scorecard episode tracking (reset when the fault clears)
        self.onset_t: float | None = None
        self.detect_t: float | None = None
        self.escalate_t: float | None = None
        self.diagnosed_cause: str | None = None

    def trend(self) -> dict:
        return rules.compute_trends(list(self._window), self.latest_sensors.keys())

    def scorecard(self) -> dict:
        # `is not None`, not truthiness — a virtual clock can put onset at exactly 0.0
        # (spec 16 R6).
        have_onset = self.onset_t is not None
        ttd = (self.detect_t - self.onset_t) if (have_onset and self.detect_t is not None) else None
        tte = (self.escalate_t - self.onset_t) if (have_onset and self.escalate_t is not None) else None
        return {
            "fault": self.ground_truth_fault,
            "detected": self.detect_t is not None,
            "time_to_detect_s": round(ttd, 2) if ttd is not None else None,
            "time_to_escalate_s": round(tte, 2) if tte is not None else None,
            "root_cause_correct": _fault_matches_cause(self.ground_truth_fault,
                                                       self.diagnosed_cause),
        }


class TwinState:
    def __init__(self, root: str, use_case: str = "", clock: Callable[[], float] = time.monotonic,
                 stale_after_s: float = 10.0):
        self.root = root
        self.use_case = use_case
        self.clock = clock
        # Liveness (spec 16 R3): a machine whose telemetry stops for this long is marked
        # stale in the snapshot instead of showing its last status forever.
        self.stale_after_s = stale_after_s
        # The engine thread writes via apply() while the dashboard's HTTP thread reads via
        # snapshot(); this lock makes each a consistent, non-interleaved operation (spec 13 R1).
        self._lock = threading.Lock()
        self.machines: dict[str, _MachineView] = {}
        self.last_diagnosis: dict | None = None
        self.events: deque = deque(maxlen=MAX_EVENTS)
        self.msg_count = 0
        self._triage_count = 0
        self._escalation_count = 0

    def _mv(self, machine: str) -> _MachineView:
        return self.machines.setdefault(machine, _MachineView())

    def _event(self, etype: str, **fields) -> None:
        self.events.appendleft({"ts": _now_iso(), "type": etype, **fields})

    # --------------------------------------------------------------------- ingest
    def apply(self, topic: str, payload: dict) -> None:
        with self._lock:
            self._apply_locked(topic, payload)

    def _apply_locked(self, topic: str, payload: dict) -> None:
        self.msg_count += 1
        if topic.endswith("/telemetry"):
            self._on_telemetry(payload)
        elif topic.endswith("/status"):
            self._on_status(payload)
        elif topic.endswith("/escalation"):
            self._on_escalation(payload)
        elif topic.endswith("/peer/alert"):
            self._on_peer(payload)
        elif "/control/" in topic:
            self._on_control(topic, payload)
        elif topic.endswith("/central/diagnosis"):
            self._on_diagnosis(payload)
        elif topic.endswith("/degraded"):
            self._on_degraded(payload)

    def _on_telemetry(self, p: dict) -> None:
        machine = p.get("machine")
        sensors = p.get("sensors")
        if not machine or not sensors:
            return
        mv = self._mv(machine)
        mv.device_id = p.get("device_id", mv.device_id)
        mv.latest_sensors = sensors
        mv.last_seen = self.clock()
        mv._window.append(sensors)
        gt = p.get("_ground_truth") or {}
        fault = gt.get("active_fault")
        mv.ground_truth_severity = gt.get("severity", 0.0)
        if fault and mv.onset_t is None:           # fault episode begins
            mv.onset_t = self.clock()
            mv.ground_truth_fault = fault
            self._event("fault_onset", machine=machine, summary=f"{fault} injected")
        elif not fault and mv.onset_t is not None:  # fault cleared → reset episode
            self._event("fault_cleared", machine=machine, summary=f"{mv.ground_truth_fault} cleared")
            mv.onset_t = mv.detect_t = mv.escalate_t = None
            mv.ground_truth_fault = mv.diagnosed_cause = None

    def _on_status(self, p: dict) -> None:
        machine = p.get("machine")
        if not machine:
            return
        mv = self._mv(machine)
        state = p.get("state", "NORMAL")
        if state == "OFFLINE":       # LWT / clean-shutdown status (spec 16 R3)
            mv.edge_state = "OFFLINE"
            self._event("offline", machine=machine,
                        summary=f"{p.get('device_id') or machine} went offline")
            return
        if "confidence" in p:        # a real triage status (not a heartbeat/note)
            self._triage_count += 1
        mv.edge_state = state
        mv.edge_confidence = p.get("confidence", mv.edge_confidence)
        mv.active_thresholds = p.get("active_thresholds", mv.active_thresholds)
        mv.summary = p.get("summary", mv.summary)
        mv.device_id = p.get("device_id", mv.device_id)
        if "degraded" in p:                    # status carries the current tier (improv. #2)
            mv.degraded = bool(p["degraded"])
        # time-to-detect: first WATCH/ANOMALY at or after onset
        if mv.onset_t is not None and mv.detect_t is None and state in ("WATCH", "ANOMALY"):
            mv.detect_t = self.clock()

    def _on_degraded(self, p: dict) -> None:
        """Edge model tier went out (or came back) — improvement spec #2."""
        machine = p.get("machine")
        if not machine:
            return
        mv = self._mv(machine)
        mv.degraded = bool(p.get("degraded"))
        mv.degraded_reason = p.get("reason", "") if mv.degraded else ""
        mv.device_id = p.get("device_id", mv.device_id)
        self._event("degraded" if mv.degraded else "restored", machine=machine,
                    summary=(f"{mv.device_id or machine} fell back to rules "
                             f"({mv.degraded_reason})" if mv.degraded
                             else f"{mv.device_id or machine} restored SLM triage"))

    def _on_escalation(self, p: dict) -> None:
        machine = p.get("machine")
        self._escalation_count += 1
        triage = p.get("triage", {})
        self._event("escalation", machine=machine, **{"from": p.get("device_id")},
                    summary=f"{triage.get('suspected_cause')} (conf {triage.get('confidence')})")
        if machine:
            mv = self._mv(machine)
            if mv.onset_t is not None and mv.escalate_t is None:
                mv.escalate_t = self.clock()

    def _on_peer(self, p: dict) -> None:
        self._event("peer", **{"from": p.get("from")},
                    summary=f"[{p.get('state')}] {p.get('note')}")

    def _on_control(self, topic: str, p: dict) -> None:
        to = topic.rsplit("/", 1)[-1]
        updates = p.get("threshold_updates")
        summary = (f"threshold → {updates}" if updates else (p.get("instruction") or "ack"))
        self._event("control", to=to, summary=summary)

    def _on_diagnosis(self, p: dict) -> None:
        diag = p.get("diagnosis") or {}
        self.last_diagnosis = diag
        self._event("diagnosis", summary=f"[{diag.get('scope')}/{diag.get('severity')}] "
                    f"{diag.get('root_cause')}")
        # attribute the root cause to the triggering machine's scorecard
        for dev in diag.get("correlated_devices", []):
            for mv in self.machines.values():
                if mv.device_id == dev:
                    mv.diagnosed_cause = diag.get("root_cause")

    # --------------------------------------------------------------------- output
    def snapshot(self) -> dict:
        with self._lock:                     # consistent read vs. the engine thread (spec 13 R1)
            return self._snapshot_locked()

    def _snapshot_locked(self) -> dict:
        machines = {}
        active_faults = []
        now = self.clock()
        for name, mv in self.machines.items():
            machines[name] = {
                "device_id": mv.device_id,
                "stale": (mv.last_seen is not None
                          and (now - mv.last_seen) > self.stale_after_s),
                "latest_sensors": mv.latest_sensors,
                "trend": mv.trend(),
                "edge_state": mv.edge_state,
                "edge_confidence": mv.edge_confidence,
                "active_thresholds": mv.active_thresholds,
                "summary": mv.summary,
                "degraded": mv.degraded,
                "degraded_reason": mv.degraded_reason,
                "ground_truth_fault": mv.ground_truth_fault,
                "scorecard": mv.scorecard(),
            }
            if mv.ground_truth_fault:
                active_faults.append({"machine": name, "fault": mv.ground_truth_fault,
                                      "severity": mv.ground_truth_severity})
        esc_rate = round(self._escalation_count / self._triage_count, 3) if self._triage_count else 0.0
        return {
            "updated_at": _now_iso(),
            "root": self.root,
            "use_case": self.use_case,
            "machines": machines,
            "central": {"last_diagnosis": self.last_diagnosis},
            "recent_events": list(self.events),
            "active_faults": active_faults,
            "metrics": {
                "bus_messages": self.msg_count,
                "triages": self._triage_count,
                "escalations": self._escalation_count,
                "escalation_rate": esc_rate,
                # model fallback rate / latency etc. (spec 14 R4), populated when the SLM/LLM
                # backends run in this process (the in-proc engine / demo).
                **obs.metrics.snapshot(),
            },
        }

    def write(self, path: str) -> None:
        atomic_write_json(path, self.snapshot())

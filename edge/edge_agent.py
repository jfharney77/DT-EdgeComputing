"""EdgeAgent — the per-device edge agent (spec 02, Phase 2: rules-based).

Deliberately decoupled from MQTT: it takes an injected `publish(topic, payload,
qos, retain)` callable and exposes `on_telemetry / on_control / on_peer` handlers.
The MQTT wiring (run_edge.py) just forwards messages in and publishes out; the
self-test (selftest.py) feeds it directly with no broker. Pure stdlib + edge.rules.
"""
from __future__ import annotations

import time
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Callable

from common import obs, topics
from edge import rules

_LOG = obs.get_logger("edge.agent")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class EdgeAgent:
    def __init__(self, cfg: dict, publish: Callable, clock: Callable[[], float] = time.monotonic,
                 classify: Callable | None = None):
        self.cfg = cfg
        self.publish = publish
        self.clock = clock
        # Pluggable triage backend (spec 02). Defaults to the rule classifier so the
        # broker-free self-tests need no model; run_edge injects the SLM (edge.slm) when
        # the config asks for it. Both honour the same verdict schema.
        self.classify = classify or rules.classify

        self.device_id = cfg["device_id"]
        self.machine = cfg["machine"]
        self.topics = topics.topics_for(cfg)
        self.rules = {s: dict(r) for s, r in cfg["rules"].items()}
        self.cause_map = cfg.get("cause_map", {})

        self.window = deque(maxlen=cfg.get("window_size", 30))
        self.triage_interval = cfg.get("triage_interval_s", 5)
        self.heartbeat_interval = cfg.get("heartbeat_interval_s", 15)
        self.escalate_below = cfg.get("escalate_confidence_below", 0.6)
        self.escalate_cooldown = cfg.get("escalate_cooldown_s", 30)

        self.pushed: dict = {}        # sensor -> alarm override pushed from central
        self._last_triage = -1e9
        self._last_heartbeat = -1e9
        self._last_announce = -1e9
        self._prev_state = "NORMAL"
        self._last_escalation = -1e9
        self._last_peer_anom = -1e9

        # peer-coordination state
        self._peer_mode = None        # "sensitize" | "shed_load" | None
        self._peer_until = 0.0
        self._peer_from = None

    # ------------------------------------------------------------------ logging
    def _log(self, msg: str) -> None:
        _LOG.info("edge %s: %s", self.device_id, msg)

    # ----------------------------------------------------------- inbound handlers
    def on_telemetry(self, _topic: str, sample: dict) -> None:
        sensors = sample.get("sensors", {})  # _ground_truth is intentionally ignored
        if not sensors:
            return
        self.window.append(sensors)
        now = self.clock()
        self._maybe_announce(sensors, now)

        due = self.triage_interval <= 0 or (now - self._last_triage) >= self.triage_interval
        if not due:
            self._maybe_heartbeat(now)
            return
        self._last_triage = now
        self._triage(now)

    def on_control(self, _topic: str, msg: dict) -> None:
        topics.schema_ok(msg, _LOG)                       # flag unknown schema (spec 14 R5)
        ack = msg.get("ack_of")
        updates = msg.get("threshold_updates") or {}
        for s, val in updates.items():
            if s in self.rules:
                self.pushed[s] = val
        if updates:
            _LOG.info("edge %s: applied pushed thresholds %s (ack_of=%s)",
                      self.device_id, updates, ack)
        if msg.get("instruction"):
            _LOG.info("edge %s: instruction from central (ack_of=%s): %s",
                      self.device_id, ack, msg["instruction"])

    def on_peer(self, _topic: str, msg: dict) -> None:
        if msg.get("from") == self.device_id:
            return  # ignore our own broadcasts
        reaction = self.cfg.get("peer_reaction")
        if not reaction:
            return
        now = self.clock()
        self._peer_until = now + self.cfg.get("peer_cooldown_s", 30)
        self._peer_from = msg.get("from")
        self._peer_mode = reaction
        if reaction == "sensitize":
            self._log(f"raising sensitivity (peer {self._peer_from}: {msg.get('note')})")
        elif reaction == "shed_load":
            self._log(f"SHEDDING LOAD (peer {self._peer_from}: {msg.get('note')})")
            self._publish_status_simple("load_shed_started", now)

    # --------------------------------------------------------------- core triage
    def _effective_rules(self, now: float) -> dict:
        sensitizing = self._peer_mode == "sensitize" and now < self._peer_until
        f = self.cfg.get("peer_sensitivity", 0.85)
        eff = {}
        for s, r in self.rules.items():
            rr = dict(r)
            if s in self.pushed:  # central-pushed alarm override
                rr["alarm"] = self.pushed[s]
                rr["warn"] = min(rr["warn"], self.pushed[s] * 0.95) if rr["direction"] == "high" \
                    else max(rr["warn"], self.pushed[s] * 1.05)
            if sensitizing:  # move thresholds inward → easier to trip
                if rr["direction"] == "high":
                    rr["warn"] *= f
                    rr["alarm"] *= f
                else:
                    rr["warn"] /= f
                    rr["alarm"] /= f
            eff[s] = rr
        return eff

    def _triage(self, now: float) -> None:
        latest = self.window[-1]
        eff = self._effective_rules(now)
        trends = rules.compute_trends(list(self.window), eff.keys())
        verdict = self.classify(latest, trends, eff, self.cause_map)
        state = verdict["state"]

        self._publish_status(verdict, eff, now)
        self._last_heartbeat = now

        if state == "ANOMALY":
            entering = self._prev_state != "ANOMALY"
            # Broadcast a peer alert on entering ANOMALY, then throttle (factory).
            if self.cfg.get("peer_alert_on") == "anomaly":
                if entering or (now - self._last_peer_anom) >= self.cfg.get("peer_cooldown_s", 30):
                    self._publish_peer(verdict["suspected_cause"] or "anomaly", now, state="ANOMALY")
                    self._last_peer_anom = now
            # Escalate once on entering ANOMALY, then no more often than the cooldown,
            # so the central node isn't flooded with duplicate escalations.
            if verdict["recommend_escalate"] or verdict["confidence"] < self.escalate_below:
                if entering or (now - self._last_escalation) >= self.escalate_cooldown:
                    self._publish_escalation(verdict, eff, now)
                    self._last_escalation = now

        self._prev_state = state

    # ------------------------------------------------------------- peer announce
    def _maybe_announce(self, sensors: dict, now: float) -> None:
        """Smart-home: announce intent before a high-draw cycle so peers can shed."""
        if self.cfg.get("peer_alert_on") != "high_draw":
            return
        s = self.cfg["high_draw_sensor"]
        thr = self.cfg["high_draw_threshold"]
        v = sensors.get(s)
        if v is None or v < thr:
            return
        if (now - self._last_announce) < self.cfg.get("announce_interval_s", 10):
            return
        self._last_announce = now
        unit = self.cfg.get("draw_unit", "W")
        self._publish_peer(f"starting high-draw cycle (~{v:.0f} {unit})", now,
                           state="INFO", extra={"draw": round(v, 1)})

    def _maybe_heartbeat(self, now: float) -> None:
        if (now - self._last_heartbeat) >= self.heartbeat_interval and self.window:
            self._publish_status_simple("heartbeat", now)
            self._last_heartbeat = now

    # ------------------------------------------------------------------ outbound
    def _active_thresholds(self, eff: dict) -> dict:
        return {s: round(r["alarm"], 2) for s, r in eff.items()}

    def _shedding(self, now: float) -> bool:
        return self._peer_mode == "shed_load" and now < self._peer_until

    def _publish_status(self, verdict: dict, eff: dict, now: float) -> None:
        self.publish(self.topics["status"], {
            "schema_version": topics.MESSAGE_SCHEMA_VERSION,
            "device_id": self.device_id,
            "machine": self.machine,
            "ts": _now_iso(),
            "state": verdict["state"],
            "confidence": verdict["confidence"],
            "summary": verdict["summary"],
            "active_thresholds": self._active_thresholds(eff),
            "load_shed": self._shedding(now),
        }, qos=0, retain=True)

    def _publish_status_simple(self, note: str, now: float) -> None:
        self.publish(self.topics["status"], {
            "schema_version": topics.MESSAGE_SCHEMA_VERSION,
            "device_id": self.device_id,
            "machine": self.machine,
            "ts": _now_iso(),
            "state": "NORMAL",
            "note": note,
            "load_shed": self._shedding(now),
        }, qos=0, retain=True)

    def _implicated(self, eff: dict, latest: dict) -> dict | None:
        """The single most-deviant flagged sensor + its active alarm/direction, so the
        central node can reason about (and tighten) a concrete threshold without having
        to re-derive this edge's rules. Backend-agnostic (uses the effective thresholds,
        not the classifier)."""
        worst, worst_margin = None, -1.0
        for s, r in eff.items():
            v = latest.get(s)
            if v is None or rules.sensor_state(v, r["direction"], r["warn"], r["alarm"]) == "NORMAL":
                continue
            a = r["alarm"]
            margin = ((v - a) / abs(a) if r["direction"] == "high" else (a - v) / abs(a)) if a else 0.0
            if margin > worst_margin:
                worst_margin = margin
                worst = {"sensor": s, "value": round(v, 2),
                         "alarm": round(a, 2), "direction": r["direction"]}
        return worst

    def _publish_escalation(self, verdict: dict, eff: dict, now: float) -> None:
        msg_id = str(uuid.uuid4())
        self.publish(self.topics["escalation"], {
            "schema_version": topics.MESSAGE_SCHEMA_VERSION,
            "msg_id": msg_id,
            "device_id": self.device_id,
            "machine": self.machine,
            "ts": _now_iso(),
            "triage": {
                "state": verdict["state"],
                "confidence": verdict["confidence"],
                "summary": verdict["summary"],
                "suspected_cause": verdict["suspected_cause"],
            },
            "active_thresholds": self._active_thresholds(eff),
            "implicated": self._implicated(eff, self.window[-1]),
            "telemetry_snapshot": list(self.window)[-5:],
        }, qos=1, retain=False)
        self._log(f"escalated ({verdict['suspected_cause']}, conf={verdict['confidence']})")

    def _publish_peer(self, note: str, now: float, state: str, extra: dict | None = None) -> None:
        payload = {
            "schema_version": topics.MESSAGE_SCHEMA_VERSION,
            "from": self.device_id,
            "machine": self.machine,
            "ts": _now_iso(),
            "state": state,
            "note": note,
        }
        if extra:
            payload.update(extra)
        self.publish(self.topics["peer"], payload, qos=1, retain=False)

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

from common import bus, diagnosis, messages, obs, topics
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
        # Fail-safe tier (improvement spec 2026-09-11 #2): an SLM classifier carries a
        # circuit breaker; the agent owns announcing its transitions on the bus.
        self.breaker = getattr(self.classify, "breaker", None)
        self._degraded_announced: bool | None = None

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
        self._pushed_expiry: dict = {}  # sensor -> clock time the override reverts (spec 16 R1)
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
        self._peer_episode_start = None  # caps total sensitize/shed time (spec 16 R6)
        self._last_peer_msg = None       # quiet-gap detection between peer episodes

    # ------------------------------------------------------------------ logging
    def _log(self, msg: str) -> None:
        _LOG.info("edge %s: %s", self.device_id, msg)

    # ----------------------------------------------------------- inbound handlers
    def on_telemetry(self, _topic: str, sample: dict) -> None:
        msg = bus.consume(sample, messages.Telemetry, _LOG, _topic)
        if msg is None:
            return
        sensors = msg.sensors                # _ground_truth is intentionally ignored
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

    def on_control(self, _topic: str, raw: dict) -> None:
        # Validated on the way in (improvement #3): a payload that doesn't match the
        # ControlPush contract — or speaks a schema major we don't — never actuates.
        msg = bus.consume(raw, messages.ControlPush, _LOG, _topic)
        if msg is None:
            return
        ack = msg.ack_of
        ttl = 300 if msg.ttl_s is None else msg.ttl_s
        applied = {}
        for s, val in (msg.threshold_updates or {}).items():
            r = self.rules.get(s)
            if r is None:
                _LOG.warning("edge %s: ignoring push for unknown sensor %r", self.device_id, s)
                continue
            if val is None:                               # explicit revert (spec 16 R1)
                self.pushed.pop(s, None)
                self._pushed_expiry.pop(s, None)
                applied[s] = None
                continue
            # Defense in depth (spec 16 R2): the edge does not trust central blindly —
            # a push must be numeric and inside this device's own envelope around the
            # configured baseline (per-rule `push_floor:` overrides the default band).
            envelope_ok = (isinstance(val, (int, float)) and not isinstance(val, bool)
                           and diagnosis.in_envelope(float(val), float(r["alarm"]),
                                                     r["direction"],
                                                     r.get("push_floor", diagnosis.PUSH_FLOOR)))
            if not envelope_ok:
                obs.metrics.incr("edge_pushes_rejected_total")
                _LOG.warning("edge %s: REJECTED out-of-envelope push %s=%r (baseline %s)",
                             self.device_id, s, val, r["alarm"])
                continue
            self.pushed[s] = val
            self._pushed_expiry[s] = self.clock() + ttl
            applied[s] = val
        if applied:
            _LOG.info("edge %s: applied pushed thresholds %s (ttl=%ss, ack_of=%s)",
                      self.device_id, applied, ttl, ack)
        if msg.instruction:
            _LOG.info("edge %s: instruction from central (ack_of=%s): %s",
                      self.device_id, ack, msg.instruction)

    def on_peer(self, _topic: str, raw: dict) -> None:
        msg = bus.consume(raw, messages.PeerMessage, _LOG, _topic)
        if msg is None:
            return
        if msg.from_ == self.device_id:
            return  # ignore our own broadcasts
        reaction = self.cfg.get("peer_reaction")
        if not reaction:
            return
        now = self.clock()
        cooldown = self.cfg.get("peer_cooldown_s", 30)
        prev_msg = self._last_peer_msg
        self._last_peer_msg = now
        in_reaction = bool(self._peer_mode) and now < self._peer_until
        # Cap total sensitize/shed time per episode (spec 16 R6): continuous chatter is ONE
        # episode — once its budget is spent, further alerts are ignored until the peer has
        # been quiet for a cooldown. A genuinely new anomaly later starts a fresh episode.
        quiet = prev_msg is None or (now - prev_msg) >= cooldown
        entering = not in_reaction
        if entering:
            if self._peer_episode_start is not None and not quiet:
                return                                     # budget spent, peer still chattering
            self._peer_episode_start = now
        cap = self._peer_episode_start + self.cfg.get("peer_max_s", 120)
        until = min(now + cooldown, cap)
        if until <= now:
            return                                         # episode budget exhausted
        self._peer_until = until
        self._peer_from = msg.from_
        self._peer_mode = reaction
        if reaction == "sensitize":
            if entering:
                self._log(f"raising sensitivity (peer {self._peer_from}: {msg.note})")
        elif reaction == "shed_load" and entering:
            self._log(f"SHEDDING LOAD (peer {self._peer_from}: {msg.note})")
            self._publish_status_simple("load_shed_started", now)

    # --------------------------------------------------------------- core triage
    def _effective_rules(self, now: float) -> dict:
        # Expired pushes revert to the configured baseline (spec 16 R1: no permanent
        # hyper-sensitivity after an episode).
        for s in [s for s, exp in self._pushed_expiry.items() if now >= exp]:
            self.pushed.pop(s, None)
            self._pushed_expiry.pop(s, None)
            _LOG.info("edge %s: pushed threshold for %s expired — reverted to baseline",
                      self.device_id, s)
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

        self._publish_degraded(now)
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

    def degraded(self) -> bool:
        """True when the model tier is out and triage is running on rules (improvement #2)."""
        return bool(self.breaker and self.breaker.degraded)

    def _publish_degraded(self, now: float) -> None:
        """Announce breaker transitions on `{root}/{device}/degraded` (retained), so the twin
        can badge the device without inferring it from missing latency."""
        if self.breaker is None:
            return
        for t in self.breaker.drain_transitions():
            self._degraded_announced = t["degraded"]
            bus.publish(self.publish, self.topics["degraded"], messages.DegradedNotice(
                device_id=self.device_id,
                machine=self.machine,
                ts=_now_iso(),
                degraded=t["degraded"],
                reason=t["reason"],
                consecutive_failures=t["consecutive_failures"],
                tier="rules" if t["degraded"] else "slm",
            ), qos=1, retain=True)
            self._log(f"tier {'DEGRADED → rules' if t['degraded'] else 'restored → slm'} "
                      f"({t['reason']})")

    def _shedding(self, now: float) -> bool:
        return self._peer_mode == "shed_load" and now < self._peer_until

    def _publish_status(self, verdict: dict, eff: dict, now: float) -> None:
        bus.publish(self.publish, self.topics["status"], messages.EdgeStatus(
            device_id=self.device_id,
            machine=self.machine,
            ts=_now_iso(),
            state=verdict["state"],
            confidence=verdict["confidence"],
            summary=verdict["summary"],
            active_thresholds=self._active_thresholds(eff),
            load_shed=self._shedding(now),
            degraded=self.degraded(),
        ), qos=0, retain=True)

    def _publish_status_simple(self, note: str, now: float) -> None:
        bus.publish(self.publish, self.topics["status"], messages.EdgeStatus(
            device_id=self.device_id,
            machine=self.machine,
            ts=_now_iso(),
            state="NORMAL",
            note=note,
            load_shed=self._shedding(now),
            degraded=self.degraded(),
        ), qos=0, retain=True)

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
        bus.publish(self.publish, self.topics["escalation"], messages.Escalation(
            msg_id=msg_id,
            device_id=self.device_id,
            machine=self.machine,
            ts=_now_iso(),
            triage=messages.Triage(
                state=verdict["state"],
                confidence=verdict["confidence"],
                summary=verdict["summary"],
                suspected_cause=verdict["suspected_cause"],
            ),
            active_thresholds=self._active_thresholds(eff),
            # Configured baselines (spec 16 R1): central tightens relative to these — never
            # to the effective values above, which may already carry a push (the old ratchet).
            baseline_thresholds={s: messages.Baseline(alarm=r["alarm"],
                                                      direction=r["direction"])
                                 for s, r in self.rules.items()},
            implicated=(messages.Implicated(**imp) if (imp := self._implicated(
                eff, self.window[-1])) else None),
            telemetry_snapshot=list(self.window)[-5:],
        ), qos=1, retain=False)
        self._log(f"escalated ({verdict['suspected_cause']}, conf={verdict['confidence']})")

    def _publish_peer(self, note: str, now: float, state: str, extra: dict | None = None) -> None:
        msg = messages.PeerMessage(**{
            "from": self.device_id,
            "machine": self.machine,
            "ts": _now_iso(),
            "state": state,
            "note": note,
            **(extra or {}),
        })
        bus.publish(self.publish, self.topics["peer"], msg, qos=1, retain=False)

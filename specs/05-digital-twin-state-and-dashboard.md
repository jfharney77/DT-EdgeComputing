# Spec 05 — Digital-Twin State Mirror & Dashboard

## Purpose
Make the twin *observable*. Aggregate everything happening on the bus into a single
live state object and render it, so you can watch the system sense, reason, and act
— and run what-if experiments.

> **Applies to both use cases.** Read "machines" below as "devices/appliances": the
> `machines` map holds `cnc_mill`/`hydraulic_pump` for the factory or
> `hvac`/`ev_charger` for the smart home. The smart-home dashboard adds an energy
> view (per-device power + combined draw vs. breaker limit, current tariff).

## Component: state mirror
A process that subscribes to `{root}/#` (e.g. `factory/#` or `home/#`) and maintains
an in-memory twin state, persisted to `state.json` on every change.

### `state.json` shape
```json
{
  "updated_at": "...",
  "machines": {
    "cnc_mill": {
      "device_id": "edge-01",
      "latest_sensors": { "vibration": 2.6, "...": "..." },
      "trend": { "vibration": "rising", "...": "..." },
      "edge_state": "ANOMALY",
      "edge_confidence": 0.45,
      "active_thresholds": { "vibration": 2.5 },
      "ground_truth_fault": "bearing_wear"
    },
    "hydraulic_pump": { "...": "..." }
  },
  "central": {
    "last_diagnosis": {
      "root_cause": "spindle bearing degradation",
      "scope": "single_machine",
      "recommended_action": "...",
      "severity": "medium"
    }
  },
  "recent_events": [
    { "ts": "...", "type": "escalation", "from": "edge-01", "summary": "..." },
    { "ts": "...", "type": "control", "to": "edge-01", "summary": "threshold ↓" }
  ],
  "active_faults": [ { "machine": "cnc_mill", "fault": "bearing_wear", "severity": 0.35 } ]
}
```

> Keep `ground_truth_fault` separate from `edge_state` so the dashboard can show
> **detection accuracy**: did the edge/central actually catch the injected fault,
> and how long did it take?

## Component: dashboard
A simple web UI (Streamlit is the fastest path for a beginner; FastAPI + a small
HTML/JS page is the alternative). Must show:

1. **Per-machine panel** — live sensor gauges/sparklines, current edge state,
   confidence, active thresholds.
2. **Message timeline** — escalations, peer alerts, and control pushes in order, so
   the cause→triage→escalation→diagnosis→control chain is visible.
3. **Central panel** — latest diagnosis, root cause, recommended action, severity.
4. **Fault-injection controls** — buttons to inject/clear each fault (publishes to
   `factory/sim/control/{machine}`), turning the dashboard into an experiment cockpit.
5. **Scorecard** — for the active scenario: detected? time-to-detect, time-to-escalate,
   correct root cause (compares against ground truth).

## Metrics worth surfacing (the "is the twin good?" questions)
- **Time-to-detect**: fault onset → first `WATCH`/`ANOMALY`.
- **Time-to-escalate**: onset → escalation published.
- **Escalation rate**: fraction of triages that escalate (too high = SLM too timid).
- **Diagnosis correctness**: central root_cause vs. injected fault.
- **Bus volume**: messages/min upward (demonstrates the bandwidth argument).

## Acceptance criteria
- Dashboard reflects a fault injection within one refresh cycle.
- The timeline clearly shows a full chain for one demo run.
- Scorecard reports a sensible time-to-detect for an injected `bearing_wear`.

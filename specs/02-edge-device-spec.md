# Spec 02 — Edge Device Agent

## Purpose
Define the behavior of an edge agent: ingest one machine's telemetry, run the
**small language model** to triage it, and act locally / escalate / coordinate.

> **Applies to both use cases.** In the factory the edge agent does *maintenance
> triage*; in the smart home it additionally does *local energy management*
> (throttling load to stay under the breaker — see peer alerts below). The behavior
> below is identical; only the domain framing in the prompt changes. The `model` may
> be a base or a fine-tuned SLM (spec 07).

## Lifecycle (per agent)
1. Connect to MQTT broker.
2. Subscribe to its machine's telemetry topic and to control/peer topics.
3. On each telemetry sample, append to a **rolling window** (default last 30 samples).
4. On a triage cadence (default every 5s, configurable), run the SLM on the window.
5. Act on the result (below).

## Triage step
**Input to the SLM:** a compact, model-friendly rendering of the window — current
values, short-term trend (rising/falling/stable per sensor), the active thresholds,
and the local maintenance log (e.g. "last bearing service: 40 days ago").

**Output (force JSON):**
```json
{
  "state": "NORMAL | WATCH | ANOMALY",
  "confidence": 0.0,
  "summary": "one sentence in plain language",
  "suspected_cause": "string or null",
  "recommend_escalate": true
}
```

### Decision logic after triage
| Condition | Action |
|-----------|--------|
| `state == NORMAL` | log only; publish a periodic heartbeat |
| `state == WATCH` | log; update twin state; no escalation yet |
| `state == ANOMALY` and `confidence >= threshold` | act locally if a known remedy exists; log resolution |
| `state == ANOMALY` and `confidence < threshold` | **escalate** to central (spec 04) |
| `recommend_escalate == true` | escalate regardless |
| any `ANOMALY` | **broadcast peer alert** to the other edge device |

## SLM prompting requirements
- **System prompt** establishes the domain-appropriate role — factory: "You are an
  on-device maintenance triage agent for a {machine}. You only have this machine's
  data."; smart home: "You are an on-device controller for a {appliance}; triage its
  health and manage its energy use within the limits you are given."
- Provide the sensor schema + normal ranges so the model can reason about deviation.
- **Demand strict JSON** (use Ollama's `format: json` option). Validate and retry
  once on parse failure; fall back to a rule-based classifier if it still fails.
- Keep the prompt small — this is a 1–3B model. Pre-compute trends in Python rather
  than asking the model to do arithmetic on long number lists.

## Robustness requirements
- **Never block on central.** Escalation is fire-and-forget; the agent keeps
  triaging. If central replies, apply the control.
- **Apply pushed thresholds** received from central (spec 04) to future triage.
- **Honor peer alerts**: on receiving a peer message, react for a cooldown window —
  factory: raise sensitivity (shorten cadence, lower thresholds) when a neighbour
  reports an anomaly; smart home: **shed load** (cap own power) when a neighbour
  announces a high-draw cycle so combined draw stays under the breaker limit.

## Configuration (per device)
```yaml
device_id: edge-01
machine: cnc_mill
model: "llama3.2:3b"          # may be a fine-tuned model (spec 07), e.g. "mill-triage"
triage_interval_s: 5
window_size: 30
escalate_confidence_below: 0.6
thresholds: { vibration: 3.0, motor_temp: 75, acoustic: 80 }
mqtt: { host: localhost, port: 1883 }
```

A smart-home edge config is structurally identical — e.g. `machine: hvac`,
`model: "hvac-controller"`, `thresholds: { compressor_temp: 90, refrigerant_pressure: 7 }`,
plus an optional `power_budget_w` the agent must respect for local load-shedding.

## Acceptance criteria
- Under normal data, stays `NORMAL` and sends no escalations.
- During an injected fault, transitions `NORMAL → WATCH → ANOMALY` and escalates.
- Survives central being offline (keeps running, queues nothing it can't afford to).
- Applies a threshold pushed from central on the next triage cycle.

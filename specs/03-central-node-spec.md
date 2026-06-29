# Spec 03 — Central Node Agent

## Purpose
Define the central agent: receive escalations from edge devices, run the **large
language model** to correlate and diagnose, and push decisions back down.

> **Applies to both use cases.** The factory central node does *cross-machine
> root-cause correlation*; the smart-home Home Energy Hub does *whole-home
> optimization* (tariff-aware scheduling, keeping total draw under the main breaker)
> **and** service-fault triage. Both are the same pattern: consume escalations +
> context, reason with the large model, push control back down. Where this spec says
> "machine relationship" / `line_wide`, read "appliance relationship" / `home_wide`
> for the smart home.

## Lifecycle
1. Connect to MQTT broker.
2. Subscribe to the escalation topic (from all edge devices) and to all telemetry
   topics (for context — it *can* look at raw data when reasoning, the edges can't
   afford to ship it continuously, but on escalation a recent snapshot is attached).
3. Maintain a short rolling history of recent escalations from each device.
4. On each escalation, run the LLM analysis and respond.

## Analysis step
**Input to the LLM:**
- The triggering escalation (device, summary, suspected cause, telemetry snapshot).
- Any *other* device's recent escalations within a correlation window (e.g. 60s).
- Known machine relationships (shared coolant loop, shared power bus, line order).

**Output (force JSON):**
```json
{
  "root_cause": "string",
  "confidence": 0.0,
  "scope": "single_machine | line_wide",
  "correlated_devices": ["edge-01", "edge-02"],
  "recommended_action": "human-readable work order",
  "severity": "low | medium | high",
  "threshold_updates": { "edge-01": { "vibration": 2.5 } },
  "explanation": "why, in 2-3 sentences"
}
```

## Decision logic after analysis
| Output | Action |
|--------|--------|
| `threshold_updates` present | publish control message to the named device(s) (spec 04) |
| `severity == high` | mark a line-wide alert in twin state; (future) notify operator |
| always | publish an acknowledgement back to the escalating device |
| always | record the full diagnosis in the twin state mirror |

## LLM prompting requirements
- **System prompt** establishes the role: "You are the plant supervisor reasoning
  over multiple machines. You see escalations and recent telemetry snapshots."
- Give it the **machine/appliance-relationship map** (factory: shared coolant loop;
  smart home: shared electrical supply + the main-breaker limit + current tariff) so
  cross-device reasoning is possible.
- This is the larger model, so it may reason more freely — but still force JSON
  output and validate it.
- Encourage it to say `scope: line_wide` only when evidence from >1 machine lines up
  in time; otherwise keep it `single_machine`.

## Correlation requirement (the headline feature)
The central node must be able to combine two near-simultaneous escalations into a
single line-wide root cause. Build a concrete test:
- Inject `seal_leak` on the pump and `bearing_wear` on the mill within 30s.
- Verify central produces one `line_wide` diagnosis naming both devices, OR two
  well-reasoned `single_machine` diagnoses — and that its `explanation` references
  the timing.

## Configuration
```yaml
device_id: central-01          # smart home: home-hub-01
model: "llama3.1:8b"
correlation_window_s: 60
machine_relationships:
  shared_coolant_loop: [cnc_mill, hydraulic_pump]
  # smart-home example:
  # shared_supply: { devices: [hvac, ev_charger], main_breaker_a: 60, tariff: time_of_use }
mqtt: { host: localhost, port: 1883 }
```

## Acceptance criteria
- A single escalation yields a coherent diagnosis + acknowledgement < a few seconds.
- A threshold update it emits is received and applied by the target edge device.
- Two correlated faults produce a diagnosis whose explanation references both.
- If no escalations arrive, central is idle (event-driven, not polling).

# Spec 04 — Communication Protocol (MQTT)

## Purpose
Define the message bus, topic structure, and message schemas so every component
agrees on how to talk. MQTT is the de-facto standard for edge/IoT messaging and
is trivial to run locally (Mosquitto).

## Broker
- **Mosquitto** broker, default port `1883`, no auth for v1 (add TLS/auth later).
- Run via Docker (`eclipse-mosquitto`) or `apt install mosquitto`.

## Topic namespace
All topics live under a configurable **root** so each deployment is isolated.
Use Case 1 uses root `factory`; Use Case 2 uses root `home`:
```
{root}/{machine_or_device}/{message_type}      # root ∈ { factory, home }
```

| Topic (factory root) | Smart-home equivalent | Publisher | Subscriber(s) | Purpose |
|----------------------|-----------------------|-----------|---------------|---------|
| `factory/cnc_mill/telemetry` | `home/hvac/telemetry` | sim | edge, central, dashboard | raw sensor stream |
| `factory/pump/telemetry` | `home/ev_charger/telemetry` | sim | edge, central, dashboard | raw sensor stream |
| `factory/edge-01/status` | `home/hvac-01/status` | edge | central, dashboard | heartbeat + current state |
| `factory/edge-02/status` | `home/evse-01/status` | edge | central, dashboard | heartbeat + current state |
| `factory/escalation` | `home/escalation` | edge-* | central, dashboard | escalations upward |
| `factory/control/{device_id}` | `home/control/{device_id}` | central | that edge, dashboard | threshold/instruction push |
| `factory/peer/alert` | `home/peer/alert` | edge-* | other edge-*, dashboard | peer heads-up / load-shed |
| `factory/sim/control/{machine}` | `home/sim/control/{machine}` | CLI / dashboard | that simulator | inject/clear faults |

> **Implementation note / known wrinkle:** the current Phase-1 configs publish
> smart-home telemetry under `home/...` but still use the shared
> `factory/sim/control/{machine}` topic for fault injection (the `inject_fault` CLI
> hard-codes that prefix). When the agents are built, make the root a single config
> value so *all* topics (including sim-control) follow `{root}/`.

## Message schemas

### Telemetry — see spec 01.

### Status / heartbeat (`factory/{device}/status`)
```json
{ "device_id": "edge-01", "ts": "...", "state": "WATCH", "confidence": 0.7,
  "active_thresholds": { "vibration": 3.0 }, "summary": "vibration trending up" }
```

### Escalation (`factory/escalation`)
```json
{
  "msg_id": "uuid",
  "device_id": "edge-01",
  "machine": "cnc_mill",
  "ts": "...",
  "triage": { "state": "ANOMALY", "confidence": 0.45,
              "summary": "...", "suspected_cause": "bearing wear" },
  "telemetry_snapshot": [ { "...": "last N samples" } ]
}
```

### Control push (`factory/control/{device_id}`)
```json
{
  "msg_id": "uuid",
  "in_reply_to": "escalation msg_id or null",
  "ts": "...",
  "ack": true,
  "instruction": "Reduce feed rate; schedule bearing inspection.",
  "threshold_updates": { "vibration": 2.5 }
}
```

### Peer alert (`factory/peer/alert`)
```json
{ "from": "edge-01", "machine": "cnc_mill", "ts": "...",
  "state": "ANOMALY", "note": "vibration spike — watch shared coolant loop" }
```

### Sim control (`factory/sim/control/{machine}`)
```json
{ "action": "inject | clear", "fault": "bearing_wear",
  "severity": 0.5, "onset": "ramp", "duration_s": 120 }
```

## Conventions
- All messages are JSON, UTF-8, with an ISO-8601 UTC `ts`.
- All cross-device messages carry a `msg_id` (UUID) for traceability; replies
  reference `in_reply_to`.
- QoS 0 for high-rate telemetry; QoS 1 for escalations and control (delivery
  matters more than for a dropped sensor sample).
- Retained message on `status` topics so a late-joining dashboard sees current state.

## Acceptance criteria
- `mosquitto_sub -t '{root}/#' -v` (e.g. `factory/#` or `home/#`) shows the full
  message flow during a scenario.
- Killing and restarting the dashboard immediately shows current status (retained).
- An escalation and its matching control reply can be paired by `msg_id`.

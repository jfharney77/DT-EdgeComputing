# Spec 00 — Architecture Overview

## Purpose
Define the overall topology, the components, and how data flows between them.

## Applicability (domain-agnostic)
This architecture is **not specific to the factory**. The same three-tier topology
and message patterns serve both implemented use cases — only the device/sensor
mapping changes:

| Tier | Use Case 1 — Factory ([`../USE_CASE.md`](../USE_CASE.md)) | Use Case 2 — Smart Home ([`../USE_CASE_2.md`](../USE_CASE_2.md)) |
|------|------------------------|--------------------------|
| Edge A | CNC mill (`edge-01`) | Heat-pump HVAC (`hvac-01`) |
| Edge B | Hydraulic pump (`edge-02`) | EV charger (`evse-01`) |
| Central | Plant supervisor (`central-01`) | Home Energy Hub (`home-hub-01`) |
| Edge ↔ Edge | shared-resource warning | load-shedding under the breaker limit |
| Central role | cross-machine root cause | whole-home energy optimization + service triage |

The diagrams and examples in these specs use the **factory** naming for
concreteness; substitute the smart-home column for Use Case 2. The edge SLMs may be
the base open models *or* fine-tuned per device — see spec 07.

## Topology

```
                        ┌─────────────────────────────┐
                        │        central-01           │
                        │  Large LLM (e.g. 8B/14B)    │
                        │  - cross-machine correlation │
                        │  - root-cause analysis       │
                        │  - work orders / thresholds  │
                        └───────────▲────────┬────────┘
            escalation (up)         │        │  control push (down)
                                    │        ▼
        ┌───────────────────────────┴───┐ ┌─┴─────────────────────────────┐
        │            edge-01            │ │            edge-02            │
        │   Small LM (e.g. 1B/3B)       │ │   Small LM (e.g. 1B/3B)       │
        │   triages CNC mill            │◄┤►  triages hydraulic pump      │
        │                               │ │                               │
        └───────────────▲───────────────┘ └───────────────▲──────────────┘
                        │ peer alert (edge ↔ edge)         │
                        │                                   │
        ┌───────────────┴───────────────┐ ┌───────────────┴──────────────┐
        │  Sim: CNC mill sensor stream  │ │ Sim: pump sensor stream       │
        │  (physical-process simulator) │ │ (physical-process simulator)  │
        └───────────────────────────────┘ └───────────────────────────────┘

All inter-device messages flow over an MQTT broker (Mosquitto).
```

## Components

| Component | Count | Responsibility |
|-----------|-------|----------------|
| Physical-process simulator | 2 | Produce realistic sensor telemetry per machine; allow fault injection. See spec 01. |
| Edge agent | 2 | Subscribe to its sensor stream, run SLM triage, escalate / broadcast / act locally. See spec 02. |
| Central agent | 1 | Receive escalations, run LLM analysis, push control. See spec 03. |
| MQTT broker | 1 | Message bus for all device communication. See spec 04. |
| Digital-twin state mirror + dashboard | 1 | Aggregate state into `state.json` and render a live view. See spec 05. |

## Core data-flow patterns

1. **Sensor → Edge (local, high frequency):** simulator publishes telemetry; the
   edge agent buffers a rolling window (e.g. last 30s) and triages on each tick.
2. **Edge → Central (escalation, low frequency):** only on low-confidence or
   high-severity events. Compact JSON + a natural-language summary.
3. **Central → Edge (control, low frequency):** new thresholds, instructions, or
   acknowledgements.
4. **Edge ↔ Edge (peer, occasional):** broadcast anomaly heads-up to neighbours.

## Design principles

- **Edge autonomy first.** The line keeps triaging if central is unreachable.
- **Compress upward.** Raw numbers stay local; language/decisions go up.
- **Everything observable.** Every message and state change is logged to the twin
  state mirror so the system's "thinking" is visible.
- **Swappable models.** Model names are configuration, not hard-coded, so you can
  trade quality vs. speed freely.

## Deployment model
For prototyping, run all five processes on one machine (each device = one Python
process). Phase 5 of the roadmap containerizes each device with Docker Compose to
make the edge/central separation explicit and portable.

## Non-goals (for v1)
- Real hardware / real PLCs.
- Authentication/TLS on the broker (add in a hardening phase).

> **Fine-tuning** the edge SLMs is out of scope for the v1 happy path (start with
> off-the-shelf models + good prompts) but is **specified separately** in spec 07
> and motivated by [`../USE_CASEalt.md`](../USE_CASEalt.md) /
> [`../USE_CASE_2alt.md`](../USE_CASE_2alt.md).

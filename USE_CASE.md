# Digital Twin: Hierarchical Edge LLM for Predictive Maintenance

![Factory line](./assets/factory-floor-2.jpg)

## One-line summary
A digital twin of a small factory line where **two edge devices** each run a
**small language model (SLM)** to triage their own machine's sensor data in
real time, escalating only the hard cases to a **central device running a large
language model (LLM)** that performs cross-machine root-cause analysis and
pushes decisions back down.

---

## The scenario

Imagine a production line with two machines:

| Edge device | Machine | Sensors it watches |
|-------------|---------|--------------------|
| `edge-01`   | CNC milling machine | spindle vibration, motor temperature, spindle load, acoustic level |
| `edge-02`   | Hydraulic pump      | inlet pressure, outlet pressure, oil temperature, flow rate |

A third device, `central-01`, is the **plant supervisor**. It does not watch
sensors directly — it only reasons about problems that the edge devices cannot
confidently resolve on their own.

### What each tier does

**Edge tier (small model, runs on/near the machine):**
- Continuously ingests its machine's sensor stream (the "physical process").
- Converts recent numeric telemetry + local maintenance log into a short
  natural-language situation report.
- Classifies state as `NORMAL`, `WATCH`, or `ANOMALY` and gives a confidence.
- Resolves routine cases locally (no network round-trip).
- **Escalates** to central only when confidence is low or severity is high.

**Central tier (large model, runs in the "cloud"/plant server):**
- Receives escalations from one or both edge devices.
- Correlates across machines (e.g. "pump pressure drop + mill vibration spike
  within 30s → likely shared coolant-loop fault").
- Produces a **root-cause hypothesis** and a **recommended action / work order**.
- **Pushes back** updated alert thresholds or instructions to the edge devices.

**Peer-to-peer (edge ↔ edge):**
- An edge device that detects an anomaly broadcasts a short heads-up so its
  neighbour can pre-emptively raise its own sensitivity. This demonstrates
  decentralized coordination without going through the center.

---

## Why this is a good edge-computing use case

The SLM/LLM split is justified by the four classic reasons to compute at the edge:

1. **Latency** — triage happens next to the machine in milliseconds, not after a
   cloud round-trip.
2. **Bandwidth** — raw high-frequency sensor streams stay local; only compact
   natural-language escalations travel upstream.
3. **Privacy / sovereignty** — proprietary process data never leaves the line
   unless escalation is genuinely needed.
4. **Cost / resilience** — the expensive large model is invoked rarely and the
   line keeps triaging even if the central link drops.

This makes the architecture *necessary* rather than arbitrary — a key thing to be
able to defend when presenting a digital twin.

---

## What "digital twin" means here

The digital twin is a **live, running software model of the physical system** that
mirrors its state and lets you experiment safely. It has three layers:

1. **Physical-process simulation** — generates realistic sensor signals and lets
   you *inject faults* (bearing wear, coolant loss, seal leak) on demand.
2. **Behavioral model** — the edge + central LLM agents reacting to that data.
3. **Observability / state mirror** — a dashboard + a `state.json` snapshot that
   always reflects the current twin state (each machine's health, recent
   messages, active escalations), so you can watch the twin "think."

You can then run **what-if experiments**: inject a fault, watch which tier catches
it, measure how long until escalation, and tune thresholds — all without touching
real hardware.

---

## Demonstration storyline (the "happy path" to build toward)

1. Both machines run normally; edge SLMs report `NORMAL`. No traffic to central.
2. You inject a slow **bearing-wear** fault into the CNC mill.
3. `edge-01`'s SLM notices rising vibration + temperature, flags `WATCH`, then
   `ANOMALY` with low confidence, and **escalates** to central.
4. `edge-01` also **broadcasts a peer alert** to `edge-02`.
5. `central-01`'s LLM correlates, hypothesizes "spindle bearing degradation,"
   issues a work order, and **pushes a lower vibration threshold** to `edge-01`.
6. The dashboard shows the whole chain: fault → local triage → escalation →
   central reasoning → control pushed back down.

---

## Tech stack (all free / open source)

| Concern | Choice | Notes |
|---------|--------|-------|
| Model runtime | **Ollama** | Easiest way to run open models locally |
| Edge SLM | **Llama 3.2 1B/3B** or **Qwen2.5 1.5B** | Small, fast, CPU-friendly |
| Central LLM | **Llama 3.1 8B** or **Qwen2.5 14B** | "Large" relative to edge |
| Messaging | **MQTT (Mosquitto broker)** | The standard IoT/edge messaging protocol |
| Language | **Python 3.11+** | Simulation + agents + dashboard |
| Dashboard | **Streamlit** or **FastAPI + simple web page** | Visualize the twin |
| Orchestration | **Docker Compose** (later phase) | Run each "device" as a container |

> All three "devices" can run as separate processes (or containers) on your one
> machine — that is the normal way to prototype an edge topology before deploying
> to real hardware.

---

## Specs

The detailed, implementable specifications live in [`specs/`](./specs/):

- `00-architecture-overview.md` — system topology and data flow
- `01-physical-process-simulation.md` — the sensor/fault simulator
- `02-edge-device-spec.md` — edge agent behavior and SLM prompting
- `03-central-node-spec.md` — central agent behavior and LLM prompting
- `04-communication-protocol.md` — MQTT topics and message schemas
- `05-digital-twin-state-and-dashboard.md` — the state mirror and UI
- `06-implementation-roadmap.md` — phased build plan for a beginner
- `07-edge-model-fine-tuning.md` — (optional) fine-tuning the edge SLMs

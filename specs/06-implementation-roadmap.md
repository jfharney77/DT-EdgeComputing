# Spec 06 — Implementation Roadmap (beginner-friendly)

A phased path. Each phase produces something you can run and see, so you are never
more than a few hours from a working checkpoint. Don't skip ahead — each phase de-risks
the next.

> **Two use cases, one build.** This roadmap is written for Use Case 1 (factory) but
> applies unchanged to Use Case 2 (smart home) — swap the configs
> (`config/hvac.yaml`, `config/ev_charger.yaml`) and use the `home/` topic root. The
> optional **Phase 3.5** below covers fine-tuning the edge SLMs (spec 07 +
> [`../USE_CASEalt.md`](../USE_CASEalt.md) / [`../USE_CASE_2alt.md`](../USE_CASE_2alt.md)).

## Phase 0 — Environment setup (½ day)
- Install **Ollama** and pull models: `ollama pull llama3.2:3b` and
  `ollama pull llama3.1:8b`. (If RAM is tight, use `llama3.2:1b` + `llama3.1:8b`, or
  even both small for a first pass.)
- Confirm a model answers: `ollama run llama3.2:3b "say hi as JSON"`.
- Run Mosquitto: `docker run -p 1883:1883 eclipse-mosquitto` (or `apt install`).
- Python env: `python -m venv .venv`; install `paho-mqtt numpy pyyaml ollama streamlit`.
- **Checkpoint:** you can publish/subscribe a test MQTT message and get a model reply.

> On WSL talking to Ollama on the Windows host, see the `ollama-wsl` setup.

## Phase 1 — Physical-process simulation (spec 01)
- Build `MachineSimulator` for both machines; publish telemetry to MQTT at 1 Hz.
- Add fault injection via `factory/sim/control/{machine}` + a tiny CLI.
- **Checkpoint:** `mosquitto_sub -t 'factory/+/telemetry' -v` shows two live streams;
  injecting a fault visibly changes the numbers.

## Phase 2 — Edge agents WITHOUT the LLM (spec 02, rules first)
- Build the edge agent loop: subscribe, rolling window, trend computation.
- Triage with a **simple rule-based classifier** first (threshold checks).
- Wire escalation + peer alerts + status heartbeats.
- **Checkpoint:** injected fault drives `NORMAL→WATCH→ANOMALY` and an escalation
  appears on `factory/escalation`. (Proves the plumbing before adding model latency.)

## Phase 3 — Add the SLM to the edge (spec 02)
- Replace the rule classifier with an Ollama SLM call returning strict JSON.
- Add JSON validation + retry + rule-based fallback.
- Keep the rule classifier as the fallback path.
- **Checkpoint:** edge triage decisions now come from the SLM with sensible summaries.

## Phase 3.5 — (optional) Fine-tune the edge SLMs (spec 07)
- Export labeled training data from the twin (each sample's `_ground_truth` → the
  correct triage JSON) and/or distill the central LLM's diagnoses.
- QLoRA fine-tune the base SLM, export GGUF, serve via an Ollama `Modelfile` adapter.
- Evaluate base vs. tuned on held-out twin runs (precision/recall, false-alarm rate,
  JSON validity, time-to-detect, latency).
- **Checkpoint:** the tuned model beats the base on the scorecard without regressing
  time-to-detect or latency; point the edge `model:` at it.

## Phase 4 — Central node with the LLM (spec 03)
- Build the central agent: consume escalations, call the large LLM, push control.
- Implement the correlation window and the threshold-update push.
- **Checkpoint:** an escalation yields a diagnosis + a control message that the edge
  device applies. Run the two-correlated-faults test.

## Phase 5 — Digital-twin state + dashboard (spec 05)
- Build the state mirror (`state.json`) and the Streamlit dashboard.
- Add fault-injection buttons and the scorecard.
- **Checkpoint:** you can run the full demo storyline from the dashboard and watch the
  whole chain, with time-to-detect metrics.

## Phase 6 — Containerize (optional, makes it "real")
- Docker Compose with services: broker, mill-sim, pump-sim, edge-01, edge-02,
  central-01, dashboard. Each device in its own container = honest edge topology.
- **Checkpoint:** `docker compose up` brings the whole twin online.

## Phase 7 — Experiments & hardening (ongoing)
- Run scenarios, tune thresholds and prompts, compare SLM sizes/quality vs. latency.
- Optional hardening: broker auth + TLS, resilience tests (kill central mid-run),
  edge model quantization, logging/metrics export.

## Suggested repo layout
```
DT-EdgeComputing/
├── USE_CASE.md  USE_CASE_2.md            # the two domains
├── USE_CASEalt.md  USE_CASE_2alt.md      # fine-tuning variants (spec 07)
├── specs/                     # these documents
├── sim/                       # physical-process simulators (spec 01)
├── edge/                      # edge agent (spec 02)
├── central/                   # central agent (spec 03)
├── twin/                      # state mirror + dashboard (spec 05)
├── finetune/                  # data export + QLoRA + eval (spec 07, phase 3.5)
├── common/                    # MQTT helpers, schemas, prompts (spec 04)
├── config/                    # per-device YAML configs (both use cases)
└── docker-compose.yml         # phase 6
```

## How to know it's working (end-to-end)
Inject `bearing_wear` → edge-01 goes ANOMALY + escalates + peer-alerts edge-02 →
central diagnoses + pushes a lower threshold → edge-01 applies it → dashboard shows
the full chain and a time-to-detect under your target. That single run exercises
every spec.

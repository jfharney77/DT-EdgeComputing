# DT-EdgeComputing

A **digital twin of a hierarchical edge-LLM system**: two edge devices each run a
small language model to triage one device, coordinating peer-to-peer and escalating
hard cases to a central device running a large language model. The same
architecture is demonstrated on two domains:

- **Factory predictive maintenance** (`--scenario factory`): CNC mill + hydraulic pump → plant supervisor.
- **Smart-home energy & appliance health** (`--scenario home`): heat-pump HVAC + EV charger → home energy hub.

Both are described in one generated document, [`USE_CASES.md`](./USE_CASES.md), rendered
from [`config/scenarios/`](./config/scenarios/) — the single source of truth for what
varies between domains (devices, escalation policy, peer behaviour, prompt framing, whether
the fine-tuning variant applies). Adding a domain is one YAML file there plus its narrative
block; it then appears in the document, in the dashboard's use-case selector, and in
`--scenario NAME` on every runner. Regenerate with `python3 scripts/render_use_cases.py`.

> The older `USE_CASE.md` / `USE_CASEalt.md` / `USE_CASE_2.md` / `USE_CASE_2alt.md` are
> superseded by `USE_CASES.md` and are kept only until they are removed; see
> [`DEFERRED_ACTIONS.md`](./DEFERRED_ACTIONS.md).

📄 **Start here:** [`USE_CASES.md`](./USE_CASES.md) · 🏗️ [`ARCHITECTURE.md`](./ARCHITECTURE.md) · 📐 [`specs/`](./specs/) · 🖼️ [`assets/`](./assets/ASSETS.md)

## Status

| Phase | What | State |
|-------|------|-------|
| 1 | Physical-process simulator (`sim/`) | ✅ built |
| 2 | Edge agents — rules (`edge/`) | ✅ built |
| 3 | Edge SLM (Ollama, `edge/slm.py`) | ✅ built |
| 4 | Central LLM (Ollama, `central/`) | ✅ built |
| 5 | Twin state + dashboard (`twin/`) | ✅ built |
| 6 | Containerize (Docker Compose) | ✅ built |
| 7 | Experiments & hardening (`experiments/`) | ✅ built |

See [`specs/06-implementation-roadmap.md`](./specs/06-implementation-roadmap.md). Newer
capabilities: [`specs/08`](./specs/08-use-case-selection-ui.md) (use-case selector),
[`specs/09`](./specs/09-edge-model-selection.md) (per-device model selector),
[`specs/10`](./specs/10-context-window-integration.md) (watch each edge SLM's context
window in the [Context Visualizer](../context_window)). Improvement rounds:
[`specs/11`](./specs/11-testing-and-ci.md)–[`15`](./specs/15-physical-realism.md) (from
[`CRITICISMS.md`](./CRITICISMS.md) round 1) and [`specs/16`](./specs/16-control-loop-safety-and-liveness.md)
(round 2: control-loop safety, validated actuation, liveness/LWT, dashboard token
integrity, self-describing UI) are all built.

## Quick start — Phase 1 (the simulator)

### Option A: no installs, no broker (dry run)
The simulator's math is pure stdlib, so you can see telemetry immediately:

```bash
python3 -m sim.run_simulator --config config/mill.yaml --dry-run --ticks 5
```

### Option B: full run over MQTT
1. **Start a broker** (Docker, since it's already on your machine):
   ```bash
   docker run -d --name mosquitto -p 1883:1883 eclipse-mosquitto
   ```
2. **Install deps** (in a venv):
   ```bash
   python3 -m venv .venv && source .venv/bin/activate
   pip install -r requirements.txt
   ```
3. **Run both simulators** (two terminals, or add `&`):
   ```bash
   python -m sim.run_simulator --config config/mill.yaml
   python -m sim.run_simulator --config config/pump.yaml
   ```
4. **Watch the bus** (another terminal):
   ```bash
   docker exec -it mosquitto mosquitto_sub -t 'factory/#' -v
   ```
5. **Inject a fault** and watch the numbers change:
   ```bash
   python -m sim.inject_fault --machine cnc_mill --fault bearing_wear --severity 0.7
   python -m sim.inject_fault --machine cnc_mill --clear
   ```

For Use Case 2, swap the configs:
```bash
python3 -m sim.run_simulator --config config/hvac.yaml --dry-run --ticks 5
python3 -m sim.run_simulator --config config/ev_charger.yaml --dry-run --ticks 5
```

## Quick start — Phase 2 (the edge agents)

### Option A: no installs, no broker (self-test)
Wires a simulator straight into an edge agent in-process, drives a fault from
NORMAL → WATCH → ANOMALY, and prints the triage timeline + escalations + peer activity:

```bash
python3 -m edge.selftest --edge-config config/edge-01.yaml --sim-config config/mill.yaml
```
Swap in any device pair: `edge-02`/`pump`, `edge-hvac`/`hvac`, `edge-evse`/`ev_charger`.

### Option B: full run over MQTT
With the broker + simulators running (see Phase 1, Option B), start the edge agents:
```bash
python -m edge.run_edge --config config/edge-01.yaml
python -m edge.run_edge --config config/edge-02.yaml
```
Then inject a fault and watch escalations appear:
```bash
docker exec -it mosquitto mosquitto_sub -t 'factory/#' -v   # or 'home/#' for Use Case 2
python -m sim.inject_fault --machine cnc_mill --fault bearing_wear --severity 0.7
```

Phase 2 triage is **rule-based** (a deterministic stand-in for the SLM, same JSON
verdict schema) so the escalation/peer/heartbeat plumbing is proven before model
latency arrives in Phase 3.

## Quick start — Phase 3 (the edge SLM)

The edge agent can run an **Ollama SLM** behind the same verdict schema instead of the
rules (spec 02). It forces JSON, validates + retries once, and **falls back to the rule
classifier** if the model misbehaves — so the rules never go away.

```bash
# Broker-free self-test on the SLM (Ollama must be reachable; see Environment in CLAUDE.md).
python3 -m edge.selftest --backend slm \
  --edge-config config/edge-01.yaml --sim-config config/mill.yaml

# Live over MQTT (with broker + simulator running):
python3 -m edge.run_edge --config config/edge-01.yaml --backend slm
```
On WSL, Ollama usually runs on the Windows host; the model client autodetects the WSL
gateway (override with `OLLAMA_HOST` or `ollama_host:` in the config). Set the model per
device with `model:` (any name from `ollama list`); `triage_backend: slm` makes it the
default. A small base model will over-triage out of the box — that gap is what the
Context Visualizer (below) and fine-tuning (spec 07) are for.

## Quick start — Phase 4 (the central node)

The central node consumes edge escalations, **correlates** near-simultaneous ones, runs a
large model (or the deterministic fallback) to diagnose, and pushes control back down —
threshold updates to the implicated edge, an acknowledgement to the escalating device, and
a diagnosis record for the twin (spec 03).

```bash
# Broker-free self-test: drives real edges off the sim to make genuine escalations, then
# proves (1) single diagnosis + the control is applied by the edge, and (2) two correlated
# escalations become one line-wide diagnosis naming both machines.
python3 -m central.selftest --central-config config/central-01.yaml          # factory
python3 -m central.selftest --central-config config/central-home.yaml        # smart home
python3 -m central.selftest --central-config config/central-01.yaml --backend llm  # use the LLM

# Live over MQTT (with broker + simulators + edge agents running):
python3 -m central.run_central --config config/central-01.yaml --backend llm
```
Diagnosis is **rules-based by default** (deterministic correlation + threshold tightening,
no model needed). Set `diagnosis_backend: llm` or `--backend llm` to use the configured
Ollama model (`llama3.1:8b`); it forces JSON, validates + retries, and **falls back to the
rule engine** on any failure — same safety net as the edge SLM.

## Quick start — Phase 5 (the digital twin + dashboard)

The twin makes the whole system **observable and interactive**. The dashboard runs the
entire chain (sim → edge → central → state mirror) **in one process with no broker** and
renders live per-machine panels, a message timeline, the central diagnosis, a scorecard,
and fault-injection buttons (spec 05).

```bash
python3 -m twin.dashboard        # then open http://localhost:8077 and click "▶ Start twin"
```
The same page is the **control panel**: pick the active **use case** (spec 08) and a
**model + triage backend + context export per edge device** (specs 09/10), written back
into the YAML configs (comments preserved). Then **Start twin** and click **inject** on a
machine to watch the cause → triage → escalation → diagnosis → control chain unfold, with
time-to-detect on the scorecard.

Headless checkpoint (no browser, no broker) — injects a fault and asserts the mirror
reflects it with a sensible time-to-detect, writing `twin/state.json`:
```bash
python3 -m twin.selftest --use-case factory     # or: --use-case home
```
Live over MQTT instead of the in-process engine (with a broker + sim/edge/central running):
```bash
python3 -m twin.run_twin --use-case factory     # mirrors factory/# → twin/state.json
```

## Quick start — Phase 6 (Docker Compose)

The honest edge topology: **one process per container** — broker, two simulators, two edge
agents, the central node, the MQTT state mirror, and the dashboard — brought online with one
command (spec 06).

```bash
docker compose up --build            # factory; then open http://localhost:8077
docker compose -f docker-compose.home.yml up --build   # smart-home topology
```
In compose the dashboard runs in **observe mode**: it reads the live state from the mirror's
shared volume and the **inject/clear buttons publish to the simulators' control topics over
MQTT** (no in-process engine) — so what you see is the real containerized system. Containers
find the broker via `MQTT_HOST=mosquitto` (the `connect()` env override; configs still say
`localhost` for local runs).

Triage/diagnosis default to the **rules** backends, so the stack comes up with **no Ollama
needed**. To use the models from a container, set the device/central `*_backend` to `slm`/`llm`
and point it at the host: `OLLAMA_HOST=host.docker.internal:11434` (Ollama on the Windows/host
machine). Requires the Docker Desktop engine running.

## Phase 7 — experiments & hardening

All broker-free and deterministic (the experiment/resilience harnesses drive the twin on a
**virtual clock**, so they run fast with no sleeping):

```bash
# Detection-sensitivity sweep + correlation — tune thresholds, compare backends:
python3 -m experiments.run_scenarios --use-case factory
python3 -m experiments.run_scenarios --use-case factory --backends rules,slm --severities 0.2,0.5,1.0

# SLM size/quality vs. latency on the real edge prompt (needs Ollama):
python3 -m experiments.bench_models --models llama3.2,qwen2.5,llama3.1:8b --runs 3

# Resilience — kill central/edge mid-run; edges keep triaging fire-and-forget:
python3 -m experiments.resilience --use-case factory
```

### Reproducible benchmark reports

Every `run_scenarios` run writes `experiments/results/<UTC-timestamp>/` with a
`manifest.json` (git SHA, Ollama model digests, seed, scenario config) and `raw.jsonl`
(one record per cell), so a number can always be traced back to the commit and weights
that produced it. `experiments/report.py` renders a results directory as Markdown:

```bash
python3 -m experiments.run_scenarios --use-case factory --seed 1234   # writes a timestamped run
python3 -m experiments.report experiments/results/baseline            # render the checked-in run
python3 -m experiments.report experiments/results/baseline --diff experiments/results/<other>
```

`--diff` compares two runs ignoring timing-only fields (`created_utc`, `wall_ms`), so a
same-seed re-run is provably identical. The checked-in reference run lives in
[`experiments/results/baseline/`](experiments/results/baseline/) and renders exactly this:

<!-- BEGIN baseline-report (generated: python3 -m experiments.report experiments/results/baseline) -->
### Benchmark — use case `factory`, seed `1234`

Commit `6aeb2c51a2d0` (dirty) · 14 cells · severities [0.1, 0.2, 0.3, 0.5, 0.7, 1.0]

| backend | model | escalation precision | recall | mean time-to-diagnosis | prompt tokens/decision |
|---|---|---|---|---|---|
| rules | rules | 100.0% | 41.7% | 1.4s | 353 |

| backend | machine | fault | detection threshold |
|---|---|---|---|
| rules | cnc_mill | bearing_wear | 0.5 |
| rules | hydraulic_pump | seal_leak | 0.7 |

| backend | correlation scope | devices |
|---|---|---|
| rules | line_wide | edge-01, edge-02 |
<!-- END baseline-report -->

Escalation precision/recall use the control cells (same machine, no fault injected) as the
negative class; "prompt tokens/decision" is a deterministic ~4-chars/token estimate of the
window prompt each triage would send, so rules and SLM backends are comparable without a
live model.

### CI

`.github/workflows/ci.yml` runs four gates on every push and pull request:

| job | what it gates |
|---|---|
| `lint` | `ruff` + `mypy` over `common/`, `edge/`, `central/` (config in `pyproject.toml`) |
| `unit` | `pytest` with a coverage floor, `USE_CASES.md` freshness, and the broker-free harness self-tests |
| `smoke` | `docker compose up` on the factory stack, then `scripts/smoke_compose.sh` |
| `integration` | the `-m integration` tests against a live Mosquitto container |

`smoke` is the one that was missing: it brings the Compose stack up, waits on the twin
dashboard's unauthenticated `/healthz`, injects one canned fault, and asserts that the
escalation reached `central/` and produced a diagnosis — then tears everything down.
Triage and diagnosis run on the rule backends, so nothing pulls a model and the run stays
inside five minutes. Run it yourself with `scripts/smoke_compose.sh`.

The coverage floor can be re-derived without `pytest-cov` using the stdlib:
`python3 scripts/measure_coverage.py --min 60`.

**Hardened broker (auth + TLS).** Generate secrets, then layer the secure overlay:
```bash
scripts/gen_broker_secrets.sh                         # self-signed CA + server cert + docker/passwd
MQTT_USERNAME=twin MQTT_PASSWORD=twinpass \
  docker compose -f docker-compose.yml -f docker-compose.secure.yml up --build
```
This switches Mosquitto to a TLS-only listener (8883, no anonymous, password file). Every
service connects with **verified** TLS + credentials via the `mqtt_helpers` env overrides
(`MQTT_TLS`, `MQTT_CA`, `MQTT_USERNAME`/`MQTT_PASSWORD`) — all off by default so local runs
stay plaintext/anonymous. Certs and the password file live in `docker/` and are gitignored.

**Dashboard security & metrics (specs 14 + 16).** The dashboard binds `127.0.0.1` by default
(`DASHBOARD_BIND=0.0.0.0` to expose it, which auto-generates an auth token). When a token is
set, **every** endpoint requires it — open the page once as `http://host:8077/?token=…` (the
page keeps it in sessionStorage; it is never embedded in unauthenticated HTML). Mutating
endpoints additionally require a CSRF header, and model writes are validated against the
Ollama tag charset + installed models. Structured logs
(`DT_LOG_LEVEL`) correlate the escalation→diagnosis→control chain by `msg_id`, and `GET
/metrics` exposes Prometheus counters including the **model-fallback rate** (SLM/LLM → rules)
and call latency. Every bus message carries a `schema_version`.

**Control-loop safety & liveness (spec 16).** Central→edge threshold pushes are computed
from each device's **configured baseline** (carried in the escalation), clamped to a push
floor, published only after passing an **actuation envelope** validator (a hallucinated
LLM update is dropped and counted, never applied), and expire after a TTL (`push_ttl_s`,
default 300 s) — no permanent hyper-sensitivity after an episode. Every MQTT client sets a
retained **Last Will** (`state: OFFLINE`) so a dead node is visibly offline; the twin also
marks machines **stale** when telemetry stops. Configs are validated at startup
(`common/config_check.py`), and the dataset exporter grew `--holdout-severities`,
`--balance-normal`, and `--min-separation` for honest fine-tuning splits.

## Phase 3.5 — fine-tuning the edge SLMs (optional, spec 07)

When the base SLM under-performs (the benchmark shows `llama3.2` mis-calling anomalies),
fine-tune a small per-asset adapter. The dataset export and evaluation run **now, no GPU**;
QLoRA training needs a GPU. Full workflow in [`finetune/README.md`](./finetune/README.md).

```bash
# 1. Export a per-asset instruction dataset from the twin (exact edge prompt → ground-truth verdict):
python3 -m finetune.export_dataset --edge-config config/edge-01.yaml --sim-config config/mill.yaml
# 2. (GPU) QLoRA train + export a GGUF adapter, then: ollama create cnc_mill-triage -f finetune/Modelfile.mill
# 3. Evaluate base vs tuned on the held-out test split (precision/recall, false-alarm, JSON validity):
python3 -m finetune.evaluate --asset cnc_mill --models llama3.2,cnc_mill-triage --limit 60
```
Promotion is config-only: set the edge `model:` to the tuned model. The rule fallback still
applies if it ever emits invalid JSON.

## Watch the edge SLMs (spec 10)

Each device's SLM triage can export its exact prompt + verdict as a **Context Visualizer**
`state.json`, so you can watch its context window in the
[context_window](../context_window) app:
```bash
# Export this device's context each triage (or set context_window.enabled via the dashboard):
python3 -m edge.selftest --backend slm --cv-export \
  --edge-config config/edge-01.yaml --sim-config config/mill.yaml
# → writes twin/cv_states/edge-01.json

# Point the Context Visualizer at the export dir and load that file (one panel per device):
cd ../context_window/backend
ALLOWED_PATHS=$(cd ../../DT-EdgeComputing && pwd)/twin/cv_states \
  .venv/bin/uvicorn main:app --port 8000
```

### Available faults
| Use case | Machine | Faults |
|----------|---------|--------|
| 1 | `cnc_mill` | `bearing_wear`, `tool_breakage` |
| 1 | `hydraulic_pump` | `seal_leak`, `intake_blockage` |
| 2 | `hvac` | `refrigerant_leak`, `short_cycling`, `fan_motor_wear` |
| 2 | `ev_charger` | `connector_overheat`, `grid_brownout`, `charge_fault` |

## Tests (spec 11)

```bash
pip install -r requirements-dev.txt
pytest                       # unit suite — no broker, no Ollama (integration self-skips)
pytest -m integration        # broker path: start Mosquitto first (tests/test_integration_mqtt.py)
```
CI (`.github/workflows/ci.yml`) runs the suite plus the resilience/selftest harnesses on every
push, and the integration tests against a live Mosquitto service.

## Layout
```
sim/        physical-process simulator (spec 01)
edge/       edge agent — rules + Ollama SLM (specs 02, 09, 10)
central/    central node — correlation + diagnosis + control push (spec 03)
twin/       state mirror + engine + dashboard + cv_states/ (specs 05, 08–10)
common/     MQTT helpers, in-proc bus, cv_export.py (specs 04, 05, 10)
config/     per-device YAML configs + usecases.yaml / active.yaml
specs/      design specifications (00–10 build; 11–16 improvements from CRITICISMS.md)
experiments/ scenario sweep + model benchmark + resilience harnesses (phase 7)
finetune/   dataset export + QLoRA + eval + Modelfiles (spec 07, phase 3.5)
tests/      pytest suite + opt-in broker integration test (spec 11)
scripts/    gen_broker_secrets.sh (phase 7 broker auth+TLS)
assets/     architecture-matched stock imagery
Dockerfile  docker-compose.yml  docker-compose.home.yml  docker-compose.secure.yml  docker/
```

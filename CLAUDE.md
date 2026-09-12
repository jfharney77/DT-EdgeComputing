# CLAUDE.md — DT-EdgeComputing

Guidance for AI agents working in this repo. (`AGENTS.md` is an identical copy for
tool-agnostic agents.)

## What this project is
A **digital twin of a hierarchical edge-LLM system**: two edge devices each run a
small language model (SLM) to triage one device, coordinate peer-to-peer, and
escalate hard cases to a central device running a large language model (LLM). It is
an educational/simulation project (no real hardware). Two domains share one
architecture:

- **Use Case 1 — Factory** (`USE_CASE.md`): CNC mill + hydraulic pump → plant supervisor.
- **Use Case 2 — Smart home** (`USE_CASE_2.md`): heat-pump HVAC + EV charger → home energy hub.
- **Fine-tuning variants** (`USE_CASEalt.md`, `USE_CASE_2alt.md`): scenarios that
  justify fine-tuning the edge SLMs; specified in `specs/07`.

Read `README.md` first, then `USE_CASE.md`, then `specs/` (00–07), then `ARCHITECTURE.md`.

## Architecture (3 tiers, MQTT bus)
`physical-process simulator → edge agent (SLM) → central agent (LLM)`, all over an
MQTT broker (Mosquitto). Patterns: edge→central escalation, central→edge control
push, edge↔edge peer (factory: sensitize; smart home: load-shed). See
`ARCHITECTURE.md` (Mermaid diagrams) and `specs/00`.

## Repo layout
```
sim/        physical-process simulator (spec 01)        — Phase 1 ✅
edge/       edge agent: rules + Ollama SLM (specs 02,09,10) — Phase 2,3 ✅
central/    central node: correlation + diagnosis + control push (spec 03) — Phase 4 ✅
twin/       state mirror + in-proc engine + dashboard (specs 05,08–10) — Phase 5 ✅
finetune/   dataset export + QLoRA + eval + Modelfiles (spec 07) — Phase 3.5 ✅
experiments/ scenario sweep + model benchmark + resilience harnesses — Phase 7 ✅
common/     mqtt_helpers.py, topics.py, inproc_bus.py, cv_export.py (specs 04,05,10)
config/     per-device + central YAML + usecases.yaml/active.yaml
specs/      00–10 build specs; 11–16 improvement specs (all built)
docker*     Dockerfile + compose (factory/home/secure) + docker/ — Phase 6 ✅
assets/     architecture-matched stock images + ASSETS.md
```

## Status (roadmap = `specs/06`)
- ✅ **Phase 1** — simulator: `sim/` (sensors + injectable faults, 4 machines)
- ✅ **Phase 2** — edge agents (rule-based triage): `edge/`
- ✅ **Phase 3** — Ollama SLM behind the verdict interface: `edge/slm.py` (JSON-mode via
  stdlib urllib, validate+retry, **rule fallback preserved**). Opt-in via
  `triage_backend: slm` or `--backend slm`.
- ✅ **Phase 4** — central node: `central/` (correlation window → diagnosis → control
  push + ack + diagnosis record). `central/llm.py` = Ollama diagnoser (`llama3.1:8b`) +
  deterministic `rule_diagnose` fallback; opt-in via `diagnosis_backend: llm`/`--backend llm`.
- ✅ **Phase 5** — digital twin: `twin/state.py` (state mirror + scorecard),
  `twin/engine.py` (whole chain wired in-process via `common/inproc_bus.py`, no broker),
  `twin/dashboard.py` (live panels + timeline + central + scorecard + fault buttons, plus
  the spec-08/09/10 selectors), `twin/run_twin.py` (live MQTT mirror). Verify broker-free:
  `python3 -m twin.selftest --use-case factory`.
- ✅ **Phase 6** — Docker Compose: `Dockerfile` (one image, all services),
  `docker-compose.yml` (factory) + `docker-compose.home.yml` (home), `docker/mosquitto.conf`.
  One process per container; `docker compose up --build` → dashboard on :8077.
- ✅ **Phase 7** — experiments & hardening (`experiments/`): `run_scenarios.py`
  (sensitivity sweep + correlation), `bench_models.py` (SLM latency/quality), `resilience.py`
  (kill central/edge mid-run). Hardening: broker auth + TLS via `mqtt_helpers` env,
  `docker/mosquitto-secure.conf`, `docker-compose.secure.yml`, `scripts/gen_broker_secrets.sh`.
- ✅ **Phase 3.5** — fine-tuning tooling (`finetune/`, spec 07): `export_dataset.py`
  (twin → per-asset instruction JSONL, ground-truth labels, seed-split), `evaluate.py`
  (base vs tuned on held-out test: precision/recall, false-alarm, JSON-validity, latency),
  `train_qlora.py` (Unsloth QLoRA recipe — needs GPU), `Modelfile.{mill,pump,hvac,evse}`,
  `finetune/README.md`. Export + eval run with no GPU; training/promotion documented.
- **Roadmap Phases 1–7 + 3.5 all built**, plus improvement specs 11–16 (spec 16 = the
  round-2 review, `CRITICISMS.md` §0: control-loop safety, validated actuation, liveness,
  dashboard token integrity, config validation, dataset hygiene, self-describing UI).

## Central node design notes (spec 03)
- Same transport-agnostic pattern as the edge: `CentralAgent(cfg, publish, clock,
  diagnose)` with injected `publish` + pluggable `diagnose`; MQTT only in
  `run_central.py`; broker-free `central/selftest.py`.
- **Correlation** = a `correlation_window_s` deque of recent escalations; an escalation
  from another machine within the window + a shared subsystem (`machine_relationships`)
  ⇒ `scope: line_wide`. De-dupes by `msg_id` (edges re-escalate on cooldown).
- **Control loop**: the edge escalation now carries `implicated` (most-deviant sensor +
  its active alarm/direction) and `active_thresholds`, so central can tighten a concrete
  threshold. Central publishes the flat `{sensor: value}` shape the edge `on_control`
  already applies. Verified end-to-end in the self-test (edge.pushed updates).

## Twin design notes (spec 05)
- **`TwinState`** is transport-agnostic: `apply(topic, payload)` classifies by topic
  suffix (`/telemetry`, `/status`, `/escalation`, `/peer/alert`, `/control/`,
  `/central/diagnosis`) and keys machines by the payload's `machine` field (NOT the topic
  segment — pump telemetry is `factory/pump/telemetry` but machine is `hydraulic_pump`).
  Scorecard times use an injected clock; reuses `edge.rules.compute_trends`.
- **`TwinEngine`** wires sim+edge+central+TwinState through **`common/inproc_bus.py`** (a
  tiny MQTT-style pub/sub with `+`/`#` matching, synchronous + re-entrant). A daemon thread
  steps the sims; this is the broker-free demo path the dashboard drives. Live deployments
  still use MQTT (`twin/run_twin.py`).
- The dashboard holds one global `_engine` (lock-guarded; the HTTP server is threaded).
  Fault injection calls `sim.inject` directly — no control-topic round-trip in demo mode.

## Docker / compose notes (spec 06)
- **One image** (`Dockerfile`) for every service; each compose service picks a module via
  `command:`. Triage/diagnosis default to **rules**, so `docker compose up` needs no Ollama.
- **MQTT host**: `mqtt_helpers.connect()` honors `MQTT_HOST`/`MQTT_PORT` env (configs keep
  `localhost`). Compose sets `MQTT_HOST=mosquitto` on every app service.
- **Dashboard in compose = observe mode** (`MQTT_HOST` set): `/api/state` reads the shared
  `TWIN_STATE_FILE` (written by the `twin` mirror container to a named volume), and fault
  buttons publish to each sim's `control_topic` over MQTT (looked up from the sim configs)
  instead of running an in-process engine. Local runs (no env) keep the in-proc demo engine.
- Compose validated with `docker compose config`; a full `up` needs the Docker engine
  running (not available in this WSL distro — Docker Desktop must be started).

## Security & observability (spec 14)
- **Structured logging + metrics** live in `common/obs.py` (`get_logger`, `metrics`). Model
  fallbacks (SLM/LLM→rules) and latency are counted there, surfaced in the twin snapshot
  `metrics` and the dashboard `GET /metrics` (Prometheus). Don't `print()` or swallow model
  failures — log at WARNING and `obs.metrics.incr(...)`.
- **Messages carry `schema_version`** (`topics.MESSAGE_SCHEMA_VERSION`); `topics.schema_ok`
  flags an unknown major. Stamp it on any new bus payload.
- **Dashboard is least-privilege**: binds `127.0.0.1` (`DASHBOARD_BIND` to change; non-local
  auto-generates a token), mutating POSTs require the `X-Requested-With: dashboard` CSRF
  header + `DASHBOARD_TOKEN` when set (injected into the page as `__DASH_TOKEN__`).
- **Secure compose verifies TLS** by default (server cert SAN=mosquitto + trusted CA);
  `MQTT_TLS_INSECURE=1` is opt-in only.

## Control-loop safety & liveness (spec 16)
- **Threshold pushes can't ratchet.** Escalations carry `baseline_thresholds` (the
  configured rules); `central/llm.rule_diagnose` tightens relative to THOSE (never the
  effective/pushed value), clamped to `diagnosis.PUSH_FLOOR` (0.7 × baseline). Every push
  carries `ttl_s` (central `push_ttl_s`, default 300); the edge reverts on expiry (purged
  in `_effective_rules`) and honours `{sensor: null}` = explicit revert. Preserve all
  three properties (no-ratchet / floor / TTL) when touching the control loop.
- **Actuation envelope** (`common/diagnosis.validate_updates` + `in_envelope`): central
  publishes only validated updates (right device, sensor in that device's escalation
  baselines, finite number, inside the envelope — rejects counted in
  `central_updates_rejected_total`); the edge independently re-checks in `on_control`
  (per-rule `push_floor:` overrides the band). Model output must never actuate unvalidated.
- **Liveness:** every MQTT runner sets a retained Last Will via
  `mqtt_helpers.connect(..., will=(topic, topics.offline_payload(...)), retry_s=120)` and
  publishes the same OFFLINE on clean shutdown; `TwinState` marks machines
  `stale` after `stale_after_s` (default 10 s) of no telemetry and renders `OFFLINE`
  status. `retry_s=0` (default) keeps connect fail-fast — the integration test's skip
  probe depends on that.
- **Dashboard token (R4):** when `DASHBOARD_TOKEN` is set (or auto-generated), ALL
  endpoints require it (header `X-Auth-Token` or `?token=`, compared with
  `hmac.compare_digest`); it is never injected into the page — the operator opens
  `/?token=…` once and the page keeps it in sessionStorage. Model writes must match
  `MODEL_RE` and (when Ollama answers) an installed model.
- **Config validation (R5):** `common/config_check.py` (`check_edge/check_sim/check_pair`)
  runs in every entrypoint; `check_pair` enforces edge rules ⊆ sim sensors. Unknown
  schema-major messages are **dropped** by `on_control`/`on_escalation`/`on_peer`.
- **Peer cap:** continuous peer chatter is ONE episode capped at `peer_max_s` (120 s);
  a new episode needs a quiet gap ≥ `peer_cooldown_s`.
- **Dataset hygiene:** `finetune/export_dataset.py` has `--holdout-severities` (excluded
  from train seeds), `--balance-normal` (default on), `--min-separation` (drop fault
  windows indistinguishable from a paired no-fault run). SLM/LLM invalid-JSON retries
  append a corrective turn — never resend identical messages at temperature 0.
- **UI is self-describing (R8):** every control/metric in `twin/static/index.html` has a
  plain-language `title=` tooltip; the intro/legend panel and FAULT_INFO map explain the
  demo; keep user-facing strings free of spec numbers (tested in `test_spec16.py`).

## Experiments / hardening notes (phase 7)
- The harnesses drive `TwinEngine` on an **injected virtual clock** + `step_once()` (no
  thread, no sleeping) → fast + deterministic. `TwinEngine(use_case, clock=lambda: t)`
  shares the clock with the state mirror, edges, central, **and the simulators** (spec 13),
  so ramp-onset faults advance under virtual time. `MachineSimulator(cfg, clock=...)` too.
- `TwinState` is **thread-safe** (spec 13 R1): `apply()`/`snapshot()` run under a lock so the
  engine thread and the dashboard's HTTP thread can't interleave. `InProcBus` isolates each
  subscriber's exceptions so one failure doesn't abort delivery.
- `InProcBus.unsubscribe(cb)` 'kills' a node; it compares with `==` (bound methods are `==`
  but never `is`, so a freshly re-bound `obj.method` still matches — earlier `is` bug).
- Security env (`mqtt_helpers.connect`): `MQTT_USERNAME/PASSWORD`, `MQTT_TLS`, `MQTT_CA`,
  `MQTT_TLS_INSECURE`; TLS defaults the port to 8883. All off by default. Secrets
  (`docker/certs/`, `docker/passwd`) are generated by `scripts/gen_broker_secrets.sh` and
  gitignored — never commit them. paho-mqtt isn't installed in WSL, so the TLS/auth path is
  verified by review + `docker compose config`, not a live connect here.

## New capabilities (specs 08–10)
- **Use-case + model selection** is config-driven: `config/usecases.yaml` registry +
  `config/active.yaml` marker; the dashboard edits `model:`/`triage_backend:` lines in
  place (comments preserved). Adding a use case = a registry entry, no code.
- **Context Visualizer:** each SLM triage can export `twin/cv_states/{device_id}.json`
  (system+window+verdict) for `/home/john/fable5/context_window` — point its loader at
  the dir with `ALLOWED_PATHS`. `common/cv_export.py` is a vendored copy; keep it in sync.
- **Ollama on WSL:** `edge/slm.py` autodetects the Windows-host gateway; models are NOT
  installed in WSL. `model:` must name something from `ollama list` (e.g. `llama3.2`,
  not the spec's illustrative `llama3.2:3b`).

## How to run / verify (no installs, no broker)
Both phases have a **stdlib-only path** used for verification:
```bash
# Phase 1 — simulator dry run
python3 -m sim.run_simulator --config config/mill.yaml --dry-run --ticks 5

# Phase 2 — edge agent self-test (sim→agent in-process; prints NORMAL→WATCH→ANOMALY)
python3 -m edge.selftest --edge-config config/edge-01.yaml --sim-config config/mill.yaml
```
Device pairs: `edge-01`/`mill`, `edge-02`/`pump`, `edge-hvac`/`hvac`, `edge-evse`/`ev_charger`.

Full MQTT path needs `pip install -r requirements.txt` (paho-mqtt, pyyaml) + a
broker (`docker run -d --name mosquitto -p 1883:1883 eclipse-mosquitto`). See README.

## Key conventions / design choices (follow these)
- **Pure stdlib for core logic.** Simulator + rules use only stdlib (random, math,
  statistics). `paho-mqtt` is imported **lazily** so dry-run/self-test need no installs.
  Do not add numpy/heavy deps to the core paths.
- **Transport-agnostic agents.** `EdgeAgent` takes an injected `publish(topic,
  payload, qos, retain)` and exposes `on_telemetry/on_control/on_peer`. MQTT wiring
  lives only in `run_edge.py`; tests inject a fake publish. Preserve this so things
  stay testable without a broker.
- **Config-driven engines.** Adding a machine/appliance = a new YAML config (+ fault
  profiles in `sim/faults.py` if it has new failure modes). No engine edits.
- **One verdict schema** across rules and SLM:
  `{state: NORMAL|WATCH|ANOMALY, confidence, summary, suspected_cause, recommend_escalate}`.
  Defined once in `common/verdict.py` (spec 12); the central diagnosis schema in
  `common/diagnosis.py`. **Shared core (spec 12):** `common/ollama.py` (the one Ollama HTTP
  client), `common/prompts.py` (edge prompt = train==inference), `common/jsonio.py` (atomic
  writes). Do not re-implement these per module or import `_`-private names across packages.
- **`_ground_truth`** is emitted by the simulator on every sample (active fault +
  severity). The edge agent must IGNORE it (strip before any model sees it); it's
  only for dashboards/eval and for generating fine-tuning labels (spec 07).
- **Topics** derive from a configurable `root` (`factory` | `home`) via
  `common/topics.py`. Verify with `mosquitto_sub -t '{root}/#' -v`.
- **Always verify changes** by running the relevant dry-run/self-test and reporting
  real output. Match the existing code style (concise, commented, stdlib-first).

## Physical realism (spec 15)
- Fault effects take `(sev, machine, clean_values, workload)` and may be **non-linear /
  load-coupled** (e.g. `bearing_wear` vibration ∝ sev^1.5, `motor_temp` couples to load).
- Extra realism sensors: `bearing_env` (mill, bearing-envelope health index), `high_side_pressure`
  + `superheat` (hvac — separate a refrigerant leak from short-cycling), `terminal_temp`
  (evse — internal vs the IEC-limited touch `connector_temp`). Update the matching edge
  `rules:` when adding sensors. Hydraulic pump runs at realistic ~180 bar (not ~8).
- **Sensor imperfections** (`imperfections: {enabled, bias_std, drift_step, dropout_prob}` in a
  sim config) add bias/drift/dropouts — off by default; see the commented block in `config/mill.yaml`.

## Known wrinkles / gotchas
- **Topic namespace mismatch:** smart-home telemetry publishes under `home/...` but
  fault injection still uses the shared `factory/sim/control/{machine}` prefix
  (`sim/inject_fault.py` hard-codes it). Documented in `specs/04`. Doesn't affect
  Phase 2; unify under one `{root}` when convenient.
- **Self-test severities** are tuned per machine in `edge/selftest.py` (`SCENARIO`)
  so faults pass cleanly through WATCH before ANOMALY (workload coupling raises some
  baselines). If you add a machine, add its scenario row.
- Verification so far is via the in-process self-tests, **not** a live broker run.

## Improvement spec 2026-09-11 (all five built)
- **Reproducible benchmarks.** `experiments/run_scenarios.py` records every run to
  `experiments/results/<UTC-stamp>/` (`manifest.json` with git SHA + Ollama digests +
  seed + scenario config, and `raw.jsonl`); `experiments/report.py` renders it, and
  `--diff` proves two same-seed runs differ only in timing fields. The checked-in
  reference run is `experiments/results/baseline/` and README quotes its render verbatim
  (a test fails if that goes stale). Use `TwinEngine(seed=...)` for a pinned run.
- **SLM fail-safe.** `edge/slm.py` carries an `SlmBreaker`: per-call deadline
  (`slm.timeout_s`, default 8 — read per call, so it is tunable at runtime), N consecutive
  deadline misses or unreachable calls open the circuit, triage falls to the rule agent
  with **no model call at all**, and one probe is let through every `slm.retry_after_s`.
  The agent announces transitions on `{root}/{device}/degraded` (retained) and stamps
  `degraded` on status; the dashboard shows a RULES ONLY badge. Never put a model call on
  the control loop without a deadline and a fallback.
- **Message contracts.** Every bus payload is a Pydantic model in `common/messages.py`
  with a `schema_version`; publish via `common.bus.publish`, consume via
  `common.bus.consume` (which rejects an unknown schema major or a contract violation
  loudly). **Do not hand-roll a payload dict** — `tests/test_message_contracts.py` scans
  for it, and pins every JSON schema to `tests/snapshots/message_schemas.json`. Refresh
  deliberately: `python -m tests.test_message_contracts --update-snapshot`. This is the
  one place a non-stdlib import (pydantic) sits on the core path.
- **Scenarios.** `config/scenarios/<name>.yaml` is the single source of truth for a
  domain; `common/scenarios.py` loads it and `registry()` returns the shape the engine and
  dashboard already consumed. Sensors and failure modes are **derived** from the sim
  configs and `sim/faults.py` — never restate them. `USE_CASES.md` is generated
  (`scripts/render_use_cases.py`); the four `USE_CASE*.md` files and `config/usecases.yaml`
  are superseded (see `DEFERRED_ACTIONS.md`). Every runner takes `--scenario NAME`.
- **CI.** Four jobs: `lint` (ruff + mypy, config in `pyproject.toml`), `unit` (pytest with
  a coverage floor + doc freshness + harness self-tests), `smoke`
  (`scripts/smoke_compose.sh` against the Compose stack, waiting on the dashboard's
  unauthenticated `/healthz`), `integration`. The compose dashboard now binds `0.0.0.0`
  with a token — it was previously binding `127.0.0.1` inside its container, which made
  the published `:8077` dead.

## Environment
WSL2, Python 3.12. `pyyaml` installed; `paho-mqtt`/`numpy` are NOT. Docker is
available (Windows host). Ollama (for Phase 3+) may run on the Windows host — see
the user's `ollama-wsl` skill.

# CRITICISMS.md

A critical review of DT-EdgeComputing from two expert lenses, gathered to seed an
improvement spec. Nothing here is a blocker for an educational/simulation project — the
architecture is deliberately stdlib-first and demo-oriented — but each item is a real gap
between *this* build and a production-credible one. Items are tagged **[P1]–[P3]** by
suggested priority.

Two reviewers:
1. **Software architecture critic** — structure, correctness, testability, security.
2. **Manufacturing / process-engineering critic** — are the simulated assets, sensors,
   faults, and thresholds physically realistic? (Web-researched, sources at the bottom.)

---

## 1. Software architecture critique

### 1.1 Testing & verification
- **[P1] No automated test suite or CI.** "Verification" is a set of `*/selftest.py`
  scripts that `print("PASS/FAIL")`; nothing is collected or asserted by a test runner.
  There is no `pytest`, no CI workflow (`GITHUB_DEPLOYMENT.md` exists but wires no tests),
  and regressions are caught only if a human re-runs the right selftest. → Convert the
  selftests into `pytest` cases with real `assert`s; add a CI job that runs them plus the
  experiment/resilience harnesses on every push.
- **[P1] The live MQTT path has never been run end-to-end.** Every checkpoint uses the
  broker-free in-process path (`selftest`, `TwinEngine`). `run_edge`/`run_central`/
  `run_twin`/`run_simulator` over a real broker, and `docker compose up`, are unexercised
  (no broker/engine in the dev env). That is a large untested surface — the demo path and
  the "real" path can diverge (they already do around the sim control-topic prefix). → Add
  an integration test that spins up Mosquitto (testcontainers or a CI service) and runs one
  full chain.

### 1.2 Duplication & coupling
- **[P1] The verdict schema is enforced by convention, not code.** The
  `{state,confidence,summary,suspected_cause,recommend_escalate}` schema and its
  parse/validate logic are re-implemented in `edge/rules.py`, `edge/slm.py`
  (`_coerce_verdict`), `central/llm.py` (`_coerce`, a *different* schema), and
  `finetune/export_dataset.py`. There is no single `common/verdict.py`. Schema drift will
  fail silently. → Centralize the schema + validator (dataclass/pydantic) and reuse it.
- **[P2] Cross-module use of private (`_`-prefixed) functions.** `central/llm.py` imports
  `edge.slm._call_ollama`; `finetune/*` import `slm._system_prompt/_render_window/
  _coerce_verdict`; `twin/state.py` imports `common.cv_export._atomic_write_json`;
  `edge_agent` uses `rules._sensor_state`. Private internals are the de-facto public API
  across package boundaries. → Promote the shared bits to public modules: `common/ollama.py`
  (one HTTP client: host resolution, JSON-mode call, retries, timeouts), `common/jsonio.py`
  (atomic write), `common/prompts.py`.
- **[P2] `common/cv_export.py` is a vendored copy** of the file in the `context_window`
  repo. It can silently drift from its source. → Pin/version it, or depend on it as a
  package, and add a check that the copy matches upstream.
- **[P2] Runner boilerplate is copy-pasted** across `run_edge/run_central/run_simulator/
  run_twin` (argparse + connect + subscribe + `signal.pause`). → Extract a small runner
  harness.

### 1.3 Concurrency & correctness
- **[P1] Data race in the dashboard.** `TwinEngine` mutates `TwinState` on its background
  thread while the HTTP handler calls `state.snapshot()` on another thread with **no lock**.
  `snapshot()` iterates dicts/deques that the engine thread is writing → possible
  "dict changed size during iteration" / torn reads under load. → Guard state read/write
  with a lock (or hand the HTTP side an immutable copy produced under the lock).
- **[P2] `InProcBus` delivery is synchronous, re-entrant, and unisolated.** One subscriber
  raising aborts the whole `publish` chain (no per-subscriber try/except), delivery order is
  load-bearing, and `retained` grows unbounded. Fine for the demo, fragile as a dependency
  of the experiment harnesses. → Isolate subscriber exceptions; document/limit re-entrancy.
- **[P2] Simulator determinism leaks wall-clock.** `MachineSimulator` uses
  `time.monotonic()` for the workload cycle and fault ramp, so spec-01's "deterministic
  given a seed" is only partly true, and **ramp-onset faults don't work under the virtual
  clock** (the harnesses had to use `immediate`). → Make the sim take an injected clock/tick
  so runs are fully reproducible and ramps are testable.

### 1.4 Config & schema hygiene
- **[P2] No config validation.** YAMLs are `safe_load`ed and accessed with `cfg["..."]`; a
  typo surfaces as a `KeyError` deep inside a handler. → Validate configs against a schema
  at load (pydantic/jsonschema) with clear errors.
- **[P2] The dashboard rewrites YAML by regex line-editing** (`_set_top_scalar`,
  `_set_cv_enabled`). This is brittle (multi-line values, quoting, colons-in-comments,
  nested keys beyond the one special-cased). → Use a round-tripping YAML lib (ruamel.yaml)
  or a dedicated settings store separate from the hand-written configs.
- **[P3] No message/schema versioning.** MQTT payloads carry no `schema_version`; evolving
  the verdict/escalation shape breaks consumers silently. → Add a version field.
- **[P3] Topic namespace still split.** Smart-home sims publish telemetry under `home/…`
  but accept fault injection under `factory/sim/control/{machine}` (documented wrinkle). →
  Unify under one `{root}`.

### 1.5 Security & operability
- **[P1] The dashboard is unauthenticated and powerful.** It binds `0.0.0.0`, has no
  authn/authz/CSRF, can **rewrite device configs** and (in MQTT mode) **publish control /
  inject faults**. On a shared network that's a foothold. → Add auth + bind to localhost by
  default; treat config-write and fault-injection as privileged.
- **[P2] Hardening defaults are permissive.** The base compose is anonymous + plaintext, and
  the *secure* overlay ships `MQTT_TLS_INSECURE=1` (skips hostname verification). Good for a
  dev demo, but the "secure" profile shouldn't default to insecure TLS. → Provide real cert
  verification as the default in the secure profile.
- **[P2] Observability is `print()` to stderr.** No log levels, no structured logs, no
  correlation of the `msg_id` across escalation→diagnosis→control, and the **model-fallback
  rate** (SLM/LLM failing → rules) is swallowed (`except Exception: pass`) rather than
  surfaced as a metric. → Structured logging + a fallback/latency counter in the scorecard.

### 1.6 Things done well (for balance)
Transport-agnostic agents (injected `publish`, pluggable `classify`/`diagnose`),
stdlib-first core with lazy heavy imports, a genuinely useful broker-free test path, a
consistent config-driven "add an asset = add a YAML" story, and a clean rules-as-fallback
safety net behind every model. The bones are good; the gaps above are mostly about making
the *real* (broker, threaded, multi-tenant, evolving-schema) path as solid as the demo path.

---

## 2. Manufacturing / process-engineering realism critique

The simulator (`sim/machine_simulator.py` + `sim/faults.py` + `config/*.yaml`) models each
sensor as `baseline + cyclic + workload_coupling·workload + gaussian_noise + fault_delta`,
sampled at **1 Hz**, with faults as **linear additive deltas scaled by severity**. That is a
reasonable teaching abstraction, but several specifics are physically off.

### 2.1 Sampling rate can't capture the phenomena it claims to (**[P1]**, cross-asset)
- Telemetry is **1 Hz**. Vibration severity per **ISO 10816/20816** is an RMS of velocity in
  the **10–1000 Hz** band, and bearing-defect and tool-condition monitoring rely on
  **spectral/envelope** features (BPFO/BPFI, acoustic emission at tens–hundreds of kHz).
  A single scalar at 1 Hz cannot represent vibration or acoustic content at all.
- **Tool breakage** (`sim/faults.py:_tool_breakage`) is a **sub-second transient**; at 1 Hz
  it would usually be missed entirely. Real tool-condition monitoring samples spindle
  current/AE at kHz. → Either raise the modeled sampling rate for vibration/acoustic/AE
  channels and model spectral features, or reframe these as pre-computed RMS/health indices
  (and say so explicitly).

### 2.2 Hydraulic pump pressures are ~10–40× too low (**[P1]**, `config/pump.yaml`)
- The pump uses `outlet_pressure` warn **8.0** / alarm **6.5** and `inlet_pressure` ~**1**.
  Industrial hydraulic systems typically run **50–350 bar** (up to 700+ in special cases).
  8 bar is a **lubrication/coolant or low-pressure transfer pump**, not a hydraulic power
  unit. Either relabel it (it's a *lube/coolant* pump) or rescale to realistic hydraulic
  pressures and pick fault deltas accordingly. `_seal_leak` bleeding outlet pressure by
  ~5 units and `_intake_blockage` dropping inlet by ~1.2 are directionally right but
  magnitudes follow the unrealistic base.

### 2.3 CNC spindle thresholds are plausible-but-generic (**[P2]**, `config/mill.yaml`)
- `vibration` warn 2.5 / alarm 3.5 mm/s sits near the **ISO 10816-3 general-machinery**
  Zone B→C boundary (~2.8 / 7.1 mm/s), but **machine-tool spindles need tighter, frequency-
  resolved limits** than general rotating machinery, and finish quality degrades well before
  general-machinery alarm levels. `motor_temp` (warn 72 / alarm 80 °C) and `spindle_load`
  (%) are reasonable. → Cite the spindle class explicitly and note that a real spindle would
  trend bearing-envelope metrics, not a single RMS.

### 2.4 Heat-pump refrigerant modeling is thin but not wrong (**[P2]**, `config/hvac.yaml`)
- `refrigerant_pressure` warn **8.0** / alarm **6.5** bar is a credible **R-410A suction
  (low-side)** value (~115–135 psi ≈ 8–9.3 bar), and a refrigerant leak correctly drops it.
  But real diagnostics need **both** low- and high-side pressures plus **superheat/subcool**;
  one pressure channel can't distinguish undercharge from a metering-device or airflow fault.
  `compressor_temp` 88/95 °C is plausible for discharge-line temp. → Add high-side pressure +
  superheat/subcool if the goal is credible refrigerant-fault triage.

### 2.5 EV charger connector limits slightly exceed the standard (**[P2]**, `config/ev_charger.yaml`)
- `connector_temp` warn **55** / alarm **65 °C**: **IEC 62196-1** caps touchable **metal
  parts at 50 °C** and non-metal at **60 °C** (a 50 K rise limit on terminals). A 65 °C alarm
  on a *touch* surface is already past the standard; internal terminal alarms would be set
  against the rise limit, not an absolute 65. Also, real chargers **derate current
  continuously** with temperature — `_connector_overheat` models a step-ish derate, which is
  coarse. Level-2 power/current bands (warn 4500 W / 18 A) are on the low side but plausible.
  → Distinguish touch-temp vs terminal-temp, and model continuous derating.

### 2.6 Fault physics are linear and uncoupled (**[P2]**, `sim/faults.py`)
- Every fault is `delta = severity · constant` added independently per sensor. Real
  degradation is **nonlinear, path-dependent, and cross-coupled** (e.g., bearing wear shifts
  specific defect frequencies and interacts with load/temperature; refrigerant loss changes
  the whole cycle's operating point). There is also **no sensor drift, calibration error,
  dropouts, or correlated/coloured noise** — real edge data is much messier, which is exactly
  what makes on-device triage hard. → Add non-additive fault signatures and realistic sensor
  imperfections; this also makes the fine-tuning story (spec 07) more meaningful.

### 2.7 Static thresholds vs operating-point (**[P3]**, cross-asset)
- Alarms are fixed scalars. Real limits are **operating-point-dependent** (load, ambient,
  tariff, duty). The `workload_coupling` term is a nod to this, but thresholds don't move
  with it, so a heavily-loaded-but-healthy machine looks the same as a lightly-loaded-but-
  faulty one. → Model load/ambient-normalized baselines (and let the central node push them,
  which the control path already supports).

### Manufacturing verdict
The **directions** of every fault are correct and pedagogically clear, and the smart-home
electrical values (230 V nominal, ~215 V brownout ≈ −6.5%, within EN/ANSI ±10%) are
realistic. The main realism debts are **(a) 1 Hz sampling for vibration/acoustic/AE**,
**(b) hydraulic pressures off by an order of magnitude**, and **(c) linear, decoupled,
noise-free fault physics**. Fixing (a) and (c) would materially raise the credibility of the
whole detection/fine-tuning story.

---

## 3. Toward an improvement spec (suggested groupings)

- **Spec A — Test & CI hardening:** pytest-ify the selftests, add a broker-backed integration
  test, run harnesses in CI. (1.1)
- **Spec B — Shared core extraction:** `common/verdict.py`, `common/ollama.py`,
  `common/jsonio.py`, config validation; kill cross-module private imports. (1.2, 1.4)
- **Spec C — Concurrency & determinism:** lock the twin state, inject a clock into the
  simulator, isolate bus subscribers. (1.3)
- **Spec D — Security & observability:** dashboard auth + localhost bind, real TLS verify in
  the secure profile, structured logging + fallback/latency metrics. (1.5)
- **Spec E — Physical realism:** multi-rate/spectral sensing (or explicit health-index
  framing), realistic hydraulic pressures, dual-side refrigerant + superheat, IEC-correct EV
  temps, non-linear coupled fault signatures + sensor imperfections. (2.1–2.7)

---

## Sources (manufacturing realism)
- ISO 10816-3 vibration severity zones (mm/s RMS): [Vibromera — ISO 10816-3](https://vibromera.eu/glossary/iso-10816-3/), [Acoem — ISO 10816-3 chart](https://acoem.us/blog/other-topics/understanding-the-iso-10816-3-vibration-severity-chart/)
- Industrial hydraulic operating pressures (50–350+ bar): [DirectIndustry — high-pressure hydraulic pumps](https://www.directindustry.com/industrial-manufacturer/high-pressure-hydraulic-pump-242991.html), [Industrial Monitor Direct — 50–400 bar switches](https://industrialmonitordirect.com/blogs/knowledgebase/selecting-50-400-bar-hydraulic-pressure-switches-for-industrial-use)
- EV connector temperature limits (IEC 62196, 50 K rise / 50 °C metal / 60 °C non-metal): [Wikipedia — IEC 62196](https://en.wikipedia.org/wiki/IEC_62196), [EV Engineering — MW charging cables/connectors](https://www.evengineeringonline.com/why-cables-and-connectors-are-engineering-challenges-in-megawatt-ev-charging/)
- R-410A heat-pump operating pressures (low side ~70–140 psi ≈ 5–10 bar; high side ~240–450 psi): [Royal Refrigerants — R410A pressures](https://royalrefrigerants.com/blogs/news/r410a-operating-pressures-a-complete-guide), [Refrigerants Center — R410A charts](https://refrigerantscenter.com/blogs/refrigerant-review/r410a-operating-pressures-charts-readings-and-best-practices)

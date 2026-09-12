# CRITICISMS.md

A critical review of DT-EdgeComputing, gathered to seed improvement specs. Nothing here is
a blocker for an educational/simulation project — the architecture is deliberately
stdlib-first and demo-oriented — but each item is a real gap between *this* build and a
production-credible one. Items are tagged **[P1]–[P3]** by suggested priority.

Two review rounds:
- **Round 1** (software-architecture critic + manufacturing-realism critic) → became
  **specs 11–15**, all implemented. Kept below for the record; items are struck-through
  where addressed, with the one carry-over flagged.
- **Round 2** (§0, Fable 5 review of the post-spec-11–15 codebase, 2026-07-02) → became
  **spec 16**, now **implemented** (P1/P2 items + the R8 usability item; the §0 P3s remain
  spec 16's stretch list). Focuses on what the first round *created or missed*:
  control-loop stability, the model→actuation trust boundary, liveness, and ML-pipeline
  hygiene.

---

## 0. Round 2 — review of the hardened codebase (Fable 5, 2026-07-02)

The first improvement pass fixed the low-level hygiene (shared schemas, locks, virtual
clocks, structured logs, TLS). What remains is *systemic*: the pieces are individually
sound, but the **closed loop they form** — edge escalates → central tightens thresholds →
edge trips earlier → edge escalates again — was never analyzed as a control system, and the
**trust boundaries** between model output, bus messages, and actuation are still implicit.

### 0.1 Control-loop stability (the big one)

- **[P1] The threshold push is a positive-feedback ratchet with no floor, expiry, or
  revert.** The chain: (1) an edge in sustained ANOMALY re-escalates every
  `escalate_cooldown_s` (`edge/edge_agent.py:152-155`); (2) each escalation reports the
  *effective* thresholds — including any previously pushed override
  (`_active_thresholds(eff)`); (3) `central/llm.py:rule_diagnose` proposes
  `alarm × 0.9` of that **already-tightened** value; (4) the edge applies it verbatim and
  its effective warn follows the alarm down (`_effective_rules`). Result: a fault that
  isn't cleared drives the alarm toward zero geometrically (0.9ⁿ), and since `pushed`
  **never expires** — there is no TTL on the edge, no reset message from central, no
  revert on `fault_cleared` — the machine is left permanently hyper-sensitive after the
  episode. One long demo run degrades every touched threshold irreversibly (until process
  restart). **Verified empirically** (virtual-clock `TwinEngine`, `bearing_wear` @ 0.95,
  400 s): the mill's `bearing_env` alarm ratcheted 3.5 → 3.15 → 2.83 → … → **0.35** in 14
  pushes (10× tighter than baseline), and the 0.35 override was still active 120 s after
  the fault was cleared. → Central must tighten relative to the *configured baseline* (not
  the effective value), clamp to a floor (e.g. ≥ 0.7 × baseline), and pushes need a TTL on
  the edge plus an explicit revert when the diagnosis clears.
- **[P1] Model output flows to actuation unvalidated.** `common/diagnosis.py:coerce`
  accepts **any** dict as `threshold_updates` — unknown device ids, unknown sensors,
  non-numeric, negative, or absurd values all pass. `CentralAgent._act` publishes them
  verbatim to any `{root}/control/{device_id}`, and the edge applies any value for a
  sensor it knows (`on_control` checks only `s in self.rules`). An LLM hallucination
  (`{"vibration": 0}`) puts a device into permanent ANOMALY; there is **no sanity envelope
  on the only path where a language model actuates the system**. → Validate updates
  against the escalation's `active_thresholds` (numeric, right device, bounded step,
  correct direction) before publishing; edges should independently reject out-of-envelope
  pushes (defense in depth).
- **[P2] Central collects cross-machine telemetry but never uses it.**
  `CentralAgent.latest_telemetry` is populated from the telemetry wildcard and then never
  passed to `diagnose(...)` — the LLM diagnoses on escalations alone, while the module
  docstring and system prompt claim it sees "recent telemetry snapshots" of the plant.
  Either feed it in (bounded) or delete the subscription and the claim.
- **[P3] Peer reactions are unbounded and unauthenticated.** Any message on
  `{root}/peer/alert` (no schema check, no origin check beyond `from != self`) re-arms
  `_peer_until`; a repeating peer keeps a device sensitized/shedding forever, and each
  `shed_load` message re-publishes a status. Cap the total sensitize/shed duration per
  episode and schema-check peer payloads.

### 0.2 Correctness bugs found in review

- **[P2] `edge/rules.py:compute_trends` crashes on a config mismatch.** If an edge rule
  names a sensor the simulator never emits, `mean(<empty>)` raises `StatisticsError` on
  every triage once the window has ≥ 4 samples. Nothing validates that
  `edge rules ⊆ sim sensors` — the round-1 "no config validation" item (§1.4) was the one
  item specs 11–15 **did not implement**, and this is the concrete crash it allows. →
  Guard the empty case *and* add startup config validation (sensors↔rules cross-check,
  required keys, value ranges).
- **[P2] Scorecard truthiness bug at t=0.** `twin/state.py:62-63` uses
  `if (self.onset_t and self.detect_t)` — with an injected virtual clock starting at
  `0.0`, an onset at exactly `t=0` is falsy and time-to-detect silently reads `None`.
  Must be `is not None` (the codebase's own harnesses start clocks at 0.0).
- **[P2] `CentralAgent._seen` grows without bound** — every escalation `msg_id` is kept
  forever; a long-running central is a slow memory leak. Prune alongside the correlation
  window (it only needs to cover the re-escalation cooldown).
- **[P3] `topics.schema_ok` crashes on a non-integer version** (`int("abc")` →
  `ValueError` inside the handler) — the function meant to make unknown messages safe is
  itself unsafe on malformed input. And every caller ignores its return value, so today it
  is a log line, not a guard.
- **[P3] Overlapping faults are invisible to the scorecard.** `TwinState._on_telemetry`
  starts an episode only when `onset_t is None`; injecting fault B while fault A is active
  is silently attributed to A, and A's `fault_cleared` reset wipes B's tracking. Fine for
  single-fault demos, wrong for the experiment sweeps.
- **[P3] The invalid-JSON retry can't help.** Both SLM and LLM paths retry `coerce`
  failures by resending **identical messages at `temperature: 0`** — a deterministic model
  returns the same bad output. Retry only transport errors, or perturb the retry (e.g.
  append the validation error as a corrective turn).

### 0.3 Security (post-spec-14 gaps)

- **[P1] The dashboard hands its auth token to anyone who asks.** `GET /` substitutes the
  real `DASHBOARD_TOKEN` into `index.html` (`_send_static`, `__DASH_TOKEN__`) for **any
  unauthenticated client**. On a non-local bind the auto-generated token therefore gates
  nothing: fetch `/`, read the token, POST away. All GETs — including `/api/state` (with
  `_ground_truth`), `/metrics`, and the config listing — are likewise unauthenticated.
  → The token must come from the operator's side (query-string once, or auth the GET too);
  never inject it into an unauthenticated page.
- **[P2] YAML injection via the model-write endpoint.** `_set_top_scalar` writes
  `payload["model"]` into the device YAML with naive `"{value}"` quoting; a value
  containing `"` and a newline (valid JSON) injects arbitrary top-level keys (e.g. flips
  `triage_backend` or adds `ollama_host`). There is also no allow-list check against
  `ollama.list_models()`. → Validate the value (charset/allow-list) before writing.
- **[P2] Edge SLM output is prompt-injected into the central LLM.** The escalation's
  freeform `summary`/`suspected_cause` (written by the *edge model*) is embedded verbatim
  in the central LLM's user prompt (`central/llm.py:_user_prompt` dumps the whole
  escalation). A misbehaving/hostile edge model can steer the plant-level diagnosis and
  its threshold pushes — an LLM-to-LLM injection chain that ends in actuation (see 0.1).
  → Structurally quote model-authored fields, and rely on the validated-actuation envelope
  as the backstop.
- **[P3] Token check is `!=`, not `hmac.compare_digest`** (timing side channel), and there
  is no rate limiting on auth failures. Cheap fixes.
- **[P3] Broker auth is all-or-nothing.** The secure profile authenticates clients but has
  **no per-topic ACLs**: any authenticated client may publish `{root}/control/#` or fake
  another machine's telemetry. Mosquitto's `acl_file` would give each principal
  write-scope to only its own topics.

### 0.4 Liveness & operations

- **[P1] A dead node looks healthy forever.** No MQTT **Last Will** is set on any client,
  edge status is `retain=True`, and `TwinState` has no staleness notion — kill an edge
  (exactly what `experiments/resilience.py` does) and the dashboard shows its last NORMAL
  status indefinitely. The broker knows the client died; nobody listens. → Set an LWT
  (`status: OFFLINE`, retained) per client, and have the twin mark machines stale after
  N× the telemetry period.
- **[P2] Blocking model calls sit on the delivery thread.** An SLM/LLM call (30–60 s
  timeout) runs inside `on_telemetry`/`on_escalation`. In-proc: one slow triage stalls
  **every** simulator's tick (`TwinEngine.step_once` is serial). Over MQTT: it blocks
  paho's single network thread — inbound messages queue and a call near the 60 s keepalive
  risks a broker disconnect. → Budget model latency (timeout << keepalive), or move model
  calls off the delivery thread with a stale-drop queue (skip triage of superseded
  samples).
- **[P3] Retained diagnosis resurrection.** `central/diagnosis` is published
  `retain=True`, so a freshly started twin/dashboard receives a **stale** diagnosis and
  displays it as current — there is no timestamp check on replay.
- **[P3] No startup retry on `mqtt_helpers.connect`** — a container racing the broker
  crashes and leans on compose `restart: unless-stopped` to converge. An exponential
  backoff would make bring-up clean and make non-compose runs less fragile.

### 0.5 Simulation & fine-tuning hygiene

- **[P2] Sensor imperfections are applied *after* physical clamping** and the drift is an
  **unbounded random walk** (`sim/machine_simulator.py:_apply_imperfections` runs after the
  clamp loop): readings can leave declared physical bounds, and any long run drifts
  arbitrarily far. Clamp after imperfections, bound the drift (Ornstein-Uhlenbeck-style
  pull-back), and consider a drift-recalibration event.
- **[P2] The fine-tuning "held-out test" barely holds anything out.** The split is by
  seed, but the **(fault, severity) scenario grid is identical** in train/val/test —
  test measures robustness to a fresh noise draw, not generalization to unseen severities
  or faults. Labels also derive from the *hidden* severity with no separability check: at
  `severity=0.35` the sensor delta can sit inside the noise floor, teaching the model to
  "detect" the undetectable (inflated confidence, more false alarms at inference). →
  Hold out entire severities (and ideally one fault) from training; drop or relabel
  examples whose window is statistically indistinguishable from NORMAL.
- **[P3] Class imbalance:** one NORMAL scenario vs. `n_faults × 5` severities per seed —
  the exported dataset is overwhelmingly faulty, biasing a tuned model toward alarming.
  Balance NORMAL windows (they're free to generate).
- **[P3] All simulators share one workload phase** (same 50 s sine, `t` from each sim's
  start, stepped together by the engine) — cross-machine load is perfectly correlated,
  flattering the central correlator. Per-machine phase/period jitter would make
  `line_wide` detection honest.
- **[P3] `obs.metrics` is a process-global singleton:** sequential experiment runs and
  concurrent engines pool their counters, and `TwinState.snapshot` merges those global
  numbers into per-run state. Fine for one demo; wrong for the sweep harnesses. An
  injectable registry (defaulting to the global) fixes it cheaply.

### 0.6 Usability — the dashboard doesn't explain itself

- **[P2] A first-time user gets no guidance at all.** The dashboard has **zero tooltips**
  (`twin/static/index.html` contains not a single `title=`/help affordance), and its
  labels assume you've read the specs: section headers literally say "Live twin
  (spec 05)" and "Watch context (spec 10)", the backend toggle is an unexplained
  `rules | slm` pair, fault buttons expose raw internal names ("inject bearing_wear",
  "inject connector_overheat") with no hint of what they simulate or what should happen
  next, and the scorecard shows bare metrics (`time_to_detect_s`,
  `root_cause_correct`) with no definitions. Nothing explains the core storyline the UI
  exists to demonstrate (inject a fault → edge triages NORMAL→WATCH→ANOMALY → escalates →
  central diagnoses → thresholds pushed), what the NORMAL/WATCH/ANOMALY colors mean, or
  prerequisites (that `slm` needs a reachable Ollama, that "Watch context" needs the
  Context Visualizer app). → Every control and metric needs a **self-describing tooltip**
  (plain-language, no spec numbers), plus a short "how this demo works" intro/legend and
  a suggested first walkthrough ("start the twin, inject bearing_wear, watch the
  escalation reach central"), so a user who has never seen the project can drive it
  unaided.

### 0.7 What round 2 did *not* find (for balance)

The spec 11–15 work held up: schemas are genuinely single-sourced, the locks are in the
right places, the virtual-clock determinism is real (ramps included), fallbacks are
observable, and the broker-free test path still mirrors the MQTT path closely. The issues
above are almost all *emergent* — loops, boundaries, lifetimes — rather than local code
quality, which is exactly what a second review should be left with.

→ **Spec 16** (`specs/16-control-loop-safety-and-liveness.md`) covers the P1/P2 items
(**implemented** — verified by `tests/test_spec16.py`: the ratcheting scenario now
converges to one floored push and fully reverts after clear + TTL); the P3s are listed
there as stretch goals.

---

## 1. Software architecture critique (round 1 — **addressed by specs 11–14**, except §1.4 config validation → carried into spec 16)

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

## 2. Manufacturing / process-engineering realism critique (round 1 — **addressed by spec 15**)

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

## 3. Improvement-spec groupings (round 1 → shipped specs)

- **Spec A — Test & CI hardening** (1.1) → **spec 11** ✅
- **Spec B — Shared core extraction** (1.2, 1.4) → **spec 12** ✅ *except config
  validation, which was never built — carried into spec 16 (see §0.2)*
- **Spec C — Concurrency & determinism** (1.3) → **spec 13** ✅
- **Spec D — Security & observability** (1.5) → **spec 14** ✅
- **Spec E — Physical realism** (2.1–2.7) → **spec 15** ✅
- **Round 2 (§0)** → **spec 16** ✅ (control-loop safety, model→actuation validation,
  dashboard token fix, liveness/LWT, sim & fine-tuning hygiene, self-describing UI;
  P3 stretch items still open)

---

## Sources (manufacturing realism)
- ISO 10816-3 vibration severity zones (mm/s RMS): [Vibromera — ISO 10816-3](https://vibromera.eu/glossary/iso-10816-3/), [Acoem — ISO 10816-3 chart](https://acoem.us/blog/other-topics/understanding-the-iso-10816-3-vibration-severity-chart/)
- Industrial hydraulic operating pressures (50–350+ bar): [DirectIndustry — high-pressure hydraulic pumps](https://www.directindustry.com/industrial-manufacturer/high-pressure-hydraulic-pump-242991.html), [Industrial Monitor Direct — 50–400 bar switches](https://industrialmonitordirect.com/blogs/knowledgebase/selecting-50-400-bar-hydraulic-pressure-switches-for-industrial-use)
- EV connector temperature limits (IEC 62196, 50 K rise / 50 °C metal / 60 °C non-metal): [Wikipedia — IEC 62196](https://en.wikipedia.org/wiki/IEC_62196), [EV Engineering — MW charging cables/connectors](https://www.evengineeringonline.com/why-cables-and-connectors-are-engineering-challenges-in-megawatt-ev-charging/)
- R-410A heat-pump operating pressures (low side ~70–140 psi ≈ 5–10 bar; high side ~240–450 psi): [Royal Refrigerants — R410A pressures](https://royalrefrigerants.com/blogs/news/r410a-operating-pressures-a-complete-guide), [Refrigerants Center — R410A charts](https://refrigerantscenter.com/blogs/refrigerant-review/r410a-operating-pressures-charts-readings-and-best-practices)

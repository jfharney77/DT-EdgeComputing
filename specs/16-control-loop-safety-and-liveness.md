# Spec 16 — Control-Loop Safety, Trust Boundaries & Liveness

> **Improvement spec** (from [`../CRITICISMS.md`](../CRITICISMS.md) §0, the round-2
> Fable 5 review). Specs 11–15 fixed local hygiene; this spec fixes the *emergent*
> problems: the escalation→tighten→escalate loop was never analyzed as a control system,
> model output actuates the plant unvalidated, dead nodes look healthy forever, and the
> dashboard's auth token is handed to unauthenticated clients.

## Purpose
Make the closed loop **stable** (thresholds cannot ratchet to zero and always recover),
make the model→actuation path **validated** (a hallucinated diagnosis cannot brick a
device), make node death **visible** (LWT + staleness), and close the round-2 security
and correctness gaps — while preserving every existing convention (stdlib-first,
transport-agnostic agents, broker-free self-tests, rules-as-fallback).

## Requirements

### R1 — bounded, reversible threshold pushes (CRITICISMS §0.1)
The central→edge threshold-control loop must satisfy, and be tested for, three
properties:
1. **No ratchet.** Central computes tightened thresholds from the device's **configured
   baseline** (carried in the escalation as `baseline_thresholds`, alongside the existing
   effective `active_thresholds`), never from the already-pushed effective value.
   Repeated escalations for the same episode converge to one tightened value, not 0.9ⁿ.
2. **Floor.** A pushed alarm may never move past a per-sensor safety envelope
   (default: within `[0.7 × baseline, baseline]` for `direction: high`, mirrored for
   `low`; overridable per rule with `push_floor:`).
3. **Expiry & revert.** Every push carries a `ttl_s` (default 300). The edge reverts an
   expired override at its next triage, and central sends an explicit revert
   (`threshold_updates: {sensor: null}` ⇒ remove override) when a new diagnosis clears
   the episode. `pushed` state must not survive an episode indefinitely.

### R2 — validated actuation envelope (CRITICISMS §0.1, defense in depth)
`common/diagnosis.py` gains `validate_updates(updates, escalation) -> dict` that drops —
with a WARNING log + `central_updates_rejected_total` metric — any update that is: for an
unknown device (not the escalating/correlated devices), an unknown sensor (not in the
escalation's `active_thresholds`), non-numeric, or outside the R1 envelope. `CentralAgent`
publishes only validated updates; **independently**, `EdgeAgent.on_control` re-checks the
envelope before applying (the edge does not trust central blindly — central may be running
an LLM). Both backends (rule + LLM diagnoser) pass through the same validator.

### R3 — liveness: LWT + staleness (CRITICISMS §0.4)
- Every MQTT client (`run_edge`, `run_central`, `run_simulator`, `run_twin`) sets a
  **Last Will** on its status topic (`{root}/{device_id}/status`,
  `{"state": "OFFLINE", ...}`, retained) via a new `mqtt_helpers.connect(..., will=...)`
  parameter, and publishes the same OFFLINE status on clean shutdown.
- `TwinState` tracks `last_seen` per machine (injected clock) and the snapshot marks a
  machine `stale: true` when no telemetry has arrived for `stale_after_s`
  (default 5 × the sim period, config-overridable). The dashboard renders OFFLINE/stale
  machines distinctly (greyed panel), instead of showing the last NORMAL forever.
- `mqtt_helpers.connect` retries the initial connect with exponential backoff
  (cap ~30 s) so containers no longer crash-loop while the broker starts.

### R4 — dashboard token integrity (CRITICISMS §0.3)
- `GET /` must **not** substitute the auth token into the page for unauthenticated
  clients. When a token is set, all endpoints (GET included — `/api/state` carries
  `_ground_truth`; `/metrics` leaks internals) require it; the operator supplies it once
  (e.g. `http://host:8077/?token=…`, stored by the page in `sessionStorage`), after which
  the page sends it as today via `X-Auth-Token`. Local default (127.0.0.1, no token)
  stays friction-free.
- Compare tokens with `hmac.compare_digest`.
- `POST /api/device/{id}/model` validates the value against `^[A-Za-z0-9._:-]+$` (and,
  when Ollama is reachable, against `ollama.list_models()`) before it is written into
  YAML — closing the `_set_top_scalar` YAML-injection hole. `backend`/`cv` writes are
  already enum/bool-checked.

### R5 — config validation at startup (round-1 §1.4 carry-over; CRITICISMS §0.2)
A stdlib validator `common/config_check.py` (no jsonschema dependency) run by every
entrypoint (`run_*`, selftests, `TwinEngine`) that fails fast with a clear message when:
required keys are missing (`device_id`, `machine`, `root`, `rules`/`sensors`), a rule's
`direction` isn't `high|low`, warn/alarm are mis-ordered for their direction, or an edge
rule names a sensor its paired sim config doesn't emit (checked where the pair is known:
selftests, `TwinEngine`, `finetune/export_dataset`). Also fix the underlying crash:
`rules.compute_trends` returns `"stable"` instead of raising `StatisticsError` when a
sensor is absent from the window.

### R6 — correctness fixes from review (CRITICISMS §0.2)
- `twin/state.py` scorecard: replace truthiness checks (`if self.onset_t and …`) with
  `is not None` so episodes starting at virtual `t=0.0` score correctly.
- `CentralAgent._seen` becomes bounded (prune msg_ids older than
  `2 × correlation_window_s`, tracked alongside `recent`).
- `topics.schema_ok` tolerates malformed versions (non-int ⇒ warn + `False`, never
  raise), and `on_control`/`on_escalation` **drop** (not just log) payloads whose major
  version is unknown.
- SLM/LLM retry: retry only on transport errors; on an invalid-JSON first reply, append
  one corrective user turn ("your reply was not valid JSON for the schema; return only
  the JSON object") instead of resending identical messages at temperature 0.
- Peer alerts: schema-check the payload and cap total sensitize/shed time per episode
  (`peer_max_s`, default 120) so a chatty peer can't pin a device sensitized forever.

### R7 — sim & fine-tuning hygiene (CRITICISMS §0.5)
- `MachineSimulator`: apply imperfections **before** the clamp (readings respect declared
  physical bounds) and give drift a mean-reverting pull
  (`drift += gauss(0, step) − λ·drift`, λ≈0.02) so it is bounded over long runs.
- `finetune/export_dataset.py`: support `--holdout-severities` (e.g. `0.45,0.8` appear
  only in val/test) so the test split measures generalization, not a fresh noise draw;
  emit NORMAL windows at parity with the largest fault class (`--balance-normal`,
  default on); report (and optionally drop, `--min-separation`) examples whose labeled
  WATCH window is statistically indistinguishable from the NORMAL baseline.

### R8 — self-describing dashboard (CRITICISMS §0.6)
A user who has never seen this project must be able to drive the dashboard unaided:
- **Tooltips everywhere.** Every control (use-case selector, model dropdown,
  `rules|slm` backend toggle, "Watch context" toggle, start/stop, each fault button) and
  every metric (scorecard fields, escalation rate, fallback rate, timeline event types)
  gets a plain-language `title=`/hover-help explaining what it does and what to expect —
  no spec numbers, no internal jargon. Fault buttons say what the fault simulates in one
  clause (e.g. "bearing wear — vibration & temperature climb until the edge flags an
  anomaly").
- **An intro + legend.** A dismissible "How this demo works" panel (or `?` toggle) at the
  top: one paragraph on the chain (inject a fault → the edge agent triages
  NORMAL→WATCH→ANOMALY → escalates → central diagnoses → thresholds are pushed back), a
  color legend for the three states, and a suggested first walkthrough ("Start the twin,
  inject bearing_wear on the mill, watch the timeline").
- **Prerequisites surfaced in place.** The `slm` toggle and model dropdown state that
  they need a reachable Ollama (and show the resolved host / whether it responded); the
  "Watch context" toggle links the Context Visualizer instructions. Keep it all static
  HTML/JS — no new dependencies, no layout rework.

### Stretch (P3s, not acceptance-gating)
Per-topic broker ACLs (`docker/acl` + `acl_file` in the secure conf); structural quoting
of edge-model text inside the central LLM prompt; timestamp check on retained-diagnosis
replay; per-machine workload phase jitter; injectable `obs.Metrics` registry; overlapping
fault episodes in the scorecard; moving model calls off the delivery thread.

## Acceptance criteria
- **Loop stability test:** in a virtual-clock `TwinEngine` run with a persistent fault and
  ≥ 5 re-escalations, the pushed alarm equals one bounded tightened value (≥ the floor),
  and after `clear()` + TTL expiry the effective thresholds equal the configured baseline
  again.
- **Actuation-envelope test:** a diagnoser returning `{"vibration": 0}`, an unknown
  sensor, an unknown device, and `"NaN"` results in zero applied edge overrides, a
  WARNING log, and `central_updates_rejected_total` incrementing. An edge fed a raw
  out-of-envelope control message directly also refuses it.
- **Liveness test:** (integration, alongside the spec-11 broker test) killing an edge
  client flips its retained status to OFFLINE via LWT; broker-free, `TwinState` marks a
  machine stale when telemetry stops for `stale_after_s` of virtual time.
- **Token test:** with `DASHBOARD_TOKEN` set, `GET /` and `GET /api/state` without the
  token are rejected and the served page contains no token; with the token, everything
  works. A model value containing `"` + newline is rejected and the YAML is unchanged.
- **Config validation test:** an edge config whose rules name a sensor missing from the
  sim fails fast at startup with a message naming the sensor; `compute_trends` no longer
  raises on an absent sensor.
- **Scorecard test:** a fault injected at virtual `t=0.0` yields a non-null
  `time_to_detect_s`.
- **Dataset test:** with held-out severities, no test example's (fault, severity) pair
  occurs in train; NORMAL count ≥ the largest fault class.
- **Self-describing UI check:** every interactive control and scorecard metric in
  `twin/static/index.html` carries a non-empty plain-language tooltip (assertable by
  scanning the rendered controls for `title=`/help text — no spec numbers in user-facing
  strings), and the page includes the intro/legend panel.
- All existing tests, self-tests, and the four edge NORMAL→WATCH→ANOMALY checkpoints
  still pass.

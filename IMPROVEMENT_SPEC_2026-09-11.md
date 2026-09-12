# Improvement Spec — DT-EdgeComputing
**Date:** 2026-09-11

Digital twin of a hierarchical edge-LLM system: two edge SLMs triage devices over MQTT
and escalate to a central LLM. Two domains (factory, smart home), Docker Compose, 56
Python modules, 18 test files, one GitHub workflow.

Five improvements, ordered by value.

## 1. Turn the experiment harness into a reproducible benchmark report

**Problem.** `experiments/run_scenarios.py` and `bench_models.py` produce numbers, but
nothing pins them to a commit, a model version, or a seed. Claims in `README.md` about
escalation quality cannot be re-derived later.

**Do.**
- Have every experiment run write `experiments/results/<UTC-timestamp>/` containing
  `manifest.json` (git SHA, Ollama model digests, seed, scenario config) and `raw.jsonl`.
- Add `experiments/report.py` that reads a results directory and emits a Markdown table:
  escalation precision/recall, mean time-to-diagnosis, tokens per decision, per model.
- Check one reference run into `experiments/results/baseline/` and link it from README.

**Done when.** `python -m experiments.report experiments/results/baseline` reproduces the
README table byte-for-byte, and a second run on the same seed differs only in timing fields.

## 2. Make the SLM tier fail safe when Ollama is slow or absent

**Problem.** `edge/slm.py` puts a model call on the hot path of a control loop. A cold
model load or a stopped Ollama turns into a stalled edge agent, and the rules path in
`edge/` already exists as a viable fallback that isn't wired as one.

**Do.**
- Add a per-call deadline (config key `edge.slm.timeout_s`, default 8) and a circuit
  breaker: N consecutive timeouts → fall back to the rules agent, emit
  `edge/<device>/degraded` on MQTT, retry the model every 60 s.
- Surface degraded state in the `twin/` dashboard as a badge per edge device.
- Test with a fixture Ollama that sleeps past the deadline.

**Done when.** Killing Ollama mid-scenario leaves the simulation running end-to-end on
rules, the dashboard shows both devices degraded, and restarting Ollama restores SLM mode
without a process restart.

## 3. Contract-test the MQTT message schemas

**Problem.** `sim/`, `edge/`, `central/`, and `twin/` all agree on topic names and payload
shapes by convention. Renaming a field is currently a four-directory grep.

**Do.**
- Define every payload as a Pydantic model in `common/messages.py` (telemetry, escalation,
  control push, peer message, degraded notice), each with a `schema_version`.
- Publish and consume only through `common/bus.py` helpers that validate on both ends and
  reject unknown `schema_version` loudly.
- Add `tests/test_message_contracts.py` that round-trips every model and asserts the JSON
  schema matches a checked-in snapshot, so a breaking change fails CI.

**Done when.** No module constructs an MQTT payload as a raw dict, and changing a field
name breaks exactly one test with a clear message.

## 4. Collapse the four use-case documents into one parameterized scenario format

**Problem.** `USE_CASE.md`, `USE_CASEalt.md`, `USE_CASE_2.md`, `USE_CASE_2alt.md` restate
the same architecture with different nouns. They drift, and adding a third domain means a
fifth document.

**Do.**
- Move the varying parts (devices, sensors, failure modes, escalation thresholds, prompts)
  into `config/scenarios/<name>.yaml`; the fine-tune variants become a flag inside the
  same file, not a separate document.
- Reduce the four Markdown files to one `USE_CASES.md` that renders a table from the YAML
  plus a short narrative per domain.
- Have `sim/`, `edge/`, and `central/` load the scenario by name; `--scenario factory`.

**Done when.** Adding a domain is one YAML file and one narrative section, and the
use-case selector UI (spec 08) reads its options from the same directory.

## 5. Put the CI workflow in front of every merge, with Docker smoke coverage

**Problem.** One workflow exists, and 18 test files, but the Compose stack — the thing most
likely to break — is only exercised by hand.

**Do.**
- Split CI into `lint` (ruff + mypy on `common/`, `edge/`, `central/`), `unit` (pytest with
  a coverage floor set to today's number), and `smoke`.
- `smoke` runs `docker compose -f docker-compose.yml up -d`, waits for the twin's health
  endpoint, drives one canned scenario against a stubbed SLM, asserts one escalation
  reached `central/`, and tears down.
- Cache the pip layer; keep the whole job under five minutes by never pulling a real model.

**Done when.** A PR that breaks the Mosquitto config or a Compose service fails CI rather
than being discovered at the next demo.

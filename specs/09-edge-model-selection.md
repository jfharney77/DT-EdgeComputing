# Spec 09 — Per-Device Edge Model Selection

## Purpose
Let an operator choose **which Ollama model each edge device runs** for triage, picking
from the models actually installed in the target Ollama instance. This makes the
size/quality-vs-latency experiments called for in spec 06 (Phase 7) a UI action instead
of a config edit, and it is the control surface for the SLM backend added in Phase 3
(spec 02).

> **Builds on Phase 3.** The edge agent already runs an Ollama SLM behind the verdict
> schema when `triage_backend: slm` (spec 02 / `edge/slm.py`). This spec governs *which*
> model that is, per device, and keeps the rule classifier as the always-on fallback.

## Requirements
- **R1 — discover models live:** the available choices come from the *running* Ollama
  install via its HTTP API (`GET {ollama_host}/api/tags`), so the list reflects exactly
  what is pulled. No hard-coded model catalogue. (`edge/slm.list_models()` already does
  this; host resolution follows `edge/slm.default_ollama_host()`: `OLLAMA_HOST` env → WSL
  gateway → localhost.)
- **R2 — per-device selection:** each edge device in the active use case (spec 08) can be
  assigned its own model. Selection persists to that device's YAML `model:` field, editing
  only that line so the file's comments/layout are preserved.
- **R3 — backend toggle:** because a model is only used when `triage_backend: slm`, the UI
  also exposes a per-device rules ⇄ slm toggle (persisted to `triage_backend:`). With
  `rules`, the device ignores the model and uses the deterministic classifier.
- **R4 — apply semantics:** selection takes effect the next time that edge agent starts
  (the agent reads `model:` at construction). The UI must not imply a hot-swap of a
  running agent. Listing/among different model sizes (e.g. `llama3.2` vs `qwen2.5` vs
  `llama3.1:8b`) is allowed; the *edge* role is intended for small models but the registry
  does not restrict the choice.
- **R5 — graceful when Ollama is down:** if `/api/tags` is unreachable, the UI still shows
  each device's currently-configured model and reports that Ollama is unreachable, rather
  than erroring.

## Dashboard API (reference implementation)
`twin/dashboard.py`:
- `GET  /api/models` → `{ models: ["llama3.2:latest", ...], ollama_host }`
- `GET  /api/devices` → for the active use case, each device's
  `{ device_id, machine, model, triage_backend, cv_enabled, config, cv_state }`
- `POST /api/device/{id}/model {model}` → writes `model:` into the device's YAML
- `POST /api/device/{id}/backend {backend}` → writes `triage_backend:` (`rules|slm`)

## Configuration touched (per device, spec 02 config)
```yaml
triage_backend: slm           # or "rules" (deterministic fallback, always available)
model: "llama3.2"             # any name returned by `ollama list` / /api/tags
# ollama_host: "http://host:11434"   # optional; default autodetected
```

## Acceptance criteria
- The model dropdown for each device is populated from the live Ollama `/api/tags`.
- Choosing a model rewrites only the `model:` line of that device's config (comments and
  other fields intact) and the change is visible on reload.
- Toggling a device to `slm` then starting it (e.g. `python3 -m edge.run_edge --config …`)
  runs triage on the selected model; toggling to `rules` runs the deterministic classifier.
- With Ollama stopped, the dashboard loads and shows the configured model + an
  "unreachable" indicator.

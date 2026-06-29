# Spec 10 — Context-Window Integration (watch the edge SLMs)

## Purpose
Make each edge SLM's **context window observable**. When a device runs the SLM backend
(spec 02 / Phase 3), every triage call is a stateless prompt — a system role, a rendered
window of sensor values/trends/thresholds, and the model's JSON verdict. This spec exports
that exact exchange in the format the **Context Visualizer** (`/home/john/fable5/context_window`)
reads, so you can load one viewer panel per edge device and watch what each small model is
actually being asked and how full its window is.

> **Why it matters here.** It turns the abstract "the edge runs a 1–3B model on a tiny
> prompt" into something you can see and measure — prompt size, token breakdown, and (with
> the live watcher) the window updating each triage cycle. It is also the qualitative
> companion to the spec-07 fine-tuning scorecard: you can eyeball *why* a base model
> over-triages before you decide to fine-tune.

## How it works
The Context Visualizer renders a `state.json` produced by `context_window/cv_export.py`
(see the `langgraph-cv` skill). This repo vendors a copy at `common/cv_export.py` so it is
self-contained. The schema:
```json
{
  "model": "llama3.2",
  "context_window_tokens": 131072,
  "messages": [
    {"role": "system",    "content": "<edge agent system prompt>"},
    {"role": "user",      "content": "<rendered window: values, trends, thresholds>"},
    {"role": "assistant", "content": "{\"state\":\"ANOMALY\",\"confidence\":0.8, ...}"}
  ]
}
```

## Requirements
- **R1 — export per device:** when a device's `context_window.enabled` is true (or the
  runner is passed `--cv-export`), the SLM classifier writes
  `{out_dir}/{device_id}.json` (default `twin/cv_states/`) on every triage, containing the
  three messages of that call. Writes are atomic (`cv_export` uses temp-file + `os.replace`)
  so the live watcher never sees a partial file.
- **R2 — accurate window sizing:** `context_window_tokens` is set from the device's model
  via a model→window map (`edge/slm.CONTEXT_WINDOWS`, e.g. `llama3.2`→131072,
  `qwen2.5`→32768, `llama3`→8192) so the Visualizer bar reflects the real model.
- **R3 — represents one triage:** because each triage is independent, the file holds only
  the latest call (system + window + verdict) and is overwritten each cycle — that *is* the
  model's context window for that cycle. (Fallback-to-rules verdicts are still exported, so
  a device with Ollama down shows the rule JSON as the assistant message.)
- **R4 — never breaks triage:** export is best-effort; any failure (bad path, import error)
  is swallowed and triage continues. It is also a no-op when the backend is `rules` and
  export was not explicitly requested.
- **R5 — opt-in file access:** the Visualizer's loader only reads inside `ALLOWED_PATHS`.
  Operators point it at the export dir, e.g.
  `ALLOWED_PATHS=/home/john/fable5/DT-EdgeComputing/twin/cv_states`.

## Usage
```bash
# 1. Broker-free: run a device's SLM triage and export its context
python3 -m edge.selftest --backend slm --cv-export \
  --edge-config config/edge-01.yaml --sim-config config/mill.yaml
#    (or live over MQTT: python3 -m edge.run_edge --config config/edge-01.yaml --backend slm --cv-export
#     with context_window.enabled: true, set via the dashboard, spec 09)

# 2. Start the Context Visualizer pointed at the export dir
cd /home/john/fable5/context_window/backend
ALLOWED_PATHS=/home/john/fable5/DT-EdgeComputing/twin/cv_states \
  .venv/bin/uvicorn main:app --port 8000
cd ../frontend && npm run dev

# 3. In the Visualizer: Add a viewer panel per device, load
#    twin/cv_states/edge-01.json (and edge-02.json, …) — use the Live Monitor to watch
#    the window update each triage cycle.
```

## Acceptance criteria
- Running an edge device with the SLM backend + export on produces
  `twin/cv_states/{device_id}.json` with `model`, a correct `context_window_tokens`, and
  the `system`/`user`/`assistant` messages of the latest triage.
- The file loads in the Context Visualizer and shows the prompt token breakdown; the Live
  Monitor animates it as triage repeats.
- Two devices produce two independent files, watchable side-by-side in two viewer panels.
- An export failure or `rules` backend never interrupts the triage loop.

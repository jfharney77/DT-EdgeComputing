# Spec 12 — Shared Core Extraction

> **Improvement spec** (from [`../CRITICISMS.md`](../CRITICISMS.md) §1.2 & §1.4 / group B).
> One source of truth for the schema, model access, and IO; end the cross-module reliance on
> private functions.

## Purpose
The verdict schema and its parse/validate logic are re-implemented in `edge/rules.py`,
`edge/slm.py`, `central/llm.py`, and `finetune/export_dataset.py`; the Ollama HTTP call and
host resolution live as **private** `edge/slm.py` functions that `central/llm.py`,
`finetune/*`, and `experiments/*` reach into; `twin/state.py` imports
`common.cv_export._atomic_write_json`. There is no stable public core. Schema/behaviour drift
across these copies will fail silently. This spec extracts the shared pieces into public
modules and removes cross-package private imports.

## Requirements

### R1 — `common/verdict.py` (the one schema)
A single definition of the edge verdict `{state, confidence, summary, suspected_cause,
recommend_escalate}` with `parse()/validate()/normalize()` and a `schema_version`. Reused by
`edge/rules.py`, `edge/slm.py`, and `finetune/export_dataset.py`. The central node's diagnosis
schema (a *different* shape) gets its own `common/diagnosis.py`. Neither schema is defined
anywhere else.

### R2 — `common/ollama.py` (the one client)
A single Ollama HTTP client: host resolution (`OLLAMA_HOST` env → WSL gateway → localhost),
`chat(messages, format="json", timeout, retries)`, `list_models()`, and the
model→context-window map. `edge/slm.py` and `central/llm.py` consume it; the duplicated
`_call_ollama` / `default_ollama_host` / `context_window_for` are deleted.

### R3 — `common/jsonio.py` (atomic IO)
Promote the atomic writer (currently `cv_export._atomic_write_json`) to a public
`atomic_write_json`. `twin/state.py`, `cv_export`, and any state writer use it.

### R4 — `common/prompts.py` (shared rendering)
The system-prompt and window-rendering helpers (currently `slm._system_prompt` /
`slm._render_window`, imported privately by `finetune`) become public here so train and
inference provably share one renderer.

### R5 — no cross-package private imports
Promote or relocate the remaining internals used across boundaries (e.g.
`rules._sensor_state`, the edge "implicated sensor" logic). Add a lint/grep test that fails if
any module imports a `_`-prefixed name from another package.

### R6 — control the vendored `cv_export.py`
`common/cv_export.py` is a copy of the file in the `context_window` repo. Pin its upstream
version and add a check (test or CI step) that flags drift from the source — or depend on it
as a package.

## Non-goals
- Changing the wire schema's *meaning* (only its single definition + a version field).
- Rewriting the agents' logic — this is extraction/DRY, behaviour-preserving.

## Acceptance criteria
- A grep/lint test finds **zero** cross-package `_`-prefixed imports.
- The verdict schema exists in exactly one module; changing it there updates rules, SLM, and
  the dataset exporter with no other edits (proven by a test).
- `edge/slm.py` and `central/llm.py` contain no Ollama HTTP code of their own.
- All existing self-tests/pytest (spec 11) stay green — behaviour unchanged.

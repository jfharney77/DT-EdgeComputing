# Spec 07 — (Optional) Fine-Tuning the Edge SLMs

## Purpose
Define how to fine-tune the small edge models so they outperform the off-the-shelf
base models on *this* deployment. This is an **optional Phase 3.5** activity (after
spec 02/Phase 3 puts a base SLM on the edge). It is **domain-agnostic** and applies
to both use cases; the motivating scenarios live in
[`../USE_CASEalt.md`](../USE_CASEalt.md) (factory) and
[`../USE_CASE_2alt.md`](../USE_CASE_2alt.md) (smart home).

## When to fine-tune (entry criteria)
Only after the base-model edge agent runs end-to-end and you have measured a real
gap, e.g.: too many false escalations, low JSON-validity rate, weak local resolution,
or a model too large for the target hardware. Fine-tuning trades data + effort for
accuracy/size — don't start until the baseline scorecard (spec 05) justifies it.

## Requirements

### R1 — Training-data export from the twin
A `finetune/export_dataset.py` tool replays simulated scenarios and emits a
supervised dataset. Each example pairs **the exact input the edge agent would see**
(rendered window + trends + thresholds + local log) with a **target label**:

- **Label source A — ground truth (primary):** derive the correct
  `{state, confidence, summary, suspected_cause, recommend_escalate}` from each
  sample's `_ground_truth` (active fault + severity). Map severity bands to
  NORMAL/WATCH/ANOMALY; set `recommend_escalate` per the spec-02 decision logic.
- **Label source B — distillation:** capture `(edge input → central LLM diagnosis)`
  pairs from real/simulated escalations and use the teacher's verdict as the target.

Output format: **instruction-tuning JSONL** (one chat sample per line), matching the
edge agent's actual system/user prompt so train and inference are identical:
```json
{"messages": [
  {"role": "system", "content": "<the edge agent's exact system prompt>"},
  {"role": "user", "content": "<rendered window + trends + thresholds + log>"},
  {"role": "assistant", "content": "{\"state\":\"ANOMALY\",\"confidence\":0.82,\"summary\":\"...\",\"suspected_cause\":\"bearing wear\",\"recommend_escalate\":true}"}
]}
```

### R2 — Per-asset datasets and splits
- One dataset per asset type (`cnc_mill`, `hydraulic_pump`, `hvac`, `ev_charger`) so
  adapters can be trained per device.
- Deterministic **train/val/test split by scenario seed** (never leak a scenario
  across splits). The test set is held-out twin runs the model never trains on.
- **Class balance / hard-negative mining:** include enough true-NORMAL windows and
  cases where base-vs-truth disagree, so the model learns calibrated boundaries.

### R3 — Fine-tuning method
- **QLoRA** (4-bit base + low-rank adapters): single consumer GPU, small adapter
  artifacts, base weights stay shared across assets.
- Tooling: **Unsloth** or **Axolotl** for training; export to **GGUF**; serve via
  **Ollama** with a `Modelfile` that stacks the adapter on the base.
- Keep one base model; ship one **LoRA adapter per asset type** (optionally per
  asset *model/vendor* for Use Case 2 Scenario B).
- Quantize the served model (e.g. `Q4_K_M`) to fit the edge hardware budget.

### R4 — Deployment to the edge
```dockerfile
# finetune/Modelfile.mill
FROM llama3.2:3b
ADAPTER ./adapters/mill-triage-lora.gguf
SYSTEM "You are an on-device triage agent for a CNC mill. Respond only in the JSON schema."
```
```bash
ollama create mill-triage -f finetune/Modelfile.mill
# then set the edge config:  model: "mill-triage"   (spec 02)
```
The edge agent change is **config-only** — point `model:` at the fine-tuned model.

### R5 — Evaluation harness (base vs. tuned)
`finetune/evaluate.py` runs both models over the held-out test set and reports:

| Metric | Pass condition |
|--------|----------------|
| Escalation **precision / recall** (vs. `_ground_truth`) | tuned ≥ base |
| **False-alarm rate** | tuned ≤ base (key for smart home) |
| **JSON validity rate** | tuned ≥ base, and ≥ target (e.g. 99%) |
| **Local-resolution rate** | tuned ≥ base (fewer needless escalations) |
| **Time-to-detect** | no regression vs. base |
| **Latency / tokens-per-sec** on target HW | within the edge budget |

### R6 — Promotion & rollback
- Promote a tuned model only if it passes **all** R5 conditions.
- Keep the base model as the configured fallback; the edge agent's existing
  rule-based fallback (spec 02) still applies if the tuned model emits invalid JSON.
- Version adapters (asset + data snapshot + date) so a deployment is reproducible.

## Continuous (self-improving) loop — optional
Because the twin and the central LLM both generate labels continuously, distillation
(Label source B) can run as a background loop: collect new `(input → teacher)` pairs,
periodically re-train the adapter, re-evaluate, and promote if it wins. Over time the
edge resolves more cases locally and the escalation rate falls.

## Non-goals
- Fine-tuning the **central** LLM (out of scope; the large model stays off-the-shelf).
- RLHF / preference tuning (supervised fine-tuning only for v1).
- Training new base models from scratch.

## Acceptance criteria
- `export_dataset.py` produces per-asset JSONL whose inputs match the edge agent's
  real prompt and whose labels are derived from `_ground_truth` / the teacher.
- A QLoRA run yields an adapter servable via Ollama and selectable by edge config.
- `evaluate.py` shows the tuned model meeting every R5 pass condition on held-out
  twin runs before promotion.

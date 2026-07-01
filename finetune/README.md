# Fine-tuning the edge SLMs (Phase 3.5 — spec 07)

**Optional.** Only worth doing after the base-model edge agent runs end-to-end and the
scorecard (spec 05) or the benchmark (`experiments.bench_models`) shows a real gap — e.g.
the base `llama3.2` mis-calling clear anomalies as NORMAL. Fine-tuning trades data + effort
for accuracy/size; don't start until the baseline justifies it.

The edge agent change at the end is **config-only**: point `model:` at the tuned model.

## Pipeline

```
export_dataset.py   →   train_qlora.py   →   ollama create (Modelfile)   →   evaluate.py   →   promote
   (twin → JSONL)        (QLoRA adapter)       (serve on the base)          (base vs tuned)   (config-only)
```

### 1. Export per-asset datasets (R1/R2) — runnable now, no GPU
```bash
python -m finetune.export_dataset --edge-config config/edge-01.yaml --sim-config config/mill.yaml
python -m finetune.export_dataset --edge-config config/edge-02.yaml --sim-config config/pump.yaml
python -m finetune.export_dataset --edge-config config/edge-hvac.yaml --sim-config config/hvac.yaml
python -m finetune.export_dataset --edge-config config/edge-evse.yaml --sim-config config/ev_charger.yaml
```
Writes `finetune/data/{asset}.{train,val,test}.jsonl`. Each line is an instruction sample
(`{"messages":[system,user,assistant]}`) whose **system + user are the exact prompt
`edge/slm.py` sends at inference**, so train == inference. The `assistant` target is the
ground-truth verdict derived from the simulator's `_ground_truth` (severity bands →
NORMAL/WATCH/ANOMALY; `recommend_escalate` per spec-02 logic). The split is **by scenario
seed** so no scenario leaks across train/val/test (R2), and the exporter prints the class
balance per split.

**Label source B (distillation).** The same JSONL shape with the central LLM's diagnosis as
the `assistant` target: capture `(edge input → central verdict)` pairs from twin runs. The
continuous/self-improving loop (spec 07) periodically re-exports these, re-trains, re-evaluates.

### 2. QLoRA train (R3) — needs a CUDA GPU
```bash
pip install 'unsloth[cu121] @ git+https://github.com/unslothai/unsloth.git' trl
python -m finetune.train_qlora --asset cnc_mill
```
4-bit base + a small LoRA adapter per asset (one shared base). Exports a `Q4_K_M` GGUF under
`finetune/adapters/`. Not part of the stdlib-first core and not installed in the demo env —
`train_qlora.py` is the reproducible recipe.

### 3. Serve on Ollama (R4)
```bash
ollama create cnc_mill-triage -f finetune/Modelfile.mill
```
(One Modelfile per asset: `Modelfile.mill|pump|hvac|evse`; adjust the `ADAPTER` filename to
what step 2 wrote.) Then the edge is **config-only**:
```yaml
# config/edge-01.yaml
triage_backend: slm
model: "cnc_mill-triage"
```

### 4. Evaluate base vs. tuned on held-out data (R5) — runnable now
```bash
python -m finetune.evaluate --asset cnc_mill --models llama3.2,cnc_mill-triage --limit 60
```
Reports the R5 scorecard on the **test split the model never trained on**:

| Metric | Pass condition (R5) |
|--------|---------------------|
| Escalation precision / recall (vs. ground truth) | tuned ≥ base |
| False-alarm rate | tuned ≤ base |
| JSON-validity rate | tuned ≥ base (target ≥ 99%) |
| Local-resolution rate | tuned ≥ base |
| Latency | within the edge budget |

The harness prints a **promotion check** comparing the two models against these conditions.

### 5. Promote & roll back (R6)
Promote a tuned model only if it passes **all** R5 conditions. Keep the base as the configured
fallback; the edge agent's rule-based fallback (`edge/slm.py`) still catches invalid JSON.
Version adapters by asset + data snapshot + date so a deployment is reproducible.

## Non-goals (spec 07)
- Fine-tuning the **central** LLM (stays off-the-shelf).
- RLHF / preference tuning (supervised only for v1).
- Training base models from scratch.

## Artifacts (gitignored)
`finetune/data/` (JSONL), `finetune/adapters/` (GGUF), `finetune/outputs/` (checkpoints) are
generated locally and not committed.

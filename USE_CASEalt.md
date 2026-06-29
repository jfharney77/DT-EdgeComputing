# Use Case 1 (alt): Fine-Tuning the Edge SLMs for Factory Predictive Maintenance

> Companion to [`USE_CASE.md`](./USE_CASE.md). Same system (two edge SLMs + central
> LLM, see [`ARCHITECTURE.md`](./ARCHITECTURE.md)), but focused on **why and how you
> would fine-tune the small models on the edge devices** to get better performance
> than the off-the-shelf base models can deliver.

## Why fine-tune at the edge at all?

The edge SLMs (e.g. Llama 3.2 1B/3B, Qwen2.5 1.5B) are small by necessity — they
must run on cheap, CPU-bound hardware next to the machine. A general-purpose small
model is a generalist; your factory is a specialist environment. Fine-tuning closes
that gap and pays off in four measurable ways:

1. **Fewer false escalations** → less bandwidth/cost upstream and less alert fatigue.
2. **Faster, more reliable triage** → higher JSON validity, fewer retries/fallbacks.
3. **Domain fluency** → understands *your* logs, machines, and sensor signatures.
4. **Smaller model, same accuracy** → a tuned 1B can match an untuned 3B, freeing
   the edge CPU/RAM budget.

Crucially, the **digital twin already produces labeled data**: every simulated
telemetry sample carries a `_ground_truth` block (active fault + severity). That is
your free, perfectly-labeled training and evaluation oracle.

---

## Scenarios that force a fine-tune

| # | Scenario | What the base SLM does wrong | What fine-tuning fixes |
|---|----------|------------------------------|------------------------|
| A | **Site-specific log shorthand** | Misreads maintenance-log abbreviations ("brg", "spdl drift", "RPM hunting") | Learns the plant's vocabulary → correct triage from notes |
| B | **Calibrated confidence** | Over-escalates (timid) or misses real faults | Confidence + NORMAL/WATCH/ANOMALY thresholds match reality |
| C | **Strict JSON at 1B** | Breaks schema, adds prose, drops fields | Reliable structured output → fewer retries |
| D | **Teacher→student distillation** | Local calls weaker than the central LLM's | Learns from the big model's diagnoses → resolves more locally |
| E | **New machine / new sensor** | No prior for a newly added sensor (e.g. thermal-camera reading) | Maps the new signal to verdicts |
| F | **Latency/size budget** | 3B too slow on the target SBC | Tuned 1B matches 3B accuracy within CPU budget |

### Detailed scenarios

**Scenario A — Reading the plant's maintenance logs.**
The edge prompt includes the local maintenance log (spec 02). Real logs are terse
and idiomatic ("repl. brg 6204, spdl runout 0.02, recheck next PM"). A base model
guesses. Fine-tune on a few hundred of the plant's historical log lines paired with
their correct interpretation so the SLM grounds its triage in the notes.

**Scenario B — Stop crying wolf.**
Out of the box the SLM might escalate on every transient vibration spike. Each
needless escalation costs bandwidth and a large-model invocation. Using the twin,
generate thousands of windows labeled from `_ground_truth` (true NORMAL vs. true
ANOMALY) and fine-tune so the model's `state` and `confidence` are *calibrated* —
escalate when it matters, stay quiet otherwise. Target: escalation **precision** up,
time-to-detect unchanged.

**Scenario C — JSON that always parses.**
Small models drift from the required schema under load. Fine-tune on
(input → exact JSON verdict) pairs so the model emits clean, schema-valid JSON
without a retry loop. Measure JSON validity rate before/after.

**Scenario D — Distilling the supervisor.**
The central LLM's diagnoses are higher quality. Log `(edge input, central diagnosis)`
pairs during normal operation, then fine-tune the edge SLM to imitate the teacher.
Over successive rounds the edge resolves more cases locally and the escalation rate
drops — a self-improving loop fed by the twin.

**Scenario E — Onboarding a new machine.**
Add a third machine type (e.g. an injection-molding press with new sensors). The
base model has no signature priors. Generate labeled twin data for the new machine
and fine-tune (or train a small per-machine adapter) so triage quality matches the
existing fleet.

**Scenario F — Shrinking to fit.**
The target edge box can only run a 1B model in real time. Fine-tune the 1B on twin
+ distillation data until its triage accuracy matches the untuned 3B, then deploy the
1B. You buy accuracy with data instead of parameters.

---

## Where the training data comes from

1. **Simulator ground truth (primary).** Run scenarios in the twin; each sample's
   `_ground_truth` gives the label. Render the same window the edge would see → the
   correct `{state, confidence, summary, suspected_cause, recommend_escalate}` JSON.
2. **Distillation from the central LLM.** Capture `(edge input → central diagnosis)`
   pairs from live/simulated escalations (Scenario D).
3. **Historical plant logs.** Real maintenance notes + outcomes for vocabulary and
   real-world grounding (Scenarios A, E).
4. **Hard-negative mining.** Collect cases where base vs. tuned disagree with ground
   truth and add them back to the set.

### Dataset format (instruction-tuning JSONL)
```json
{"messages": [
  {"role": "system", "content": "You are an on-device triage agent for a cnc_mill..."},
  {"role": "user", "content": "<rendered 30s window + trends + thresholds + log>"},
  {"role": "assistant", "content": "{\"state\":\"ANOMALY\",\"confidence\":0.82,\"summary\":\"vibration and motor temp rising together\",\"suspected_cause\":\"bearing wear\",\"recommend_escalate\":true}"}
]}
```

---

## Method (lightweight, edge-friendly)

- **Technique:** **QLoRA** (4-bit base + low-rank adapters) — trains on a single
  consumer GPU, produces a small adapter, leaves the base weights shared.
- **Tooling:** [Unsloth](https://github.com/unslothai/unsloth) or
  [Axolotl](https://github.com/axolotl-ai-cloud/axolotl) for training; export to
  **GGUF** and serve via **Ollama** with a custom `Modelfile`.
- **Per-machine adapters:** keep one small base, swap LoRA adapters per machine type
  (mill vs. pump) instead of shipping separate full models.
- **Quantize** the merged/served model (Q4_K_M) so it fits the edge box.

### Ollama deployment sketch
```dockerfile
# Modelfile
FROM llama3.2:3b
ADAPTER ./mill-triage-lora.gguf
SYSTEM "You are an on-device triage agent for a CNC mill. Respond only in the JSON schema."
```
```bash
ollama create mill-triage -f Modelfile
# point edge-01 config `model:` at "mill-triage"
```

---

## Evaluation (base vs. fine-tuned)

Hold out twin runs the model never trained on, then compare:

| Metric | Why it matters |
|--------|----------------|
| Escalation **precision / recall** | core triage quality (vs. `_ground_truth`) |
| **Time-to-detect** | did tuning preserve/improve responsiveness? |
| **False-alarm rate** | bandwidth/cost + alert fatigue |
| **JSON validity rate** | reliability of structured output |
| **Local-resolution rate** | how often the edge correctly avoids escalating |
| **Latency / tokens-per-sec** on target HW | fits the edge budget? |

Ship the tuned model only if it beats the base on precision/recall **without**
regressing time-to-detect or latency.

---

## How this slots into the roadmap

This is a **Phase 3.5** activity (after [`specs/06`](./specs/06-implementation-roadmap.md)
Phase 3 adds the SLM): collect twin + distillation data → QLoRA fine-tune →
evaluate against held-out runs → deploy via Ollama adapter → re-run the demo and
compare the scorecard. The same loop can run continuously (Scenario D) as the twin
generates more labeled experience.

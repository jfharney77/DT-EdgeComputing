# Use Case 2 (alt): Fine-Tuning the Edge SLMs for Smart-Home Energy & Appliance Health

> Companion to [`USE_CASE_2.md`](./USE_CASE_2.md). Same system (two edge SLMs + a
> central Home Energy Hub LLM, see [`ARCHITECTURE.md`](./ARCHITECTURE.md)), but
> focused on **why and how you would fine-tune the small models on the appliances**
> to outperform the off-the-shelf base models.

## Why fine-tune at the edge at all?

A smart-home appliance controller runs a tiny model on cheap embedded hardware, and
every home is different. A generalist SLM doesn't know *your* routines, *your*
appliance models, or *your* tariff. Fine-tuning pays off in ways that matter
especially for the home:

1. **Privacy by design** → a capable on-device model means occupancy/behavior data
   never has to leave the house for the cloud to interpret it.
2. **Fewer false alerts** → it learns your household's normal rhythms (EV charging at
   2am, morning pre-heat) instead of flagging them.
3. **Reliable local decisions** → faster, schema-valid load-shedding and triage with
   no cloud round-trip.
4. **Smaller model, same accuracy** → a tuned 1B fits the appliance's controller.

As in Use Case 1, the digital twin emits `_ground_truth` on every sample — free,
perfectly-labeled data for training and evaluation.

---

## Scenarios that force a fine-tune

| # | Scenario | What the base SLM does wrong | What fine-tuning fixes |
|---|----------|------------------------------|------------------------|
| A | **Household-specific baselines** | Flags normal routines (night EV charge, pre-heat) as anomalies | Learns this home's patterns → fewer false alerts |
| B | **Appliance-model signatures** | Treats a specific heat pump's normal short-cycle as a fault | Per-appliance-model normal behavior |
| C | **Tariff & breaker reasoning** | Math errors on peak/off-peak + load limits | Reliable energy-policy decisions |
| D | **Teacher→student distillation** | Local load-shedding weaker than the hub's | Learns the hub LLM's decisions → acts locally |
| E | **On-device privacy replacement** | Needs the cloud to interpret rich telemetry | Capable tuned model keeps data in the home |
| F | **Homeowner-facing notifications** | Generic/verbose alerts; wrong tone/language | Concise, localized, household-appropriate messages |

### Detailed scenarios

**Scenario A — Learn the household, not the textbook.**
Out of the box the SLM thinks a 6 kW draw at 2am is suspicious. In *this* home it's
the nightly EV charge. Using the twin (and, in production, the home's own history),
generate labeled windows of normal-for-this-home behavior and fine-tune so routine
patterns read as `NORMAL`. Target: false-alarm rate down sharply, real faults still
caught.

**Scenario B — Per-appliance-model behavior.**
Different heat-pump models short-cycle differently by design. A base model can't know
which oscillations are benign. Fine-tune a small per-appliance adapter on that
model's normal-vs-fault signatures so it doesn't escalate normal cycling.

**Scenario C — Energy-policy reasoning.**
The edge SLM must reason "combined draw would exceed the 60A main → throttle" and
"price spike at 5pm → finish charging by 4:45." Small models are shaky at this
multi-step numeric reasoning. Fine-tune on (situation → correct action) pairs so
tariff-aware, breaker-aware decisions are dependable.

**Scenario D — Distilling the hub.**
The Home Energy Hub LLM makes the best whole-home calls. Log
`(appliance input + peer context → hub decision)` pairs and fine-tune the edge SLM to
imitate them. Over time appliances make more good decisions **locally**, which is
exactly what you want for instant load-shedding and offline resilience.

**Scenario E — Keep it in the house.**
Privacy is the headline edge driver here. If the base SLM is too weak and you'd
otherwise call the cloud, fine-tuning a small model to be "good enough" on-device
removes that dependency entirely — occupancy and routine data never leave the home.

**Scenario F — Talk like a homeowner's assistant.**
User-facing alerts ("Your heat pump may have a refrigerant leak — I've capped its
power and suggest booking service") need the right brevity, tone, and language.
Fine-tune on curated notification examples for clear, localized messaging.

---

## Where the training data comes from

1. **Simulator ground truth (primary).** Twin scenarios → `_ground_truth` labels for
   each appliance window → correct triage/decision JSON.
2. **Distillation from the hub LLM.** `(appliance + peer context → hub decision)`
   pairs (Scenario D).
3. **The home's own history.** Real per-home usage logs for baselines and routines
   (Scenarios A, B) — kept on-device for privacy.
4. **Hard-negative mining.** Disagreements between base/tuned and ground truth fed
   back in.

### Dataset format (instruction-tuning JSONL)
```json
{"messages": [
  {"role": "system", "content": "You are an on-device controller for a heat-pump HVAC..."},
  {"role": "user", "content": "<rendered window + trends + power budget + tariff + peer intent>"},
  {"role": "assistant", "content": "{\"state\":\"WATCH\",\"confidence\":0.71,\"summary\":\"compressor temp rising, pressure drifting down\",\"suspected_cause\":\"early refrigerant loss\",\"recommend_escalate\":false}"}
]}
```

---

## Method (lightweight, edge-friendly)

- **Technique:** **QLoRA** (4-bit base + low-rank adapters) — single-GPU training,
  tiny adapter artifacts.
- **Tooling:** [Unsloth](https://github.com/unslothai/unsloth) or
  [Axolotl](https://github.com/axolotl-ai-cloud/axolotl); export **GGUF**, serve via
  **Ollama** Modelfile.
- **Per-appliance adapters:** one shared base, swap a LoRA adapter per appliance
  (HVAC vs. charger) — and optionally per appliance *model* (Scenario B).
- **Quantize** (Q4_K_M) to fit the appliance controller.

### Ollama deployment sketch
```dockerfile
# Modelfile
FROM llama3.2:3b
ADAPTER ./hvac-controller-lora.gguf
SYSTEM "You are an on-device controller for a heat-pump HVAC. Respond only in the JSON schema."
```
```bash
ollama create hvac-controller -f Modelfile
# point hvac-01 config `model:` at "hvac-controller"
```

---

## Evaluation (base vs. fine-tuned)

Hold out twin runs the model never trained on, then compare:

| Metric | Why it matters |
|--------|----------------|
| **False-alarm rate** | the #1 smart-home pain point |
| Fault **precision / recall** | real problems still caught (vs. `_ground_truth`) |
| **Decision correctness** | tariff/breaker actions match the optimal choice |
| **JSON validity rate** | reliable structured output |
| **Time-to-detect** | responsiveness preserved |
| **Latency / tokens-per-sec** on target HW | fits the appliance budget? |

Ship the tuned model only if false alarms drop **without** missing real faults or
blowing the latency budget.

---

## How this slots into the roadmap

A **Phase 3.5** activity (after [`specs/06`](./specs/06-implementation-roadmap.md)
Phase 3 adds the SLM): collect twin + distillation + per-home data → QLoRA fine-tune
→ evaluate on held-out runs → deploy via Ollama adapter → re-run the demo and compare
the scorecard. Distillation from the hub (Scenario D) can run as a continuous,
self-improving loop while keeping all sensitive data on-device.

# Spec 15 — Physical Realism

> **Improvement spec** (from [`../CRITICISMS.md`](../CRITICISMS.md) §2 / group E). Raise the
> fidelity of the sensing model and fault physics so the detection and fine-tuning stories are
> credible. Amends spec 01 (simulator) and the `config/*.yaml` / `sim/faults.py` values.

## Purpose
The simulator models each sensor as `baseline + cyclic + workload_coupling·workload + noise +
Σ(linear fault deltas)` at **1 Hz**, with faults as independent additive deltas scaled
linearly by severity. Directions are correct and pedagogically clear, but several specifics
are physically off: 1 Hz can't represent vibration/acoustic content or catch sub-second tool
breakage; the hydraulic pump's pressures are an order of magnitude too low; refrigerant faults
are modeled with a single pressure; EV connector alarms exceed the IEC touch-temperature
limit; and real faults are non-linear, coupled, and noisy. This spec closes those gaps (see
CRITICISMS §2 for citations).

## Requirements

### R1 — multi-rate / feature-based sensing
High-rate phenomena (vibration, acoustic, acoustic-emission) are modeled as **pre-computed
health indices / spectral features** — e.g. RMS in the ISO 10816/20816 10–1000 Hz band,
bearing-envelope defect-frequency energy (BPFO/BPFI), crest factor — **or** their channel
sample rate is raised, with the per-channel rate documented. Slow channels (temperature,
pressure) stay ~1 Hz. Tool breakage becomes detectable (it is a sub-second transient today
lost at 1 Hz).

### R2 — realistic hydraulic pressures
Either rescale `config/pump.yaml` to industrial norms (system pressure ~**100–350 bar**) with
matching fault deltas/thresholds, **or** explicitly relabel the asset as a **lubrication /
coolant transfer pump** (for which ~8 bar is plausible) and say so in `USE_CASE.md`. Today's
8-bar "hydraulic pump" is ~10–40× below industrial hydraulic pressure.

### R3 — richer refrigerant model
Add **high-side pressure** and **superheat/subcool** to the heat pump so a refrigerant leak is
distinguishable from an airflow or metering-device fault (one suction pressure cannot separate
them). Keep the realistic ~8-bar R-410A suction value.

### R4 — IEC-correct EV thermal model
Separate **touch temperature** (≤ 50 °C metal / 60 °C non-metal per IEC 62196-1) from
**terminal temperature** (a ~50 K rise limit), and model **continuous current derating** with
temperature rather than the current step-ish derate in `_connector_overheat`.

### R5 — non-linear, coupled fault signatures
Faults become non-additive and path-dependent: severity maps to a **degradation state** with
characteristic signatures that interact with load and temperature (e.g. bearing wear excites
specific defect frequencies whose amplitude depends on spindle load; refrigerant loss shifts
the whole cycle's operating point). Retire the pure `delta = severity · constant` model.

### R6 — sensor imperfections
Add optional **drift, calibration bias, dropouts/missing samples, and correlated/coloured
noise**, behind a config toggle (clean ↔ messy). Messy data is what makes on-device triage
genuinely hard and gives fine-tuning (spec 07) something real to improve.

### R7 — operating-point-aware thresholds
Alarm limits normalize by load/ambient (a heavily-loaded healthy machine shouldn't look like a
lightly-loaded faulty one). The central node can push normalized limits (the control path
already exists).

## Acceptance criteria
- The vibration/acoustic channels expose spectral/health features (or a documented high rate),
  and an injected tool-breakage transient is detectable.
- Pump pressures fall within cited industrial ranges **or** the asset is relabeled and
  documented.
- A refrigerant-leak run is distinguishable from an airflow fault via superheat/high-side data.
- EV derating is continuous and touch-vs-terminal temperatures obey IEC 62196 limits.
- With the "messy sensor" toggle on, base-model triage accuracy measurably drops (per
  `finetune.evaluate` / `experiments.run_scenarios`), and the scorecard still computes.

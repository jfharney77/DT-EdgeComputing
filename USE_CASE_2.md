# Digital Twin (Use Case 2): Hierarchical Edge LLM for Smart-Home Energy & Appliance Health

![Smart home energy](./assets/hvac-heatpump-1.jpg)

## One-line summary
A digital twin of a smart home where **two edge devices** each run a **small
language model (SLM)** to manage one high-power appliance — watching its energy
use and health in real time — while coordinating directly with each other to stay
under the home's electrical limit, and escalating hard problems to a **central
Home Energy Hub running a large language model (LLM)** that optimizes the whole
home against the electricity tariff and flags appliances that need service.

> This is the **same architecture** as [`USE_CASE.md`](./USE_CASE.md) (two edge
> SLMs + one central LLM over MQTT) applied to a different domain. The
> [`specs/`](./specs/) and [`ARCHITECTURE.md`](./ARCHITECTURE.md) are
> use-case-agnostic — only the domain mapping below changes.

---

## The scenario

A home has two big, "controllable" loads on a single electrical supply:

| Edge device | Appliance | Sensors it watches |
|-------------|-----------|--------------------|
| `hvac-01`   | Heat-pump HVAC | power_draw, compressor_temp, refrigerant_pressure, room_temp_error, vibration |
| `evse-01`   | EV charger     | charge_power, charge_current, connector_temp, grid_voltage |

A third device, `home-hub-01`, is the **Home Energy Hub**. It does not control an
appliance directly — it reasons across both to optimize cost and catch faults.

### What each tier does

**Edge tier (small model, on/near the appliance):**
- Ingests its appliance's telemetry.
- Converts recent values + trend into a short natural-language status.
- Classifies health as `NORMAL`, `WATCH`, or `ANOMALY` (e.g. HVAC short-cycling,
  refrigerant low; charger connector overheating).
- Manages its own energy use within limits it's been given.
- **Escalates** to the hub on low-confidence faults or budget conflicts.

**Central tier (large model, the home hub):**
- Receives escalations from either appliance.
- Optimizes the **whole home**: shifts the EV charge into cheap off-peak hours,
  pre-heats/cools before a price spike, keeps total draw under the main breaker.
- Diagnoses appliance faults that warrant a **service call**.
- **Pushes back** new setpoints, charge schedules, or power caps.

**Peer-to-peer (edge ↔ edge) — the headline behavior here:**
- Before starting a high-draw cycle, an appliance **broadcasts its intent**. The
  neighbour throttles itself so their combined draw stays under the main breaker —
  instant, local **load-shedding** with no round-trip to the hub or the cloud.

---

## Why this is a good edge-computing use case

The same four classic edge drivers apply, and one is especially sharp here:

1. **Latency** — load-shedding must happen in milliseconds to avoid tripping the
   breaker; you cannot wait for a cloud round-trip.
2. **Privacy** — appliance telemetry reveals **occupancy and daily routine**
   (when you're home, asleep, away). Keeping triage local is a real privacy win.
3. **Resilience** — the home must keep managing power even when the internet is
   down. Edge autonomy makes that possible.
4. **Cost / bandwidth** — only summaries and decisions go upstream, not a constant
   stream of high-frequency power readings.

---

## What "digital twin" means here

Identical three-layer structure to Use Case 1:

1. **Physical-process simulation** — generates realistic appliance telemetry and
   lets you **inject faults** (refrigerant leak, connector overheat, grid brownout).
2. **Behavioral model** — the edge + hub LLM agents reacting to that data.
3. **Observability / state mirror** — `state.json` + dashboard reflecting each
   appliance's health, energy use, peer coordination, and hub decisions.

You can then run **what-if experiments**: inject a fault, simulate a price spike,
or force a breaker-limit conflict and watch how the tiers coordinate.

---

## Demonstration storyline (the "happy path" to build toward)

1. Both appliances run normally; edge SLMs report `NORMAL`. No traffic to the hub.
2. The EV charger begins a session and **broadcasts a peer alert**: "drawing 6 kW."
3. The HVAC's SLM sees that combined draw would exceed the main breaker and
   **throttles its compressor locally** — no hub involvement (peer load-shedding).
4. You inject a **refrigerant_leak** into the HVAC.
5. `hvac-01`'s SLM sees pressure falling + compressor temp rising + power climbing,
   flags `ANOMALY` with low confidence, and **escalates** to the hub.
6. `home-hub-01`'s LLM diagnoses "likely refrigerant leak — schedule service,"
   and **pushes a reduced power cap** to the HVAC to limit damage until the visit.
7. The dashboard shows the whole chain: peer coordination → fault → local triage →
   escalation → hub reasoning → control pushed back down.

---

## Tech stack
Identical to Use Case 1 (Ollama + small/large open models, MQTT/Mosquitto, Python,
Streamlit). See [`USE_CASE.md`](./USE_CASE.md#tech-stack-all-free--open-source).

---

## Domain mapping vs. Use Case 1

| Concept | Use Case 1 (factory) | Use Case 2 (smart home) |
|---------|----------------------|--------------------------|
| Edge device A | CNC mill | Heat-pump HVAC |
| Edge device B | Hydraulic pump | EV charger |
| Central node | Plant supervisor | Home Energy Hub |
| Edge SLM job | Maintenance triage | Health triage + local energy mgmt |
| Central LLM job | Cross-machine root cause | Whole-home optimization + service triage |
| Peer-to-peer | "watch the shared coolant loop" | **load-shedding under the breaker limit** |
| Faults | bearing_wear, seal_leak, … | refrigerant_leak, connector_overheat, … |

---

## Wired up so far (Phase 1)

The physical-process simulator already supports this use case (it reuses the same
engine). New configs and fault profiles were added:

- `config/hvac.yaml`, `config/ev_charger.yaml`
- HVAC faults: `refrigerant_leak`, `short_cycling`, `fan_motor_wear`
- Charger faults: `connector_overheat`, `grid_brownout`, `charge_fault`

Run it (no installs / no broker needed):
```bash
python3 -m sim.run_simulator --config config/hvac.yaml --dry-run --ticks 5
python3 -m sim.run_simulator --config config/ev_charger.yaml --dry-run --ticks 5
```

# Spec 01 — Physical-Process Simulation

## Purpose
Generate realistic, controllable sensor telemetry for each machine, and allow
**faults** to be injected at runtime. This is the "physical" half of the digital
twin — the thing the rest of the system observes.

## Requirements

### R1 — One simulator process per machine/device
Each asset has its own simulator process publishing to MQTT. The implemented assets
span both use cases: factory `cnc_mill` and `hydraulic_pump`; smart-home `hvac` and
`ev_charger`. The engine is config-driven, so adding an asset is a new YAML config +
(if it has new failure modes) new fault profiles — no engine change.

### R2 — Sensor signal model
Each sensor value = `baseline + daily/cyclic component + noise + fault effect`.

CNC mill (`edge-01`):
| Sensor | Unit | Normal range | Notes |
|--------|------|--------------|-------|
| `vibration` | mm/s | 0.5–2.0 | rises with bearing wear |
| `motor_temp` | °C | 35–65 | rises with load + wear |
| `spindle_load` | % | 20–80 | driven by simulated workload cycle |
| `acoustic` | dB | 60–75 | rises with mechanical fault |

Hydraulic pump (`edge-02`):
| Sensor | Unit | Normal range | Notes |
|--------|------|--------------|-------|
| `inlet_pressure` | bar | 1.0–2.0 | drops on intake blockage |
| `outlet_pressure` | bar | 8–12 | drops on seal leak |
| `oil_temp` | °C | 40–70 | rises on overload |
| `flow_rate` | L/min | 30–50 | drops on leak/blockage |

Heat-pump HVAC (`hvac-01`, Use Case 2):
| Sensor | Unit | Normal range | Notes |
|--------|------|--------------|-------|
| `power_draw` | W | 800–2500 | rises with load/fault |
| `compressor_temp` | °C | 50–85 | rises on refrigerant loss |
| `refrigerant_pressure` | bar | 8–15 | drops on leak |
| `room_temp_error` | °C | 0–1.5 | grows when the unit can't hold setpoint |
| `vibration` | mm/s | 0.3–1.5 | rises with fan/compressor wear |

EV charger (`evse-01`, Use Case 2):
| Sensor | Unit | Normal range | Notes |
|--------|------|--------------|-------|
| `charge_power` | W | 0–7400 | drops on fault/brownout |
| `charge_current` | A | 0–32 | derates on overheat |
| `connector_temp` | °C | 25–50 | rises on connector overheat |
| `grid_voltage` | V | 230–245 | sags on grid brownout |

### R3 — Publish cadence
Publish a telemetry sample at a configurable rate (default **1 Hz**). Make rate a
config value so you can speed up demos.

### R4 — Fault injection
Support injectable fault profiles that gradually or abruptly perturb signals:

| Fault | Machine | Effect |
|-------|---------|--------|
| `bearing_wear` | cnc_mill | vibration + motor_temp + acoustic ramp up over N minutes |
| `tool_breakage` | cnc_mill | sudden acoustic + load spike |
| `seal_leak` | hydraulic_pump | outlet_pressure + flow_rate slow decline |
| `intake_blockage` | hydraulic_pump | inlet_pressure drop, oil_temp rise |
| `refrigerant_leak` | hvac | pressure ↓, compressor_temp ↑, power ↑, room error ↑ |
| `short_cycling` | hvac | rapid power / vibration / temp elevation |
| `fan_motor_wear` | hvac | vibration + power_draw rise |
| `connector_overheat` | ev_charger | connector_temp ↑, current/power derate |
| `grid_brownout` | ev_charger | grid_voltage ↓, charge_power ↓ |
| `charge_fault` | ev_charger | charge_power + current drop out |

Faults are triggered via a control MQTT topic (see spec 04) or a small CLI, so you
can run experiments live. Each fault has: type, severity (0–1), onset (immediate /
ramp), and duration.

### R5 — Reproducibility
Accept a random seed so a scenario can be replayed identically.

## Telemetry message (published)
```json
{
  "device_id": "edge-01",
  "machine": "cnc_mill",
  "ts": "2026-06-25T14:58:03.001Z",
  "sensors": { "vibration": 1.4, "motor_temp": 58.2, "spindle_load": 63, "acoustic": 71 },
  "_ground_truth": { "active_fault": "bearing_wear", "severity": 0.35 }
}
```
> `_ground_truth` is the *true* fault state. The edge model never sees it — it is
> only used by the dashboard/evaluation to score how well the twin detected the
> fault. Strip it before the SLM prompt.

## Suggested implementation
- Pure Python (`numpy` for noise, `paho-mqtt` to publish).
- One class `MachineSimulator(config)` with a `.step()` method per tick.
- A `faults.py` registry mapping fault name → signal-modifier function.

## Acceptance criteria
- Running two simulators publishes plausible streams at 1 Hz.
- Injecting `bearing_wear` visibly ramps vibration/temp over the configured window.
- Setting the same seed reproduces an identical run.

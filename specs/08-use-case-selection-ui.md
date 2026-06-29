# Spec 08 — Use-Case Selection UI

## Purpose
Let an operator switch the active **use case** (factory predictive maintenance vs.
smart-home energy & appliance health) from the dashboard, so one running install can be
pointed at either domain without editing code. The two use cases already share one
architecture and differ only in their topic `root` and which edge/sim device pairs make
them up (`USE_CASE.md` / `USE_CASE_2.md`); this spec makes that switch a UI action.

> **One build, two domains.** This is the UI-facing counterpart of the "two use cases,
> one build" principle in spec 06. Selection only changes *which* configured devices the
> dashboard and twin focus on; it does not regenerate configs.

## Component: use-case registry
A declarative registry, `config/usecases.yaml`, is the single source of truth for what
use cases exist and what each contains:
```yaml
factory:
  label: "Factory predictive maintenance"
  root: factory
  blurb: "CNC mill + hydraulic pump → plant supervisor"
  devices:
    - { edge: config/edge-01.yaml, sim: config/mill.yaml }
    - { edge: config/edge-02.yaml, sim: config/pump.yaml }
home:
  label: "Smart-home energy & appliance health"
  root: home
  devices:
    - { edge: config/edge-hvac.yaml, sim: config/hvac.yaml }
    - { edge: config/edge-evse.yaml, sim: config/ev_charger.yaml }
```
The **active selection** persists to `config/active.yaml` (`use_case: factory`) so it
survives restarts and so headless tools (sim/edge runners, a future state mirror) can read
the same choice.

> Adding a use case = a new entry in `config/usecases.yaml` (+ its device configs). No UI
> or server code changes — same config-driven ethos as adding a machine (spec 01/02).

## Requirements
- **R1 — list use cases:** the dashboard shows every entry in the registry with its label
  and blurb, highlighting the active one.
- **R2 — switch:** selecting a use case writes `config/active.yaml` and immediately
  re-renders the device list (the edge devices belonging to the newly active case).
- **R3 — scope the rest of the UI:** all other panels (model selection in spec 09, the
  Context Visualizer links in spec 10, and any future twin/timeline view) operate only on
  the active use case's devices and its topic `root`.
- **R4 — single source of truth:** the registry is the only place device membership is
  declared; the dashboard must not hard-code device lists.

## Dashboard API (reference implementation)
`twin/dashboard.py` (stdlib `http.server`):
- `GET  /api/usecases` → `{ usecases: {...registry...}, active: "factory" }`
- `GET  /api/active` → `{ use_case }`
- `POST /api/active {use_case}` → validates against the registry, writes
  `config/active.yaml`, returns the new device list.

## Acceptance criteria
- The dashboard lists both use cases and marks the active one.
- Selecting the other use case updates `config/active.yaml` and the device list switches
  from the factory pair to the smart-home pair (or back) without a manual reload.
- An unknown `use_case` is rejected (400) and the active selection is unchanged.

"""Physical-realism behaviours (spec 11 / spec 15). Deterministic via a virtual clock."""
from edge.run_edge import load_config
from sim.machine_simulator import MachineSimulator


def _run(cfg_path, fault=None, sev=0.0, ticks=25, imperfections=None):
    cfg = load_config(cfg_path)
    if imperfections is not None:
        cfg = {**cfg, "imperfections": imperfections}
    clk = {"t": 0.0}
    sim = MachineSimulator(cfg, clock=lambda: clk["t"])
    if fault:
        sim.inject(fault, severity=sev, onset="immediate")
    sensors = {}
    for _ in range(ticks):
        clk["t"] += 1.0
        sensors = sim.step()["sensors"]
    return sensors


# --- R2: realistic hydraulic pressures ---------------------------------------
def test_hydraulic_outlet_pressure_is_industrial_scale():
    assert 150 < _run("config/pump.yaml")["outlet_pressure"] < 210   # ~180 bar, not ~8


def test_seal_leak_drops_outlet_below_alarm():
    assert _run("config/pump.yaml", "seal_leak", 1.0)["outlet_pressure"] < 120


# --- R3: refrigerant leak distinguishable from short-cycling via superheat ----
def test_superheat_separates_leak_from_short_cycling():
    leak = _run("config/hvac.yaml", "refrigerant_leak", 0.9)["superheat"]
    cyc = _run("config/hvac.yaml", "short_cycling", 0.9)["superheat"]
    assert leak > cyc + 5          # a leak raises superheat; short-cycling doesn't


# --- R4: EV terminal temp runs hotter than the touch surface; current derates --
def test_ev_terminal_hotter_than_touch_and_derates():
    clean = _run("config/ev_charger.yaml")
    hot = _run("config/ev_charger.yaml", "connector_overheat", 1.0)
    assert hot["terminal_temp"] > hot["connector_temp"]
    assert hot["terminal_temp"] > 90
    assert hot["charge_current"] < clean["charge_current"]    # continuous derating


# --- R1: bearing-envelope health index responds to bearing wear --------------
def test_bearing_env_health_index_rises_with_wear():
    clean = _run("config/mill.yaml")["bearing_env"]
    worn = _run("config/mill.yaml", "bearing_wear", 0.8)["bearing_env"]
    assert worn > clean + 2


# --- R6: sensor imperfections perturb otherwise-clean readings ----------------
def test_imperfections_change_readings():
    clean = _run("config/mill.yaml")
    messy = _run("config/mill.yaml",
                 imperfections={"enabled": True, "bias_std": 0.05,
                                "drift_step": 0.01, "dropout_prob": 0.1})
    assert any(abs(clean[s] - messy[s]) > 1e-6 for s in clean)   # measurably different

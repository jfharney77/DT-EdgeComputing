"""Determinism & concurrency (spec 11 / spec 13).

- The simulator is byte-reproducible given a seed + tick sequence on an injected clock.
- Ramp-onset faults advance under the virtual clock (they couldn't before spec 13 R2).
- TwinState survives concurrent apply()/snapshot() from two threads with no error.
"""
import threading

from edge.run_edge import load_config
from sim.machine_simulator import MachineSimulator
from twin.engine import TwinEngine


def _run(seed_cfg, ticks):
    clk = {"t": 0.0}
    sim = MachineSimulator({**seed_cfg, "seed": 7}, clock=lambda: clk["t"])
    out = []
    for _ in range(ticks):
        clk["t"] += 1.0
        out.append(sim.step()["sensors"])
    return out


def test_simulator_is_reproducible_under_virtual_clock():
    cfg = load_config("config/mill.yaml")
    assert _run(cfg, 20) == _run(cfg, 20)     # identical seed + ticks ⇒ identical telemetry


def test_ramp_onset_detected_under_virtual_clock():
    clk = {"t": 0.0}
    eng = TwinEngine("factory", clock=lambda: clk["t"])
    machine = eng.edges[0].machine

    def step(n):
        for _ in range(n):
            clk["t"] += 1.0
            eng.step_once()

    step(2)
    # A ramp that grows over 6 virtual seconds — only advances because the sim shares the clock.
    eng.sims[machine].inject("bearing_wear", severity=1.0, onset="ramp", duration_s=6.0)
    step(10)
    sc = eng.get_state()["machines"][machine]["scorecard"]
    assert sc["detected"] is True
    assert sc["time_to_detect_s"] and sc["time_to_detect_s"] > 0   # a real latency, not 0


def test_twinstate_concurrent_access():
    clk = {"t": 0.0}
    eng = TwinEngine("factory", clock=lambda: clk["t"])
    errors = []

    def writer():
        try:
            for _ in range(200):
                clk["t"] += 1.0
                eng.step_once()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def reader():
        try:
            for _ in range(400):
                s = eng.get_state()
                # touch the structure to force iteration over the snapshot
                _ = [m["edge_state"] for m in s["machines"].values()]
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer), threading.Thread(target=reader),
               threading.Thread(target=reader)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, f"concurrent access raised: {errors[:3]}"

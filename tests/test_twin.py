"""Digital twin end-to-end on a virtual clock (spec 11 / spec 05).

Drives the whole chain (sim → edge → central → state mirror) deterministically and asserts
the mirror reflects an injected fault: detection, full timeline chain, active fault.
"""
import pytest

from edge.selftest import SCENARIO
from twin.engine import TwinEngine


@pytest.fixture
def twin():
    clk = {"t": 0.0}
    eng = TwinEngine("factory", clock=lambda: clk["t"])
    eng._clk = clk  # test handle
    return eng


def _step(eng, n):
    for _ in range(n):
        eng._clk["t"] += 1.0
        eng.step_once()


def test_fault_detected_and_full_chain(twin):
    machine = next(iter(twin.sims))
    fault = SCENARIO[machine][0]
    _step(twin, 2)                                  # NORMAL baseline
    twin.inject(machine, fault, severity=0.9)
    _step(twin, 4)

    s = twin.get_state()
    m = s["machines"][machine]
    assert m["edge_state"] == "ANOMALY"
    assert m["scorecard"]["detected"] is True
    assert any(f["machine"] == machine for f in s["active_faults"])

    types = {e["type"] for e in s["recent_events"]}
    assert {"fault_onset", "escalation", "diagnosis"} <= types


def test_normal_stays_normal(twin):
    _step(twin, 5)
    for m in twin.get_state()["machines"].values():
        assert m["edge_state"] == "NORMAL"

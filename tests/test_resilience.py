"""Resilience invariants (spec 11 / spec 02): edges never block on central.

Kills the central node mid-run (unsubscribe from the in-proc bus) and asserts the edges keep
escalating, the central goes silent, and diagnoses resume when it is restored.
"""
from common import topics
from edge.selftest import SCENARIO
from twin.engine import TwinEngine


def _step(eng, clk, n):
    for _ in range(n):
        clk["t"] += 1.0
        eng.step_once()


def _cycle(eng, clk, machine, fault):
    eng.clear(machine)
    _step(eng, clk, 3)
    eng.inject(machine, fault, severity=0.9, onset="immediate")
    _step(eng, clk, 3)


def _diags(eng):
    return sum(1 for e in eng.state.events if e["type"] == "diagnosis")


def test_edges_survive_central_outage_and_recover():
    clk = {"t": 0.0}
    eng = TwinEngine("factory", clock=lambda: clk["t"])
    machine = eng.edges[0].machine
    fault = SCENARIO[machine][0]

    _step(eng, clk, 2)
    _cycle(eng, clk, machine, fault)
    assert eng.state._escalation_count > 0 and _diags(eng) > 0     # baseline chain healthy

    # kill central
    removed = eng.bus.unsubscribe(eng.central.on_escalation)
    eng.bus.unsubscribe(eng.central.on_telemetry)
    assert removed == 1
    esc_before, diag_before = eng.state._escalation_count, _diags(eng)
    _cycle(eng, clk, machine, fault)
    assert eng.state._escalation_count > esc_before                # edges keep escalating
    assert _diags(eng) == diag_before                             # central is silent

    # restore central
    eng.bus.subscribe(f"{eng.root}/escalation", eng.central.on_escalation)
    eng.bus.subscribe(topics.telemetry_wildcard(eng.root), eng.central.on_telemetry)
    diag_before = _diags(eng)
    _cycle(eng, clk, machine, fault)
    assert _diags(eng) > diag_before                             # diagnoses resume

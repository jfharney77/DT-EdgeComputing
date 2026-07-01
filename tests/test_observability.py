"""Security & observability (spec 11 / spec 14): schema_version, metrics, schema check."""
from common import obs, ollama, topics
from edge import slm


def test_messages_carry_schema_version():
    from twin.engine import TwinEngine
    clk = {"t": 0.0}
    eng = TwinEngine("factory", clock=lambda: clk["t"])
    seen = []
    eng.bus.subscribe("factory/#", lambda t, p: seen.append(p))
    for _ in range(3):
        clk["t"] += 1.0
        eng.step_once()
    eng.inject(eng.edges[0].machine, "bearing_wear", severity=0.9)
    for _ in range(3):
        clk["t"] += 1.0
        eng.step_once()
    versioned = [p for p in seen if "schema_version" in p]
    assert versioned, "no versioned messages seen"
    assert all(p["schema_version"] == topics.MESSAGE_SCHEMA_VERSION for p in versioned)


def test_schema_ok_flags_unknown_major():
    log = obs.get_logger("test")
    assert topics.schema_ok({"schema_version": topics.MESSAGE_SCHEMA_VERSION}, log) is True
    assert topics.schema_ok({"schema_version": 999}, log) is False
    assert topics.schema_ok({}, log) is True          # absent ⇒ assume current


def test_fallback_metric_increments(monkeypatch):
    before = obs.metrics.snapshot().get("edge_model_fallback_total", 0)
    monkeypatch.setattr(ollama, "chat", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    classify = slm.make_slm_classifier({"machine": "cnc_mill", "root": "factory"})
    classify({"vibration": 4.0}, {}, {"vibration": {"direction": "high", "warn": 2.5, "alarm": 3.5}}, {})
    after = obs.metrics.snapshot()
    assert after["edge_model_fallback_total"] > before
    assert after["edge_triage_total"] >= 1


def test_prometheus_render():
    obs.metrics.incr("unit_test_counter")
    text = obs.metrics.prometheus()
    assert "dt_unit_test_counter" in text

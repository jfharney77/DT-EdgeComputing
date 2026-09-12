"""SLM fail-safe: deadline + circuit breaker + degraded notices (improvement spec #2).

Uses a **fixture Ollama** — a real stdlib HTTP server on localhost that sleeps past the
edge's deadline — so the timeout path is exercised end to end (urllib, socket timeout,
breaker, bus notice) rather than mocked away. A second handler answers instantly, standing
in for "Ollama came back".
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from common import messages, verdict
from edge import slm
from edge.edge_agent import EdgeAgent
from edge.run_edge import load_config

GOOD = {"state": "ANOMALY", "confidence": 0.9, "summary": "fixture",
        "suspected_cause": "bearing defect", "recommend_escalate": True}


class _Fixture(ThreadingHTTPServer):
    daemon_threads = True
    sleep_s = 0.0            # how long /api/chat stalls before answering

    def handle_error(self, *a):
        pass                 # the client hangs up on deadline — that is the point


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):                                    # noqa: N802 (stdlib naming)
        time.sleep(self.server.sleep_s)
        body = json.dumps({"message": {"content": json.dumps(GOOD)}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):                            # keep pytest output clean
        pass


@pytest.fixture
def fixture_ollama():
    srv = _Fixture(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


def _cfg(host: str, timeout_s: float, threshold: int = 2, retry_after_s: float = 60):
    cfg = load_config("config/edge-01.yaml")
    cfg["ollama_host"] = host
    cfg["slm"] = {"timeout_s": timeout_s, "failure_threshold": threshold,
                  "retry_after_s": retry_after_s}
    return cfg


def _window(cfg):
    """A window that trips every rule, so the rule fallback is clearly distinguishable."""
    eff = {s: dict(r) for s, r in cfg["rules"].items()}
    latest = {s: r["alarm"] * (1.3 if r["direction"] == "high" else 0.7)
              for s, r in eff.items()}
    trends = {s: "rising" for s in eff}
    return latest, trends, eff, cfg.get("cause_map", {})


def _host(srv) -> str:
    return f"http://127.0.0.1:{srv.server_address[1]}"


# ------------------------------------------------------------------ the deadline
def test_slow_ollama_is_cut_off_at_the_deadline(fixture_ollama):
    fixture_ollama.sleep_s = 2.0
    cfg = _cfg(_host(fixture_ollama), timeout_s=0.3, threshold=2)
    classify = slm.make_slm_classifier(cfg)
    t0 = time.perf_counter()
    v = classify(*_window(cfg))
    elapsed = time.perf_counter() - t0
    assert verdict.is_valid(v)                 # served by rules, not stalled
    assert elapsed < 2.0, f"triage waited {elapsed:.2f}s on a stalled model"


def test_breaker_opens_after_n_consecutive_timeouts_then_skips_the_model(fixture_ollama):
    fixture_ollama.sleep_s = 2.0
    cfg = _cfg(_host(fixture_ollama), timeout_s=0.3, threshold=2)
    classify = slm.make_slm_classifier(cfg)
    for _ in range(2):
        classify(*_window(cfg))
    assert classify.breaker.degraded
    # Circuit open ⇒ no HTTP call at all, so triage is now essentially free.
    t0 = time.perf_counter()
    classify(*_window(cfg))
    assert time.perf_counter() - t0 < 0.2


def test_breaker_recovers_without_a_restart(fixture_ollama):
    fixture_ollama.sleep_s = 2.0
    clk = {"t": 0.0}
    cfg = _cfg(_host(fixture_ollama), timeout_s=0.3, threshold=2, retry_after_s=60)
    classify = slm.make_slm_classifier(cfg, clock=lambda: clk["t"])
    for _ in range(2):
        classify(*_window(cfg))
    assert classify.breaker.degraded
    fixture_ollama.sleep_s = 0.0               # "Ollama restarted"
    classify(*_window(cfg))
    assert classify.breaker.degraded, "should not re-probe before retry_after_s"
    clk["t"] += 61                             # retry window elapsed
    v = classify(*_window(cfg))
    assert not classify.breaker.degraded
    assert v["summary"] == "fixture", "should be the model's verdict again, not rules"


# ------------------------------------------------------------------ the bus notice
def test_agent_publishes_a_degraded_notice_and_flags_its_status(fixture_ollama):
    fixture_ollama.sleep_s = 2.0
    cfg = _cfg(_host(fixture_ollama), timeout_s=0.3, threshold=1)
    cfg["triage_interval_s"] = 0
    classify = slm.make_slm_classifier(cfg)
    sent: list = []
    agent = EdgeAgent(cfg, lambda t, p, **kw: sent.append((t, p)), classify=classify)

    latest, *_ = _window(cfg)
    agent.on_telemetry("factory/cnc_mill/telemetry", messages.Telemetry(
        device_id="edge-01", machine="cnc_mill", ts="2026-09-11T00:00:00.000Z",
        sensors=latest).to_payload())

    degraded = [p for t, p in sent if t.endswith("/degraded")]
    assert degraded and degraded[0]["degraded"] is True
    assert degraded[0]["tier"] == "rules"
    assert "deadline" in degraded[0]["reason"]
    status = [p for t, p in sent if t.endswith("/status")]
    assert status and status[-1]["degraded"] is True


def test_twin_state_badges_the_device(fixture_ollama):
    from twin.state import TwinState
    st = TwinState("factory")
    st.apply("factory/edge-01/degraded",
             {"device_id": "edge-01", "machine": "cnc_mill", "degraded": True,
              "reason": "deadline 8s exceeded (8.1s)", "tier": "rules"})
    assert st.snapshot()["machines"]["cnc_mill"]["degraded"] is True
    st.apply("factory/edge-01/degraded",
             {"device_id": "edge-01", "machine": "cnc_mill", "degraded": False,
              "reason": "model answering again", "tier": "slm"})
    assert st.snapshot()["machines"]["cnc_mill"]["degraded"] is False


# --------------------------------------------------- the spec's end-to-end acceptance
def test_scenario_survives_ollama_dying_and_recovers(fixture_ollama, monkeypatch):
    """The spec's 'Done when': kill Ollama mid-scenario and the chain keeps running on
    rules with both devices badged degraded; bring it back and SLM mode returns with no
    process restart."""
    from twin.engine import TwinEngine

    monkeypatch.setenv("OLLAMA_HOST", _host(fixture_ollama))
    clk = {"t": 0.0}
    eng = TwinEngine("factory", edge_backend="slm", clock=lambda: clk["t"], seed=1234)
    for e in eng.edges:                                # tighten the fixture's deadline
        e.breaker.timeout_s = 0.3
        e.breaker.failure_threshold = 2
        e.breaker.retry_after_s = 60

    def step(n=1):
        for _ in range(n):
            clk["t"] += 1.0
            eng.step_once()

    step(2)
    assert not any(e.degraded() for e in eng.edges)

    fixture_ollama.sleep_s = 2.0                       # "Ollama stopped"
    eng.inject("cnc_mill", "bearing_wear", severity=0.9, onset="immediate")
    eng.inject("hydraulic_pump", "seal_leak", severity=0.9, onset="immediate")
    step(4)

    snap = eng.get_state()
    assert all(e.degraded() for e in eng.edges), "both edges should have fallen back"
    assert all(m["degraded"] for m in snap["machines"].values()), "dashboard badge missing"
    # The chain still ran end to end on rules while the model was dead.
    assert snap["metrics"]["escalations"] > 0
    assert snap["central"]["last_diagnosis"]

    fixture_ollama.sleep_s = 0.0                       # "Ollama restarted"
    clk["t"] += 61                                     # past retry_after_s
    step(2)
    assert not any(e.degraded() for e in eng.edges), "SLM mode should resume, no restart"
    assert not any(m["degraded"] for m in eng.get_state()["machines"].values())

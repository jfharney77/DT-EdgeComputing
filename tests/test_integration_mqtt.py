"""Broker-backed integration test (spec 11 R2). Opt-in: self-skips when no broker/paho.

Proves the *real* MQTT path (not the in-process bus): a CentralAgent subscribed over a live
broker consumes an escalation and publishes a diagnosis. Run a broker first, e.g.
`docker run -d -p 1883:1883 eclipse-mosquitto`, then `pytest -m integration`.
"""
import time

import pytest

pytestmark = pytest.mark.integration

HOST, PORT = "localhost", 1883


def _broker_or_skip():
    try:
        from common import mqtt_helpers
    except Exception as exc:                     # paho not installed
        pytest.skip(f"paho-mqtt unavailable: {exc}")
    try:
        client = mqtt_helpers.connect(HOST, PORT, client_id="pytest-probe")
    except Exception as exc:                     # no broker listening
        pytest.skip(f"no MQTT broker on {HOST}:{PORT}: {exc}")
    return mqtt_helpers, client


def test_escalation_yields_diagnosis_over_mqtt():
    mqtt_helpers, client = _broker_or_skip()
    from central.central_agent import CentralAgent

    cfg = {"device_id": "central-test", "root": "factory",
           "machine_relationships": {"shared_coolant_loop": ["cnc_mill", "hydraulic_pump"]}}

    def publish(topic, payload, qos=0, retain=False):
        mqtt_helpers.publish_json(client, topic, payload, qos=qos, retain=retain)

    agent = CentralAgent(cfg, publish)
    mqtt_helpers.subscribe_json(client, "factory/escalation", agent.on_escalation, qos=1)

    got = {}
    mqtt_helpers.subscribe_json(client, "factory/central/diagnosis",
                                lambda _t, p: got.update(p), qos=1)

    escalation = {"msg_id": "it-1", "device_id": "edge-01", "machine": "cnc_mill", "ts": "t",
                  "triage": {"state": "ANOMALY", "confidence": 0.7,
                             "suspected_cause": "bearing wear", "summary": "s"},
                  "implicated": {"sensor": "vibration", "value": 4.0, "alarm": 3.5,
                                 "direction": "high"}}
    mqtt_helpers.publish_json(client, "factory/escalation", escalation, qos=1)

    for _ in range(50):                          # up to ~5s for the round trip
        if got:
            break
        time.sleep(0.1)

    client.loop_stop(); client.disconnect()
    assert got.get("diagnosis", {}).get("scope") == "single_machine"
    assert got["trigger_device"] == "edge-01"

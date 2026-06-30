"""Thin MQTT helpers shared across devices (spec 04).

paho-mqtt is imported lazily so that --dry-run paths work with no install.
"""
from __future__ import annotations

import json
import os
from typing import Any, Callable, Optional


def resolve_host_port(host: str, port: int) -> tuple[str, int]:
    """Apply the MQTT_HOST / MQTT_PORT env overrides (used by Docker Compose, phase 6).

    Configs name `localhost`; in compose the broker is a service (e.g. `mosquitto`), so
    every container sets MQTT_HOST=mosquitto and no per-config edits are needed. The env
    only wins when set, so local runs are unaffected."""
    return os.environ.get("MQTT_HOST", host), int(os.environ.get("MQTT_PORT", port))


def connect(host: str, port: int, client_id: str):
    """Create, connect and return a started paho MQTT client (loop in a thread)."""
    import paho.mqtt.client as mqtt  # lazy import

    host, port = resolve_host_port(host, port)
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2, client_id=client_id
    )
    client.connect(host, port, keepalive=60)
    client.loop_start()
    return client


def publish_json(client, topic: str, payload: dict, qos: int = 0,
                 retain: bool = False) -> None:
    client.publish(topic, json.dumps(payload), qos=qos, retain=retain)


def subscribe_json(client, topic: str, on_message: Callable[[str, dict], None],
                   qos: int = 0) -> None:
    """Subscribe and dispatch decoded JSON messages to on_message(topic, payload)."""
    def _cb(_client, _userdata, msg):
        try:
            data = json.loads(msg.payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return
        on_message(msg.topic, data)

    client.message_callback_add(topic, _cb)
    client.subscribe(topic, qos=qos)

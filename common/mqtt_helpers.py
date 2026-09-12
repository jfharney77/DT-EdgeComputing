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


def _is_true(val: str | None) -> bool:
    return (val or "").strip().lower() in ("1", "true", "yes", "on")


def connect(host: str, port: int, client_id: str,
            will: Optional[tuple] = None, retry_s: float = 0.0):
    """Create, connect and return a started paho MQTT client (loop in a thread).

    ``will``: optional ``(topic, payload_dict)`` Last Will (spec 16 R3) — the broker
    publishes it (qos=1, retained) if this client dies without a clean DISCONNECT, so a
    crashed node flips its retained status to OFFLINE instead of looking healthy forever.

    ``retry_s``: if > 0, retry a refused initial connect with exponential backoff (capped
    at 30 s) for up to this many seconds — long-running services ride out a broker that is
    still starting. Default 0 keeps fail-fast semantics (tests probe by catching the raise).

    Optional hardening via env (phase 7) — all off by default so local/anonymous runs are
    unchanged:
      MQTT_USERNAME / MQTT_PASSWORD  broker auth (password_file on the broker side)
      MQTT_TLS=1                     enable TLS; MQTT_CA points at the CA cert to trust
      MQTT_TLS_INSECURE=1            skip server-hostname verification (self-signed dev certs)
    When MQTT_TLS is on and MQTT_PORT is unset, the port defaults to 8883.
    """
    import time

    import paho.mqtt.client as mqtt  # lazy import

    tls = _is_true(os.environ.get("MQTT_TLS"))
    if tls and "MQTT_PORT" not in os.environ and port == 1883:
        port = 8883
    host, port = resolve_host_port(host, port)

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)

    user = os.environ.get("MQTT_USERNAME")
    if user:
        client.username_pw_set(user, os.environ.get("MQTT_PASSWORD"))
    if tls:
        client.tls_set(ca_certs=os.environ.get("MQTT_CA") or None)
        if _is_true(os.environ.get("MQTT_TLS_INSECURE")):
            client.tls_insecure_set(True)
    if will is not None:
        will_topic, will_payload = will
        client.will_set(will_topic, json.dumps(will_payload), qos=1, retain=True)

    deadline = time.monotonic() + retry_s
    delay = 1.0
    while True:
        try:
            client.connect(host, port, keepalive=60)
            break
        except OSError as exc:
            if time.monotonic() + delay > deadline:
                raise
            print(f"[mqtt] connect to {host}:{port} failed ({exc}) — retrying in {delay:.0f}s")
            time.sleep(delay)
            delay = min(delay * 2, 30.0)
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

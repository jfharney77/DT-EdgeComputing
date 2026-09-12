"""Live digital-twin state mirror over MQTT (spec 05).

Subscribes to `{root}/#` on a real broker, aggregates everything into a TwinState, and
writes `twin/state.json` on every change (throttled). This is the broker-backed counterpart
of the in-process TwinEngine (twin/engine.py) used by the dashboard's demo mode.

  python -m twin.run_twin --use-case factory
"""
from __future__ import annotations

import argparse
import signal
import sys
import time

import yaml

from common import mqtt_helpers
from twin.state import TwinState


def main() -> int:
    ap = argparse.ArgumentParser(description="Digital-twin state mirror (MQTT)")
    ap.add_argument("--use-case", default="factory", help="key in config/usecases.yaml")
    ap.add_argument("--out", default="twin/state.json")
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--min-write-interval-s", type=float, default=0.5)
    args = ap.parse_args()

    with open("config/usecases.yaml", "r", encoding="utf-8") as fh:
        cases = yaml.safe_load(fh)
    if args.use_case not in cases:
        ap.error(f"unknown use case '{args.use_case}'")
    root = cases[args.use_case]["root"]

    state = TwinState(root, args.use_case)
    last_write = {"t": 0.0}

    def on_msg(topic, payload):
        state.apply(topic, payload)
        now = time.monotonic()
        if now - last_write["t"] >= args.min_write_interval_s:
            state.write(args.out)
            last_write["t"] = now

    client = mqtt_helpers.connect(args.host, args.port, client_id=f"twin-{args.use_case}",
                                  retry_s=120)               # startup backoff (spec 16 R3)
    mqtt_helpers.subscribe_json(client, f"{root}/#", on_msg, qos=0)
    print(f"[twin] mirroring {root}/# → {args.out}", file=sys.stderr)

    stop = {"go": True}
    signal.signal(signal.SIGINT, lambda *_: stop.update(go=False))
    while stop["go"]:
        signal.pause()

    state.write(args.out)
    client.loop_stop()
    client.disconnect()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

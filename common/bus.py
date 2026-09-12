"""Validated publish/consume helpers (improvement spec 2026-09-11 #3).

Every bus payload goes out through :func:`publish` and comes in through :func:`consume`, so
both ends agree on the contracts in ``common/messages.py``. A payload whose
``schema_version`` major we don't understand is rejected **loudly** — logged at ERROR and
counted — rather than half-parsed into a plausible-looking control action.

Transport-agnostic: ``publish`` takes the same injected ``publish(topic, payload, qos,
retain)`` callable the agents already carry, so MQTT and the in-process bus are identical
from here.
"""
from __future__ import annotations

from typing import Callable, TypeVar

from pydantic import ValidationError

from common import obs, topics
from common.messages import BusMessage

_LOG = obs.get_logger("common.bus")

M = TypeVar("M", bound=BusMessage)


def publish(publish_fn: Callable, topic: str, message: BusMessage,
            qos: int = 0, retain: bool = False) -> dict:
    """Serialise a contract model and hand it to the injected transport. Returns the payload."""
    payload = message.to_payload()
    publish_fn(topic, payload, qos=qos, retain=retain)
    return payload


def consume(payload: dict, model: type[M], logger=None, topic: str = "") -> M | None:
    """Validate an inbound payload against its contract. ``None`` ⇒ the caller must drop it.

    Two rejection reasons, both loud:
      * an unknown ``schema_version`` major (a producer we cannot safely parse);
      * a payload that doesn't satisfy the contract (a missing or wrong-typed field).
    """
    log = logger or _LOG
    if not isinstance(payload, dict):
        log.error("bus: non-dict payload on %r (%s) — dropped", topic, type(payload).__name__)
        obs.metrics.incr("bus_messages_rejected_total")
        return None
    if not topics.schema_ok(payload, log):
        log.error("bus: REJECTED %s on %r — unsupported schema_version %r (this build "
                  "speaks v%s)", model.__name__, topic, payload.get("schema_version"),
                  topics.MESSAGE_SCHEMA_VERSION)
        obs.metrics.incr("bus_messages_rejected_total")
        obs.metrics.incr("bus_schema_rejects_total")
        return None
    try:
        return model.from_payload(payload)          # type: ignore[return-value]
    except ValidationError as exc:
        log.error("bus: REJECTED %s on %r — does not match the contract: %s",
                  model.__name__, topic, exc.errors(include_url=False))
        obs.metrics.incr("bus_messages_rejected_total")
        obs.metrics.incr("bus_validation_rejects_total")
        return None

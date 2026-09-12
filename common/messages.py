"""The MQTT payload contracts, as Pydantic models (improvement spec 2026-09-11 #3).

`sim/`, `edge/`, `central/` and `twin/` used to agree on payload shapes by convention, so
renaming a field was a four-directory grep and a silent break. Every payload that crosses
the bus is now one model here, each carrying a ``schema_version``; producers build them and
``common.bus`` serialises them, consumers validate on the way in.

Conventions:
  * ``from`` is a Python keyword, so the field is ``from_`` with the alias ``from``; likewise
    telemetry's ``ground_truth`` carries the wire alias ``_ground_truth`` (the simulator's
    dashboards/eval channel, which the edge must never show a model — see spec 01).
  * ``extra="allow"`` on inbound-tolerant models: a *newer* producer within the same schema
    major may add fields, and dropping the message would be worse than ignoring them.
  * Round-tripping is by alias (``to_payload()`` / ``from_payload()``), so the wire shape is
    unchanged from the hand-rolled dicts these replaced.

The checked-in JSON schema snapshot (`tests/snapshots/message_schemas.json`) turns any
breaking change here into exactly one failing test.
"""
from __future__ import annotations

from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt

from common.topics import MESSAGE_SCHEMA_VERSION


class BusMessage(BaseModel):
    """Base for everything on the bus: an envelope version plus alias round-tripping."""

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    #: Topic suffix this model is published on, for the bus helpers' sanity checks.
    TOPIC_KIND: ClassVar[str] = ""

    schema_version: int = MESSAGE_SCHEMA_VERSION

    def to_payload(self) -> dict:
        """The wire dict — by alias, with unset optionals omitted."""
        return self.model_dump(by_alias=True, exclude_none=True)

    @classmethod
    def from_payload(cls, payload: dict) -> "BusMessage":
        return cls.model_validate(payload)


# --------------------------------------------------------------------------- telemetry
class GroundTruth(BaseModel):
    """Simulator truth: dashboards, scorecards and fine-tuning labels only (spec 01)."""

    model_config = ConfigDict(extra="allow")

    active_fault: str | None = None
    severity: float = 0.0


class Telemetry(BusMessage):
    TOPIC_KIND: ClassVar[str] = "telemetry"

    device_id: str
    machine: str
    ts: str
    sensors: dict[str, float]
    workload: float | None = None
    ground_truth: GroundTruth | None = Field(default=None, alias="_ground_truth")

    def to_payload(self) -> dict:
        payload = super().to_payload()
        if self.ground_truth is not None:
            # Keep `active_fault: null` on the wire: consumers (edge/selftest.py, the
            # fine-tune label exporter) index it directly, and "no fault" is information.
            payload["_ground_truth"] = self.ground_truth.model_dump()
        return payload


# ------------------------------------------------------------------------------ status
class EdgeStatus(BusMessage):
    """Retained per-device status: a triage verdict, a heartbeat/note, or the OFFLINE will."""

    TOPIC_KIND: ClassVar[str] = "status"

    device_id: str
    machine: str | None = None
    ts: str | None = None
    state: str
    confidence: float | None = None
    summary: str | None = None
    note: str | None = None
    active_thresholds: dict[str, float] | None = None
    load_shed: bool | None = None
    degraded: bool | None = None


# -------------------------------------------------------------------------- escalation
class Triage(BaseModel):
    """The verdict slice an escalation carries (see common/verdict.py for the full schema)."""

    model_config = ConfigDict(extra="allow")

    state: str
    confidence: float
    summary: str = ""
    suspected_cause: str | None = None


class Implicated(BaseModel):
    """The most-deviant flagged sensor, so central can tighten a concrete threshold."""

    model_config = ConfigDict(extra="allow")

    sensor: str
    value: float
    alarm: float
    direction: str


class Baseline(BaseModel):
    """A *configured* rule — central tightens relative to these, never to pushed values."""

    model_config = ConfigDict(extra="allow")

    alarm: float
    direction: str


class Escalation(BusMessage):
    TOPIC_KIND: ClassVar[str] = "escalation"

    msg_id: str
    device_id: str
    machine: str
    ts: str
    triage: Triage
    active_thresholds: dict[str, float] = Field(default_factory=dict)
    baseline_thresholds: dict[str, Baseline] = Field(default_factory=dict)
    implicated: Implicated | None = None
    telemetry_snapshot: list[dict[str, float]] = Field(default_factory=list)


# ------------------------------------------------------------------------ control push
class ControlPush(BusMessage):
    """Central → edge: threshold overrides (``None`` = explicit revert) and an instruction.

    ``ttl_s`` is mandatory in spirit (spec 16 R1: pushes must expire) but optional on the
    wire so an ack-only push stays minimal; the edge defaults it.
    """

    TOPIC_KIND: ClassVar[str] = "control"

    from_: str = Field(alias="from")
    ts: str
    ack_of: str | None = None
    # Strict on purpose (spec 16 R2): a *string* threshold must be refused at the contract,
    # not silently coerced to a number that then actuates. ``None`` = explicit revert.
    threshold_updates: dict[str, StrictFloat | StrictInt | None] | None = None
    ttl_s: float | None = None
    instruction: str | None = None


# ------------------------------------------------------------------------ peer message
class PeerMessage(BusMessage):
    """Edge ↔ edge: factory 'sensitize', smart-home 'shed load' / high-draw announcements."""

    TOPIC_KIND: ClassVar[str] = "peer"

    from_: str = Field(alias="from")
    machine: str
    ts: str
    state: str
    note: str = ""
    draw: float | None = None


# ---------------------------------------------------------------------- degraded notice
class DegradedNotice(BusMessage):
    """Edge model tier went out (or came back) — improvement spec #2."""

    TOPIC_KIND: ClassVar[str] = "degraded"

    device_id: str
    machine: str | None = None
    ts: str
    degraded: bool
    reason: str = ""
    consecutive_failures: int = 0
    tier: str = "rules"


# --------------------------------------------------------------------- sim fault control
class SimControl(BusMessage):
    """Operator → simulator: inject or clear a fault. Not part of the edge↔central protocol,
    but it rides the same bus, so it gets the same treatment."""

    TOPIC_KIND: ClassVar[str] = "sim_control"

    action: str                                   # "inject" | "clear"
    fault: str | None = None
    severity: float = 0.5
    onset: str | None = None
    duration_s: float = 120.0


# -------------------------------------------------------------------- diagnosis record
class DiagnosisRecord(BusMessage):
    """Central's retained record of the latest diagnosis, for the twin/dashboard."""

    TOPIC_KIND: ClassVar[str] = "diagnosis"

    from_: str = Field(alias="from")
    ts: str
    ack_of: str | None = None
    trigger_device: str | None = None
    diagnosis: dict[str, Any]


#: Every contract, by name — the snapshot test and the bus helpers iterate this.
REGISTRY: dict[str, type[BusMessage]] = {
    "telemetry": Telemetry,
    "status": EdgeStatus,
    "escalation": Escalation,
    "control_push": ControlPush,
    "peer": PeerMessage,
    "degraded": DegradedNotice,
    "diagnosis": DiagnosisRecord,
    "sim_control": SimControl,
}


def json_schemas() -> dict:
    """JSON schema for every contract, for the checked-in snapshot test."""
    return {name: model.model_json_schema() for name, model in sorted(REGISTRY.items())}

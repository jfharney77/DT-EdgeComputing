"""MachineSimulator — generates one machine's sensor telemetry (spec 01).

value = baseline + cyclic + workload_coupling*workload + gaussian_noise + fault_delta

The simulator is deterministic given a seed (R5) and supports runtime fault
injection (R4). It is pure stdlib (random + math) so it runs anywhere with no
third-party installs.
"""
from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Dict, Optional

from . import faults


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass
class ActiveFault:
    name: str
    target_severity: float
    onset: str           # "ramp" | "immediate"
    duration_s: float    # ramp time for "ramp"; informational for "immediate"
    started_at: float    # monotonic seconds

    def effective_severity(self, now: float) -> float:
        if self.onset == "immediate" or self.duration_s <= 0:
            return self.target_severity
        progress = min(1.0, (now - self.started_at) / self.duration_s)
        return self.target_severity * progress


@dataclass
class MachineSimulator:
    config: dict
    # Injected clock (spec 13 R2): defaults to the wall clock, but a harness can pass a
    # virtual clock so runs are fully reproducible and ramp-onset faults advance under
    # stepped virtual time (not real seconds).
    clock: Callable[[], float] = time.monotonic
    _rng: random.Random = field(init=False)
    _start: float = field(init=False)
    _fault: Optional[ActiveFault] = field(default=None, init=False)

    def __post_init__(self) -> None:
        self._rng = random.Random(self.config.get("seed"))
        self._start = self.clock()

    # --- fault control (driven by MQTT control messages or the CLI) ---------
    def inject(self, name: str, severity: float = 0.5,
               onset: Optional[str] = None, duration_s: float = 120.0) -> None:
        machine = self.config["machine"]
        if not faults.applies_to(name, machine):
            raise ValueError(f"fault '{name}' does not apply to machine '{machine}'")
        onset = onset or faults.FAULTS[name]["onset"]
        self._fault = ActiveFault(
            name=name,
            target_severity=max(0.0, min(1.0, severity)),
            onset=onset,
            duration_s=duration_s,
            started_at=self.clock(),
        )

    def clear(self) -> None:
        self._fault = None

    # --- per-tick sample generation -----------------------------------------
    def step(self) -> dict:
        now = self.clock()
        t = now - self._start
        # Shared workload signal in [0, 1] — a slow duty cycle for the line.
        workload = 0.5 + 0.5 * math.sin(2 * math.pi * t / 50.0)

        # Clean (fault-free) values first.
        values: Dict[str, float] = {}
        for name, sc in self.config["sensors"].items():
            cyclic = sc.get("cycle_amp", 0.0) * math.sin(
                2 * math.pi * t / max(1e-9, sc.get("cycle_period_s", 60.0))
            )
            noise = self._rng.gauss(0.0, sc.get("noise", 0.0))
            coupling = sc.get("workload_coupling", 0.0) * workload
            values[name] = sc["baseline"] + cyclic + coupling + noise

        # Apply fault deltas (if any).
        gt = {"active_fault": None, "severity": 0.0}
        if self._fault is not None:
            sev = self._fault.effective_severity(now)
            deltas = faults.get_effect(self._fault.name)(sev, self.config["machine"])
            for sensor, delta in deltas.items():
                if sensor in values:
                    values[sensor] += delta
            gt = {"active_fault": self._fault.name, "severity": round(sev, 3)}

        # Clamp to physically plausible bounds and round.
        for name, sc in self.config["sensors"].items():
            lo, hi = sc.get("clamp", [-1e9, 1e9])
            values[name] = round(min(hi, max(lo, values[name])), 2)

        return {
            "device_id": self.config["device_id"],
            "machine": self.config["machine"],
            "ts": _now_iso(),
            "sensors": values,
            "_ground_truth": gt,  # stripped before the SLM sees it (see spec 01)
        }

"""TwinEngine — the whole digital twin wired together in one process (spec 05).

Instantiates, for one use case, the simulators + edge agents + central node + state
mirror, all connected through an in-process bus (common/inproc_bus.py) — no broker, no
installs. A background thread steps the simulators at a fixed rate, which drives the full
chain (telemetry → edge triage → escalation/peer → central diagnosis → control push) and
feeds every message into the TwinState. Fault injection is a method call on the right
simulator, so the dashboard becomes a live experiment cockpit.

This is the offline/demo path. twin/run_twin.py is the live-MQTT state mirror for a real
broker deployment.
"""
from __future__ import annotations

import threading
import time

import yaml

from central import llm
from central.central_agent import CentralAgent
from common import config_check, scenarios, topics
from common.inproc_bus import InProcBus
from edge import slm
from edge.edge_agent import EdgeAgent
from edge.run_edge import load_config
from sim.machine_simulator import MachineSimulator
from twin.state import TwinState

def _central_for_root(root: str) -> str:
    """The central config backing a topic root — declared by the scenario (improvement #4),
    so adding a domain needs no edit here."""
    return scenarios.by_root(root)["central"]


def _load(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


class TwinEngine:
    def __init__(self, use_case: str, tick_hz: float = 2.0,
                 edge_backend: str | None = None, central_backend: str | None = None,
                 clock=None, seed: int | None = None):
        cases = scenarios.registry()   # config/scenarios/*.yaml (improvement #4)
        if use_case not in cases:
            raise ValueError(f"unknown use case '{use_case}'")
        case = cases[use_case]
        self.use_case = use_case
        self.root = case["root"]
        self.period = 1.0 / tick_hz
        # Optional injected clock: when set (e.g. by the experiment harness), it is shared
        # by the state mirror, edges, and central, so a caller can drive virtual time via
        # step_once() — fast and deterministic, no real sleeping. None ⇒ wall clock.
        self._clock = clock
        ck = {"clock": clock} if clock is not None else {}

        self.bus = InProcBus()
        self.state = TwinState(self.root, use_case, **ck)
        self.bus.subscribe(f"{self.root}/#", self.state.apply)

        # Simulators + edge agents, one per device pair.
        self.sims: dict[str, MachineSimulator] = {}   # machine -> sim
        self._sim_topics: list[tuple] = []            # (sim, publish_topic)
        self.edges: list[EdgeAgent] = []
        sim_clock = clock or time.monotonic  # sims share the (virtual or wall) clock (spec 13)
        for i, pair in enumerate(case["devices"]):
            sim_cfg = load_config(pair["sim"])
            if seed is not None:      # reproducible runs (improvement #1): one base seed
                sim_cfg["seed"] = seed + i   # derives every simulator's stream
            config_check.check_pair(load_config(pair["edge"]), sim_cfg)  # spec 16 R5
            sim = MachineSimulator(sim_cfg, clock=sim_clock)
            self.sims[sim_cfg["machine"]] = sim
            self._sim_topics.append((sim, sim_cfg["publish_topic"]))

            edge_cfg = load_config(pair["edge"])
            edge_cfg["triage_interval_s"] = edge_cfg.get("demo_triage_interval_s", 1)
            classify = slm.build_classifier(edge_cfg, backend=edge_backend,
                                            clock=sim_clock)
            agent = EdgeAgent(edge_cfg, self.bus.publish, classify=classify, **ck)
            self.edges.append(agent)
            t = agent.topics
            self.bus.subscribe(t["telemetry"], agent.on_telemetry)
            self.bus.subscribe(t["control"], agent.on_control)
            self.bus.subscribe(t["peer"], agent.on_peer)

        # Central node for this use case.
        ccfg = load_config(_central_for_root(self.root))
        diagnose = llm.make_llm_diagnoser(ccfg) if (central_backend or
                   ccfg.get("diagnosis_backend")) == "llm" else None
        self.central = CentralAgent(ccfg, self.bus.publish, diagnose=diagnose, **ck)
        self.bus.subscribe(f"{self.root}/escalation", self.central.on_escalation)
        self.bus.subscribe(topics.telemetry_wildcard(self.root), self.central.on_telemetry)

        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # ------------------------------------------------------------------- control
    def inject(self, machine: str, fault: str, severity: float = 0.7,
               onset: str = "immediate") -> None:
        self.sims[machine].inject(fault, severity=severity, onset=onset)

    def clear(self, machine: str) -> None:
        self.sims[machine].clear()

    def get_state(self) -> dict:
        return self.state.snapshot()

    # --------------------------------------------------------------------- loop
    def step_once(self) -> None:
        """Publish one sample from every simulator — driving the whole chain once. Used by
        the background loop (real time) and by harnesses that drive virtual time."""
        for sim, topic in self._sim_topics:
            self.bus.publish(topic, sim.step(), qos=0)

    def _run(self) -> None:
        while not self._stop.is_set():
            self.step_once()
            self._stop.wait(self.period)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

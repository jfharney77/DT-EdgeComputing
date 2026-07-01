"""Fault registry for the physical-process simulator (spec 01 R4; realism per spec 15).

Each fault is a function ``(severity, machine, clean_values, workload) -> {sensor: delta}``.
Effects may be **non-linear** in severity and **coupled** to the current load/values
(spec 15 R5), not just additive constants. Faults only touch sensors that exist on their
machine. ``clean_values``/``workload`` are the pre-fault readings + duty cycle this tick.
"""
from __future__ import annotations

from typing import Callable, Dict

# A fault effect: (severity, machine, clean_values, workload) -> {sensor_name: delta}
FaultEffect = Callable[[float, str, Dict[str, float], float], Dict[str, float]]


# --- Use Case 1: factory ------------------------------------------------------

def _bearing_wear(sev: float, machine: str, v: dict, workload: float) -> Dict[str, float]:
    # Mechanical degradation. Vibration grows super-linearly (defect energy, not a straight
    # line), heat rises faster under load (coupling), and the bearing-envelope health index
    # (a pre-computed spectral feature, spec 15 R1) climbs sharply.
    s = sev ** 1.5
    return {
        "vibration": s * 5.0,
        "bearing_env": sev * 4.0 + s * 2.0,
        "motor_temp": sev * 16.0 + sev * workload * 12.0,   # worse when working hard
        "acoustic": sev * 14.0,
    }


def _tool_breakage(sev: float, machine: str, v: dict, workload: float) -> Dict[str, float]:
    # Abrupt event. At 1 Hz the raw transient is lost, so it is represented as its persisted
    # on-device health indices: acoustic-emission energy + a bearing-envelope spike + load.
    return {
        "acoustic": sev * 28.0,
        "spindle_load": sev * 35.0,
        "vibration": sev * 3.5,
        "bearing_env": sev * 3.0,
    }


def _seal_leak(sev: float, machine: str, v: dict, workload: float) -> Dict[str, float]:
    # Industrial hydraulic pressures (spec 15 R2): system pressure bleeds off ~tens of bar.
    return {
        "outlet_pressure": -sev * 110.0,
        "flow_rate": -sev * 22.0,
    }


def _intake_blockage(sev: float, machine: str, v: dict, workload: float) -> Dict[str, float]:
    # Starved intake: suction pressure drops, oil heats, flow falls.
    return {
        "inlet_pressure": -sev * 1.2,
        "oil_temp": sev * 20.0,
        "flow_rate": -sev * 14.0,
    }


# --- Use Case 2: smart-home appliances ----------------------------------------

def _refrigerant_leak(sev: float, machine: str, v: dict, workload: float) -> Dict[str, float]:
    # Charge bleeds off: low-side pressure falls AND superheat rises (the signature that
    # separates a leak from an airflow/metering fault, spec 15 R3); high-side sags; the
    # compressor overheats and works harder, and the room drifts from setpoint.
    return {
        "refrigerant_pressure": -sev * 4.0,
        "superheat": sev * 14.0,
        "high_side_pressure": -sev * 6.0,
        "compressor_temp": sev * 25.0,
        "power_draw": sev * 900.0,
        "room_temp_error": sev * 4.0,
    }


def _short_cycling(sev: float, machine: str, v: dict, workload: float) -> Dict[str, float]:
    # Compressor rapidly stops/starts: elevated vibration, power and heat — but superheat is
    # roughly unchanged, so it does NOT look like a refrigerant leak (spec 15 R3).
    return {
        "vibration": sev * 1.6,
        "power_draw": sev * 1200.0,
        "compressor_temp": sev * 18.0,
        "high_side_pressure": sev * 3.0,
    }


def _fan_motor_wear(sev: float, machine: str, v: dict, workload: float) -> Dict[str, float]:
    return {
        "vibration": sev * 2.5,
        "power_draw": sev * 500.0,
    }


def _connector_overheat(sev: float, machine: str, v: dict, workload: float) -> Dict[str, float]:
    # The terminal (internal) temperature runs far hotter than the touchable surface
    # (spec 15 R4): terminal climbs past its ~50 K rise limit while the touch temp stays
    # near the IEC 50/60 °C band. The charger derates current continuously with terminal heat.
    terminal_rise = sev * 55.0
    derate = min(1.0, max(0.0, (terminal_rise - 20.0) / 40.0))   # continuous, starts ~20 K rise
    current = v.get("charge_current", 0.0)
    power = v.get("charge_power", 0.0)
    return {
        "terminal_temp": terminal_rise,
        "connector_temp": sev * 22.0,
        "charge_current": -derate * current,
        "charge_power": -derate * power,
    }


def _grid_brownout(sev: float, machine: str, v: dict, workload: float) -> Dict[str, float]:
    return {
        "grid_voltage": -sev * 32.0,
        "charge_power": -sev * 2500.0,
        "connector_temp": sev * 6.0,
        "terminal_temp": sev * 10.0,
    }


def _charge_fault(sev: float, machine: str, v: dict, workload: float) -> Dict[str, float]:
    return {
        "charge_power": -sev * 4500.0,
        "charge_current": -sev * 20.0,
    }


# name -> (effect, machine it applies to, default onset)
FAULTS: Dict[str, dict] = {
    # Use Case 1 — factory line
    "bearing_wear":   {"effect": _bearing_wear,   "machine": "cnc_mill",       "onset": "ramp"},
    "tool_breakage":  {"effect": _tool_breakage,  "machine": "cnc_mill",       "onset": "immediate"},
    "seal_leak":      {"effect": _seal_leak,      "machine": "hydraulic_pump", "onset": "ramp"},
    "intake_blockage":{"effect": _intake_blockage,"machine": "hydraulic_pump", "onset": "ramp"},
    # Use Case 2 — smart home
    "refrigerant_leak":  {"effect": _refrigerant_leak,  "machine": "hvac",       "onset": "ramp"},
    "short_cycling":     {"effect": _short_cycling,     "machine": "hvac",       "onset": "immediate"},
    "fan_motor_wear":    {"effect": _fan_motor_wear,    "machine": "hvac",       "onset": "ramp"},
    "connector_overheat":{"effect": _connector_overheat,"machine": "ev_charger", "onset": "ramp"},
    "grid_brownout":     {"effect": _grid_brownout,     "machine": "ev_charger", "onset": "immediate"},
    "charge_fault":      {"effect": _charge_fault,      "machine": "ev_charger", "onset": "immediate"},
}


def get_effect(fault_name: str) -> FaultEffect:
    if fault_name not in FAULTS:
        raise KeyError(f"unknown fault '{fault_name}'. known: {list(FAULTS)}")
    return FAULTS[fault_name]["effect"]


def applies_to(fault_name: str, machine: str) -> bool:
    return FAULTS.get(fault_name, {}).get("machine") == machine

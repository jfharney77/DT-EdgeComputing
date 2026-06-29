"""Fault registry for the physical-process simulator (spec 01, R4).

Each fault is a function that, given the *effective* severity (0..1, already
ramped) and the machine name, returns a dict of additive deltas to apply to the
clean sensor values. Faults only touch sensors that exist on their machine.
"""
from __future__ import annotations

from typing import Callable, Dict

# A fault effect: (severity: float, machine: str) -> {sensor_name: delta}
FaultEffect = Callable[[float, str], Dict[str, float]]


def _bearing_wear(sev: float, machine: str) -> Dict[str, float]:
    # Slow mechanical degradation: vibration, heat and noise all climb.
    return {
        "vibration": sev * 5.0,
        "motor_temp": sev * 22.0,
        "acoustic": sev * 16.0,
    }


def _tool_breakage(sev: float, machine: str) -> Dict[str, float]:
    # Abrupt event: sharp acoustic + load + vibration spike.
    return {
        "acoustic": sev * 28.0,
        "spindle_load": sev * 35.0,
        "vibration": sev * 3.5,
    }


def _seal_leak(sev: float, machine: str) -> Dict[str, float]:
    # Outlet pressure and flow bleed off as the seal fails.
    return {
        "outlet_pressure": -sev * 5.0,
        "flow_rate": -sev * 22.0,
    }


def _intake_blockage(sev: float, machine: str) -> Dict[str, float]:
    # Starved intake: inlet pressure drops, oil heats, flow falls.
    return {
        "inlet_pressure": -sev * 1.2,
        "oil_temp": sev * 20.0,
        "flow_rate": -sev * 12.0,
    }


# --- Use Case 2: smart-home appliances (see USE_CASE_2.md) -------------------

def _refrigerant_leak(sev: float, machine: str) -> Dict[str, float]:
    # Charge bleeds off: pressure falls, compressor overheats, it works harder,
    # and the room drifts from setpoint.
    return {
        "refrigerant_pressure": -sev * 6.0,
        "compressor_temp": sev * 25.0,
        "power_draw": sev * 900.0,
        "room_temp_error": sev * 4.0,
    }


def _short_cycling(sev: float, machine: str) -> Dict[str, float]:
    # Compressor rapidly stops/starts: elevated vibration, power and heat.
    return {
        "vibration": sev * 1.6,
        "power_draw": sev * 1200.0,
        "compressor_temp": sev * 18.0,
    }


def _fan_motor_wear(sev: float, machine: str) -> Dict[str, float]:
    return {
        "vibration": sev * 2.5,
        "power_draw": sev * 500.0,
    }


def _connector_overheat(sev: float, machine: str) -> Dict[str, float]:
    # Connector heats up; the charger derates current to protect itself.
    return {
        "connector_temp": sev * 45.0,
        "charge_current": -sev * 12.0,
        "charge_power": -sev * 2000.0,
    }


def _grid_brownout(sev: float, machine: str) -> Dict[str, float]:
    # Supply voltage sags; delivered power drops and the connector warms.
    return {
        "grid_voltage": -sev * 32.0,
        "charge_power": -sev * 2500.0,
        "connector_temp": sev * 8.0,
    }


def _charge_fault(sev: float, machine: str) -> Dict[str, float]:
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

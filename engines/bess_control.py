"""Deterministic BESS control planning calculations.

These are first-pass budgets, not vendor timing guarantees or a dynamic plant
model. Inputs are measured or specified by the caller. The defaults and worked
examples are deliberately kept in the private learning material, not here.
"""

from __future__ import annotations

import math


def _nonnegative(name: str, value: float) -> None:
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be finite and nonnegative")


def _positive_int(name: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")


def poll_budget(
    *, devices: int, registers_per_device: int, response_ms: float,
    parallel_sessions: int, registers_per_read: int = 125,
    frame_bytes: int = 260,
) -> dict[str, float | int]:
    """Bound a full polling sweep for equal devices with independent sessions.

    Each device receives ``ceil(registers / registers_per_read)`` sequential
    reads. Sessions run in parallel, each serving ``ceil(devices / sessions)``
    devices. Bandwidth uses the resulting sweep time and an assumed total
    request-plus-response byte count per read; no retries or protocol jitter.
    """
    for name, value in (("devices", devices), ("registers_per_device", registers_per_device),
                        ("parallel_sessions", parallel_sessions),
                        ("registers_per_read", registers_per_read), ("frame_bytes", frame_bytes)):
        _positive_int(name, value)
    _nonnegative("response_ms", response_ms)
    if response_ms == 0:
        raise ValueError("response_ms must be greater than zero")
    reads = math.ceil(registers_per_device / registers_per_read)
    batches = math.ceil(devices / parallel_sessions)
    refresh_ms = batches * reads * response_ms
    return {
        "reads_per_device": reads,
        "batches": batches,
        "refresh_ms": refresh_ms,
        "estimated_mbit_s": devices * reads * frame_bytes * 8 / refresh_ms / 1000,
    }


def command_budget(
    *, meter_update_ms: float, controller_cycle_ms: float,
    units: int, write_ms: float, processing_ms: float, response_ms: float,
    method: str = "parallel", parallel_sessions: int = 1,
    multicast_ms: float | None = None,
) -> dict[str, float | bool]:
    """Open-loop time from a POC change until the last PCS reaches its target.

    ``response_ms`` is the PCS's specified response time, not its time
    constant. Closed-loop PPC settling must be assessed separately. Parallel
    sessions are assumed independent; multicast uses a caller-supplied measured
    dissemination time.
    """
    _positive_int("units", units)
    _positive_int("parallel_sessions", parallel_sessions)
    for name, value in (("meter_update_ms", meter_update_ms),
                        ("controller_cycle_ms", controller_cycle_ms),
                        ("write_ms", write_ms), ("processing_ms", processing_ms),
                        ("response_ms", response_ms)):
        _nonnegative(name, value)
    if method == "sequential":
        send_ms = units * write_ms
    elif method == "parallel":
        send_ms = math.ceil(units / parallel_sessions) * write_ms
    elif method == "multicast":
        if multicast_ms is None:
            raise ValueError("multicast_ms is required for multicast")
        _nonnegative("multicast_ms", multicast_ms)
        send_ms = multicast_ms
    else:
        raise ValueError("method must be sequential, parallel, or multicast")
    return {
        "send_ms": send_ms,
        "total_ms": meter_update_ms + controller_cycle_ms + send_ms + processing_ms + response_ms,
    }


def soc_window(
    *, energy_mwh: float, min_soc_pct: float, max_soc_pct: float,
    soc_error_pct: float, one_way_efficiency: float,
    raise_mw: float, raise_minutes: float,
    lower_mw: float, lower_minutes: float,
    now_soc_pct: float | None = None,
) -> dict[str, float | bool | None]:
    """Conservative EMS trading band after simultaneous raise/lower reserves.

    SoC is a BMS reading. Error expands both hard bounds; raise uses energy
    withdrawn from cells (P·t/η), and lower uses energy stored (P·t·η).
    This is an energy check only: PCS power headroom and temperature limits
    require separate checks.
    """
    for name, value in (("energy_mwh", energy_mwh), ("min_soc_pct", min_soc_pct),
                        ("max_soc_pct", max_soc_pct), ("soc_error_pct", soc_error_pct),
                        ("raise_mw", raise_mw), ("raise_minutes", raise_minutes),
                        ("lower_mw", lower_mw), ("lower_minutes", lower_minutes)):
        _nonnegative(name, value)
    if energy_mwh == 0:
        raise ValueError("energy_mwh must be greater than zero")
    if not 0 < one_way_efficiency <= 1 or not math.isfinite(one_way_efficiency):
        raise ValueError("one_way_efficiency must be in (0, 1]")
    if not 0 <= min_soc_pct < max_soc_pct <= 100:
        raise ValueError("SoC limits must satisfy 0 <= min < max <= 100")
    if now_soc_pct is not None:
        _nonnegative("now_soc_pct", now_soc_pct)
        if now_soc_pct > 100:
            raise ValueError("now_soc_pct must be <= 100")

    raise_mwh = raise_mw * raise_minutes / 60 / one_way_efficiency
    lower_mwh = lower_mw * lower_minutes / 60 * one_way_efficiency
    floor = min_soc_pct + soc_error_pct + 100 * raise_mwh / energy_mwh
    ceiling = max_soc_pct - soc_error_pct - 100 * lower_mwh / energy_mwh
    feasible = floor <= ceiling
    raise_available_min = lower_available_min = None
    if now_soc_pct is not None:
        if raise_mw:
            headroom = max(0.0, now_soc_pct - min_soc_pct - soc_error_pct)
            raise_available_min = headroom / 100 * energy_mwh * one_way_efficiency / raise_mw * 60
        if lower_mw:
            headroom = max(0.0, max_soc_pct - soc_error_pct - now_soc_pct)
            lower_available_min = headroom / 100 * energy_mwh / (lower_mw * one_way_efficiency) * 60
    return {
        "raise_reserve_mwh": raise_mwh,
        "lower_reserve_mwh": lower_mwh,
        "trading_min_soc_pct": floor,
        "trading_max_soc_pct": ceiling,
        "trading_energy_mwh": max(0.0, ceiling - floor) / 100 * energy_mwh,
        "feasible": feasible,
        "now_inside_band": None if now_soc_pct is None else feasible and floor <= now_soc_pct <= ceiling,
        "raise_available_minutes_now": raise_available_min,
        "lower_available_minutes_now": lower_available_min,
    }

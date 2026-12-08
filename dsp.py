"""
Real-time DSP pipeline for gamepad sticks, triggers, buttons, turbo, toggle, and response curves.
"""

from __future__ import annotations

import copy
import math
import time
from typing import Any

from vigem import XUSB_BUTTON_MAP

ALL_BUTTONS = list(XUSB_BUTTON_MAP.keys())

# Mirrors dinput.DEFAULT_DINPUT_BTN_MAP without circular import issues
FALLBACK_DINPUT_BTN_MAP = [
    "A",      # 0
    "B",      # 1
    "X",      # 2
    "Y",      # 3
    "LB",     # 4
    "RB",     # 5
    "BACK",   # 6
    "START",  # 7
    "LS",     # 8
    "RS",     # 9
    "GUIDE",  # 10
]


def default_stick_config() -> dict[str, Any]:
    return {
        "deadzone_inner": 0.08,
        "deadzone_outer": 1.00,
        "anti_deadzone": 0.00,
        "deadzone_shape": "radial",  # "radial" | "axial"
        "curve_type": "linear",      # "linear" | "power" | "s_curve" | "instant" | "precision" | "custom"
        "curve_exponent": 1.0,
        "custom_points": [[0.0, 0.0], [0.25, 0.25], [0.5, 0.5], [0.75, 0.75], [1.0, 1.0]],
        "sensitivity_x": 1.0,
        "sensitivity_y": 1.0,
        "smoothing": 0.0,
        "invert_x": False,
        "invert_y": False,
    }


def default_trigger_config() -> dict[str, Any]:
    return {
        "deadzone_inner": 0.04,
        "deadzone_outer": 1.00,  # Lowering this (e.g. 0.15) creates a Hair Trigger!
        "curve_exponent": 1.0,
        "digital_mode": False,
        "digital_threshold": 0.15,
    }


def default_profile(name: str = "Default") -> dict[str, Any]:
    return {
        "name": name,
        "description": "Standard balanced configuration",
        "polling_rate_hz": 250,
        "left_stick": default_stick_config(),
        "right_stick": default_stick_config(),
        "left_trigger": default_trigger_config(),
        "right_trigger": default_trigger_config(),
        "swap_sticks": False,
        "swap_triggers": False,
        "swap_bumpers": False,
        "button_remap": {b: b for b in ALL_BUTTONS},
        "dinput_remap": {},      # e.g. {"0": "A", "1": "B"} for DirectInput/no-name controllers
        "turbo_buttons": {},     # e.g. {"A": 15} (Hz)
        "toggle_buttons": [],    # e.g. ["LS"]
        "rumble_passthrough": True,
        "rumble_gain": 1.0,
    }


def deep_merge_profile(data: dict[str, Any] | None, fallback_name: str = "Default") -> dict[str, Any]:
    """Deep-merge partial or legacy profile dicts onto a complete default_profile schema."""
    name = (data or {}).get("name") or fallback_name
    base = default_profile(str(name))
    if not isinstance(data, dict):
        return base

    nested_dicts = ("left_stick", "right_stick", "left_trigger", "right_trigger", "button_remap")
    for k, v in data.items():
        if k in nested_dicts and isinstance(v, dict):
            base[k].update(v)
        elif k in ("dinput_remap", "turbo_buttons") and isinstance(v, dict):
            base[k] = copy.deepcopy(v)
        elif k == "toggle_buttons" and isinstance(v, list):
            base[k] = list(v)
        elif v is not None:
            base[k] = copy.deepcopy(v)
    return base


def _apply_curve_scalar(t: float, cfg: dict[str, Any]) -> float:
    """Map normalized t in [0, 1] through selected response curve."""
    t = max(0.0, min(1.0, t))
    ctype = cfg.get("curve_type", "linear")

    if ctype == "linear":
        return t
    if ctype == "power":
        exp = max(0.2, min(4.0, float(cfg.get("curve_exponent", 1.0))))
        return math.pow(t, exp)
    if ctype == "instant":
        # Aggressive early ramp (great for quick flicks)
        return math.pow(t, 0.55)
    if ctype == "precision":
        # Smooth fine-aim near center
        return math.pow(t, 1.85)
    if ctype == "s_curve":
        # Smoothstep S-curve blended with exponent
        s = t * t * (3.0 - 2.0 * t)
        exp = max(0.2, min(4.0, float(cfg.get("curve_exponent", 1.0))))
        return math.pow(s, exp)
    if ctype == "custom":
        pts = cfg.get("custom_points") or [[0.0, 0.0], [1.0, 1.0]]
        pts = sorted(pts, key=lambda p: p[0])
        if t <= pts[0][0]:
            return max(0.0, min(1.0, float(pts[0][1])))
        for i in range(len(pts) - 1):
            x0, y0 = float(pts[i][0]), float(pts[i][1])
            x1, y1 = float(pts[i + 1][0]), float(pts[i + 1][1])
            if t <= x1:
                span = max(1e-6, x1 - x0)
                alpha = (t - x0) / span
                return max(0.0, min(1.0, y0 + alpha * (y1 - y0)))
        return max(0.0, min(1.0, float(pts[-1][1])))
    return t


def process_stick(
    raw_x: float,
    raw_y: float,
    cfg: dict[str, Any],
    prev_xy: tuple[float, float] | None = None,
) -> tuple[float, float]:
    """Process normalized stick (-1.0 .. 1.0) with deadzone, anti-deadzone, curve, sensitivity, and smoothing."""
    x = -raw_x if cfg.get("invert_x") else raw_x
    y = -raw_y if cfg.get("invert_y") else raw_y

    dz_in = max(0.0, min(0.6, float(cfg.get("deadzone_inner", 0.08))))
    dz_out = max(dz_in + 0.05, min(1.0, float(cfg.get("deadzone_outer", 1.0))))
    anti_dz = max(0.0, min(0.4, float(cfg.get("anti_deadzone", 0.0))))
    shape = cfg.get("deadzone_shape", "radial")

    if shape == "axial":
        def _axis(v: float) -> float:
            av = abs(v)
            if av <= dz_in:
                return 0.0
            norm = min(1.0, (av - dz_in) / max(1e-6, dz_out - dz_in))
            curved = _apply_curve_scalar(norm, cfg)
            out = anti_dz + curved * (1.0 - anti_dz) if curved > 0.0 else 0.0
            return math.copysign(min(1.0, out), v)

        ox, oy = _axis(x), _axis(y)
    else:
        mag = math.hypot(x, y)
        if mag <= dz_in or mag < 1e-6:
            ox, oy = 0.0, 0.0
        else:
            norm = min(1.0, (mag - dz_in) / max(1e-6, dz_out - dz_in))
            curved = _apply_curve_scalar(norm, cfg)
            out_mag = anti_dz + curved * (1.0 - anti_dz) if curved > 0.0 else 0.0
            scale = min(1.0, out_mag) / mag
            ox, oy = x * scale, y * scale

    sens_x = max(0.1, min(3.0, float(cfg.get("sensitivity_x", 1.0))))
    sens_y = max(0.1, min(3.0, float(cfg.get("sensitivity_y", 1.0))))
    ox = max(-1.0, min(1.0, ox * sens_x))
    oy = max(-1.0, min(1.0, oy * sens_y))

    smooth = max(0.0, min(0.92, float(cfg.get("smoothing", 0.0))))
    if prev_xy is not None and smooth > 0.0:
        ox = prev_xy[0] * smooth + ox * (1.0 - smooth)
        oy = prev_xy[1] * smooth + oy * (1.0 - smooth)

    return ox, oy


def process_trigger(raw_val: float, cfg: dict[str, Any]) -> float:
    """Process normalized trigger (0.0 .. 1.0)."""
    v = max(0.0, min(1.0, raw_val))
    dz_in = max(0.0, min(0.6, float(cfg.get("deadzone_inner", 0.04))))
    dz_out = max(dz_in + 0.02, min(1.0, float(cfg.get("deadzone_outer", 1.0))))

    if cfg.get("digital_mode"):
        thresh = max(0.02, min(0.98, float(cfg.get("digital_threshold", 0.15))))
        return 1.0 if v >= thresh else 0.0

    if v <= dz_in:
        return 0.0
    norm = min(1.0, (v - dz_in) / max(1e-6, dz_out - dz_in))
    exp = max(0.2, min(4.0, float(cfg.get("curve_exponent", 1.0))))
    return max(0.0, min(1.0, math.pow(norm, exp)))


class GamepadProcessor:
    """Stateful DSP processor handling smoothing, turbo, and toggle buttons."""

    def __init__(self, profile: dict[str, Any] | None = None):
        self.profile = deep_merge_profile(profile) if profile else default_profile()
        self._prev_l: tuple[float, float] | None = None
        self._prev_r: tuple[float, float] | None = None
        self._toggle_state: dict[str, bool] = {}
        self._prev_buttons: int = 0
        self._prev_target_pressed: set[str] = set()

    def set_profile(self, profile: dict[str, Any]):
        self.profile = deep_merge_profile(profile)
        self._toggle_state.clear()
        self._prev_target_pressed.clear()

    def process(self, raw_state: dict[str, Any], now: float | None = None) -> dict[str, Any]:
        if now is None:
            now = time.perf_counter()

        p = self.profile

        # Normalize raw sticks (-1..1) and triggers (0..1)
        lx_raw = max(-1.0, min(1.0, raw_state["lx"] / 32767.0))
        ly_raw = max(-1.0, min(1.0, raw_state["ly"] / 32767.0))
        rx_raw = max(-1.0, min(1.0, raw_state["rx"] / 32767.0))
        ry_raw = max(-1.0, min(1.0, raw_state["ry"] / 32767.0))
        lt_raw = max(0.0, min(1.0, raw_state["lt"] / 255.0))
        rt_raw = max(0.0, min(1.0, raw_state["rt"] / 255.0))

        if p.get("swap_sticks"):
            lx_raw, ly_raw, rx_raw, ry_raw = rx_raw, ry_raw, lx_raw, ly_raw

        lx_out, ly_out = process_stick(lx_raw, ly_raw, p["left_stick"], self._prev_l)
        rx_out, ry_out = process_stick(rx_raw, ry_raw, p["right_stick"], self._prev_r)
        self._prev_l = (lx_out, ly_out)
        self._prev_r = (rx_out, ry_out)

        # Resolve physical buttons (XInput or DirectInput) -> virtual target actions
        raw_btns = raw_state["buttons"]
        raw_di = raw_state.get("raw_dinput_buttons")
        di_remap = p.get("dinput_remap", {})
        remap = p.get("button_remap", {})
        turbo = p.get("turbo_buttons", {})
        toggles = set(p.get("toggle_buttons", []))

        active_targets: set[str] = set()
        target_sources: dict[str, set[str]] = {}

        def _record_target(t_name: str | None, src_label: str | None = None):
            if not t_name or t_name == "NONE":
                return
            if t_name == "LT":
                nonlocal lt_raw
                lt_raw = 1.0
                return
            if t_name == "RT":
                nonlocal rt_raw
                rt_raw = 1.0
                return
            if t_name in XUSB_BUTTON_MAP:
                active_targets.add(t_name)
                if src_label:
                    target_sources.setdefault(t_name, set()).add(src_label)

        if raw_di is not None:
            for b_idx in raw_di:
                b_str = str(b_idx)
                if b_str in di_remap:
                    _record_target(di_remap[b_str], f"DI:{b_str}")
                elif 0 <= b_idx < len(FALLBACK_DINPUT_BTN_MAP):
                    def_btn = FALLBACK_DINPUT_BTN_MAP[b_idx]
                    _record_target(remap.get(def_btn, def_btn), def_btn)
            # Include D-Pad hat directions from raw_btns
            for dpad in ("UP", "DOWN", "LEFT", "RIGHT"):
                if raw_btns & XUSB_BUTTON_MAP[dpad]:
                    _record_target(remap.get(dpad, dpad), dpad)
        else:
            for src_name, src_mask in XUSB_BUTTON_MAP.items():
                if raw_btns & src_mask:
                    _record_target(remap.get(src_name, src_name), src_name)

        # Also index configured remap sources for toggle buttons even when currently released
        configured_sources: dict[str, set[str]] = {}
        for src_k, tgt_v in remap.items():
            if tgt_v and tgt_v != "NONE":
                configured_sources.setdefault(tgt_v, set()).add(src_k)

        if p.get("swap_triggers"):
            lt_raw, rt_raw = rt_raw, lt_raw

        lt_out = process_trigger(lt_raw, p["left_trigger"])
        rt_out = process_trigger(rt_raw, p["right_trigger"])

        out_btns = 0
        for btn_name in ALL_BUTTONS:
            pressed = btn_name in active_targets
            was_pressed = btn_name in self._prev_target_pressed
            srcs = target_sources.get(btn_name, set()) | configured_sources.get(btn_name, set())

            is_toggle = (btn_name in toggles) or any(s in toggles for s in srcs)
            if is_toggle:
                if pressed and not was_pressed:
                    self._toggle_state[btn_name] = not self._toggle_state.get(btn_name, False)
                effective_pressed = self._toggle_state.get(btn_name, False)
            else:
                effective_pressed = pressed

            if effective_pressed:
                hz_cfg = turbo.get(btn_name)
                if hz_cfg is None:
                    for s in target_sources.get(btn_name, ()):
                        if s in turbo:
                            hz_cfg = turbo[s]
                            break
                if hz_cfg is not None:
                    hz = max(1.0, min(50.0, float(hz_cfg)))
                    effective_pressed = ((now * hz) % 1.0) < 0.5

            if effective_pressed:
                final_name = btn_name
                if p.get("swap_bumpers"):
                    if final_name == "LB":
                        final_name = "RB"
                    elif final_name == "RB":
                        final_name = "LB"
                out_btns |= XUSB_BUTTON_MAP.get(final_name, 0)

        self._prev_buttons = raw_btns
        self._prev_target_pressed = active_targets

        return {
            "buttons": out_btns,
            "lt": int(round(lt_out * 255)),
            "rt": int(round(rt_out * 255)),
            "lx": int(round(lx_out * 32767)),
            "ly": int(round(ly_out * 32767)),
            "rx": int(round(rx_out * 32767)),
            "ry": int(round(ry_out * 32767)),
            "norm": {
                "raw": {
                    "lx": round(lx_raw, 4),
                    "ly": round(ly_raw, 4),
                    "rx": round(rx_raw, 4),
                    "ry": round(ry_raw, 4),
                    "lt": round(lt_raw, 4),
                    "rt": round(rt_raw, 4),
                    "buttons": raw_btns,
                    "dinput_buttons": raw_di if raw_di is not None else [],
                },
                "out": {
                    "lx": round(lx_out, 4),
                    "ly": round(ly_out, 4),
                    "rx": round(rx_out, 4),
                    "ry": round(ry_out, 4),
                    "lt": round(lt_out, 4),
                    "rt": round(rt_out, 4),
                    "buttons": out_btns,
                },
            },
        }

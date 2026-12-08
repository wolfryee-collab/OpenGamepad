"""
OpenGamepad Engine: high-frequency polling loop, device discovery, profile management,
and ViGEmBus virtual Xbox 360 controller driver replacement.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import threading
import time
from typing import Any

import xinput
import hid_devices
import hidhide
from dinput import DirectInputManager
from dsp import GamepadProcessor, deep_merge_profile, default_profile
from vigem import VirtualX360Gamepad

if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROFILES_DIR = os.path.join(BASE_DIR, "profiles")


def ensure_builtin_profiles():
    os.makedirs(PROFILES_DIR, exist_ok=True)
    presets = {}

    p_def = default_profile("Default")
    p_def["description"] = "Balanced standard configuration"
    presets["Default"] = p_def

    p_fps = default_profile("FPS Precision")
    p_fps["description"] = "Precision aim (R-stick precision curve, 18% Hair-Trigger)"
    p_fps["left_stick"]["deadzone_inner"] = 0.06
    p_fps["left_stick"]["curve_type"] = "instant"
    p_fps["right_stick"]["deadzone_inner"] = 0.04
    p_fps["right_stick"]["curve_type"] = "precision"
    p_fps["right_stick"]["sensitivity_x"] = 1.15
    p_fps["right_stick"]["sensitivity_y"] = 1.05
    p_fps["left_trigger"]["deadzone_outer"] = 0.18
    p_fps["right_trigger"]["deadzone_outer"] = 0.18
    presets["FPS Precision"] = p_fps

    p_race = default_profile("Racing Sim")
    p_race["description"] = "Linear steering with low deadzone and smooth pedals"
    p_race["left_stick"]["deadzone_inner"] = 0.02
    p_race["left_stick"]["curve_type"] = "linear"
    p_race["right_trigger"]["curve_exponent"] = 1.35
    p_race["left_trigger"]["curve_exponent"] = 1.25
    presets["Racing Sim"] = p_race

    p_fight = default_profile("Fighting Arcade")
    p_fight["description"] = "Axial deadzone and instant digital triggers"
    p_fight["left_stick"]["deadzone_shape"] = "axial"
    p_fight["left_stick"]["deadzone_inner"] = 0.12
    p_fight["left_trigger"]["digital_mode"] = True
    p_fight["right_trigger"]["digital_mode"] = True
    presets["Fighting Arcade"] = p_fight

    for name, data in presets.items():
        path = os.path.join(PROFILES_DIR, f"{name}.json")
        if not os.path.exists(path):
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)


class OpenGamepadEngine:
    def __init__(self):
        ensure_builtin_profiles()
        self.processor = GamepadProcessor(self.load_profile("Default"))
        self.active_profile_name = "Default"

        self.source_mode = "auto"  # "auto" | "xinput:0..3"
        self.active_slot: int | None = None
        self.virtual_slot: int | None = None
        self.virtual_enabled: bool = False
        self.virtual_error: str | None = None
        self._vpad: VirtualX360Gamepad | None = None

        self._settings_path = os.path.join(BASE_DIR, "settings.json")
        self.settings = self._load_settings()

        self._lock = threading.RLock()
        self._running = False
        self._thread: threading.Thread | None = None

        # Telemetry snapshot
        self.latest_telemetry: dict[str, Any] = self._empty_telemetry()
        self._actual_hz: float = 0.0
        self._jitter_ms: float = 0.0
        self._battery_cache: dict[int, dict] = {}
        self._last_battery_check: float = 0.0
        self._hid_cache: list[dict] = []
        self._last_hid_check: float = 0.0
        self._last_device_key: str | None = None
        self.dinput = DirectInputManager()
        self._was_connected: bool = False
        self._last_dinput_refresh: float = 0.0
        self._active_input_type: str = "xinput"
        self._active_di_index: int | None = None

    def _load_settings(self) -> dict[str, Any]:
        default_cfg = {
            "auto_virtual": True,
            "last_profile": "Default",
            "language": "en",
            "device_profiles": {},  # e.g. {"0x045E:0x0B12:serial": "FPS Precision"}
        }
        if os.path.exists(self._settings_path):
            try:
                with open(self._settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                default_cfg.update(data)
            except Exception:
                pass
        # Purge any accidental virtual ViGEmBus keys from older versions (0x045E:0x028E:01..04)
        dp = default_cfg.get("device_profiles")
        if isinstance(dp, dict):
            stale = [
                k for k in dp
                if k.upper().startswith("0X045E:0X028E:")
                and k.split(":")[-1].isdigit()
                and len(k.split(":")[-1]) <= 2
            ]
            for k in stale:
                dp.pop(k, None)
        return default_cfg

    def save_settings(self):
        try:
            with open(self._settings_path, "w", encoding="utf-8") as f:
                json.dump(self.settings, f, indent=2, ensure_ascii=False)
        except Exception:
            pass

    def bind_profile_to_current_device(self, profile_name: str):
        key = self._current_device_key()
        if key:
            self.settings.setdefault("device_profiles", {})[key] = profile_name
        self.settings["last_profile"] = profile_name
        self.save_settings()

    def _current_device_key(self) -> str | None:
        for d in self._hid_cache:
            vid_s = str(d.get("vid", ""))
            pid_s = str(d.get("pid", ""))
            ser_s = str(d.get("serial", ""))
            if vid_s.upper() == "0X045E" and pid_s.upper() == "0X028E" and ser_s.isdigit() and len(ser_s) <= 2:
                continue
            return f"{vid_s}:{pid_s}:{ser_s}"
        if self._active_input_type == "dinput" and self._active_di_index is not None:
            for dev in self.dinput.list_devices():
                if dev.get("index") == self._active_di_index and not dev.get("is_virtual_vigem"):
                    ident = dev.get("guid") or dev.get("name") or str(self._active_di_index)
                    return f"dinput:{ident}"
        if self.active_slot is not None and self.active_slot != self.virtual_slot:
            return f"xinput:{self.active_slot}"
        return None

    def _empty_telemetry(self) -> dict[str, Any]:
        return {
            "connected": False,
            "slot": None,
            "virtual_enabled": self.virtual_enabled,
            "virtual_slot": self.virtual_slot,
            "virtual_error": self.virtual_error,
            "polling_hz": 0.0,
            "target_hz": self.processor.profile.get("polling_rate_hz", 250),
            "jitter_ms": 0.0,
            "battery": {"type": "DISCONNECTED", "level": "UNKNOWN", "percent": None},
            "capabilities": None,
            "hid_devices": [],
            "raw": {"lx": 0.0, "ly": 0.0, "rx": 0.0, "ry": 0.0, "lt": 0.0, "rt": 0.0, "buttons": 0},
            "out": {"lx": 0.0, "ly": 0.0, "rx": 0.0, "ry": 0.0, "lt": 0.0, "rt": 0.0, "buttons": 0},
        }

    # --- Profile management ---
    def list_profiles(self) -> list[dict[str, str]]:
        ensure_builtin_profiles()
        items = []
        for fn in sorted(os.listdir(PROFILES_DIR)):
            if fn.endswith(".json"):
                name = fn[:-5]
                desc = ""
                try:
                    with open(os.path.join(PROFILES_DIR, fn), "r", encoding="utf-8") as f:
                        desc = json.load(f).get("description", "")
                except Exception:
                    pass
                items.append({"name": name, "description": desc})
        return items

    def load_profile(self, name: str) -> dict[str, Any]:
        safe = "".join(c for c in name if c.isalnum() or c in (" ", "_", "-")).strip() or "Default"
        path = os.path.join(PROFILES_DIR, f"{safe}.json")
        if not os.path.exists(path):
            return default_profile(safe)
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return default_profile(safe)
        return deep_merge_profile(data, safe)

    def apply_profile(self, profile_data: dict[str, Any], save: bool = True) -> dict[str, Any]:
        with self._lock:
            name = profile_data.get("name") or self.active_profile_name or "Default"
            safe = "".join(c for c in name if c.isalnum() or c in (" ", "_", "-")).strip() or "Default"
            merged = deep_merge_profile(profile_data, safe)
            merged["name"] = safe
            self.active_profile_name = safe
            self.processor.set_profile(merged)
            if save:
                os.makedirs(PROFILES_DIR, exist_ok=True)
                with open(os.path.join(PROFILES_DIR, f"{safe}.json"), "w", encoding="utf-8") as f:
                    json.dump(self.processor.profile, f, indent=2, ensure_ascii=False)
                self.bind_profile_to_current_device(safe)
            return copy.deepcopy(self.processor.profile)

    def select_profile(self, name: str) -> dict[str, Any]:
        data = self.load_profile(name)
        res = self.apply_profile(data, save=False)
        self.bind_profile_to_current_device(self.active_profile_name)
        return res

    def delete_profile(self, name: str) -> bool:
        if name == "Default":
            return False
        safe = "".join(c for c in name if c.isalnum() or c in (" ", "_", "-")).strip()
        path = os.path.join(PROFILES_DIR, f"{safe}.json")
        if os.path.exists(path):
            os.remove(path)
            if self.active_profile_name == safe:
                self.select_profile("Default")
            return True
        return False

    # --- Virtual Controller (ViGEmBus) ---
    def set_virtual_enabled(self, enabled: bool) -> dict[str, Any]:
        with self._lock:
            if enabled == self.virtual_enabled:
                return {"enabled": self.virtual_enabled, "virtual_slot": self.virtual_slot, "error": self.virtual_error}

            if enabled:
                try:
                    occupied_before = {i for i in range(4) if xinput.get_state(i) is not None}
                    vpad = VirtualX360Gamepad()
                    vpad.register_rumble_callback(self._on_virtual_rumble)
                    # Wait up to 1.5s for Windows to enumerate the virtual XInput slot
                    new_slots = set()
                    for _ in range(15):
                        time.sleep(0.1)
                        occupied_after = {i for i in range(4) if xinput.get_state(i) is not None}
                        new_slots = occupied_after - occupied_before
                        if new_slots:
                            break
                    self.virtual_slot = next(iter(new_slots), None)
                    self._vpad = vpad
                    self.virtual_enabled = True
                    self.virtual_error = None
                except Exception as exc:
                    self.virtual_enabled = False
                    self.virtual_slot = None
                    self.virtual_error = str(exc)
                    self._vpad = None
            else:
                if self._vpad is not None:
                    try:
                        self._vpad.reset()
                        self._vpad.close()
                    except Exception:
                        pass
                    self._vpad = None
                self.virtual_enabled = False
                self.virtual_slot = None
                self.virtual_error = None

            return {
                "enabled": self.virtual_enabled,
                "virtual_slot": self.virtual_slot,
                "error": self.virtual_error,
            }

    def _on_virtual_rumble(self, large_motor: int, small_motor: int, _led: int):
        p = self.processor.profile
        if not p.get("rumble_passthrough", True):
            return
        slot = self.active_slot
        if slot is None:
            return
        gain = max(0.0, min(1.0, float(p.get("rumble_gain", 1.0))))
        xinput.set_state(slot, (large_motor / 255.0) * gain, (small_motor / 255.0) * gain)

    def test_rumble(self, left: float, right: float, duration_ms: int = 400):
        slot = self.active_slot
        if slot is None:
            return False
        xinput.set_state(slot, left, right)
        if duration_ms > 0:
            def _stop():
                time.sleep(duration_ms / 1000.0)
                if self.active_slot == slot:
                    xinput.set_state(slot, 0.0, 0.0)
            threading.Thread(target=_stop, daemon=True).start()
        return True

    def scan_devices(self) -> dict[str, Any]:
        xinput_slots = []
        for i in range(4):
            if i == self.virtual_slot:
                continue
            st = xinput.get_state(i)
            if st is not None:
                xinput_slots.append({
                    "slot": i,
                    "battery": xinput.get_battery(i),
                    "capabilities": xinput.get_capabilities(i),
                })
        hid_list = hid_devices.scan_hid_gamepads()
        self._hid_cache = hid_list
        self.dinput.refresh()
        di_list = self.dinput.list_devices()
        return {
            "xinput": xinput_slots,
            "hid": hid_list,
            "dinput": di_list,
            "virtual_slot": self.virtual_slot,
            "virtual_enabled": self.virtual_enabled,
            "source_mode": self.source_mode,
        }

    # --- Polling Loop ---
    def start(self):
        if self._running:
            return
        last_prof = self.settings.get("last_profile", "Default")
        if last_prof:
            self.processor.set_profile(self.load_profile(last_prof))
            self.active_profile_name = last_prof
        if self.settings.get("auto_virtual", True):
            self.set_virtual_enabled(True)
            # If HidHide cloaking is already ON and virtual controller didn't get Slot 0,
            # automatically re-claim Slot 0 so games like GTA IV always see it!
            if self.virtual_enabled and self.virtual_slot not in (0, None):
                try:
                    if hidhide.get_status().get("cloaking"):
                        hidhide.enable_cloaking(self)
                except Exception:
                    pass
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="OpenGamepadLoop", daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=1.0)
        self.set_virtual_enabled(False)

    def _pick_slot(self) -> int | None:
        if self.source_mode.startswith("xinput:"):
            idx = int(self.source_mode.split(":")[1])
            if idx != self.virtual_slot and xinput.get_state(idx) is not None:
                return idx
        for i in range(4):
            if i == self.virtual_slot:
                continue
            if xinput.get_state(i) is not None:
                return i
        return None

    def _pick_dinput_index(self) -> int | None:
        devs = self.dinput.list_devices()
        if self.source_mode.startswith("dinput:"):
            try:
                idx = int(self.source_mode.split(":")[1])
            except ValueError:
                return None
            for d in devs:
                if d["index"] == idx and not d.get("is_virtual_vigem"):
                    return idx
            return None
        for d in devs:
            if not d.get("is_xinput_like") and not d.get("is_virtual_vigem"):
                return d["index"]
        # Fallback: when no physical XInput slot is active, allow any non-virtual SDL joystick
        for d in devs:
            if not d.get("is_virtual_vigem"):
                return d["index"]
        return None

    def _loop(self):
        tick_count = 0
        window_start = time.perf_counter()
        last_tick = window_start
        jitter_acc = 0.0

        while self._running:
            now = time.perf_counter()
            with self._lock:
                target_hz = max(60, min(1000, int(self.processor.profile.get("polling_rate_hz", 250))))

            interval = 1.0 / target_hz
            dt = now - last_tick
            last_tick = now
            jitter_acc += abs(dt - interval) * 1000.0
            tick_count += 1

            if now - window_start >= 0.5:
                elapsed = now - window_start
                self._actual_hz = round(tick_count / elapsed, 1)
                self._jitter_ms = round(jitter_acc / max(1, tick_count), 3)
                tick_count = 0
                jitter_acc = 0.0
                window_start = now

            # Refresh battery & HID every 2 seconds
            if now - self._last_battery_check > 2.0:
                self._last_battery_check = now
                if self.active_slot is not None:
                    self._battery_cache[self.active_slot] = xinput.get_battery(self.active_slot)

            if now - self._last_hid_check > 4.0:
                self._last_hid_check = now
                try:
                    self._hid_cache = hid_devices.scan_hid_gamepads()
                except Exception:
                    pass

            slot = None
            di_idx = None
            raw = None

            if not self.source_mode.startswith("dinput:"):
                slot = self._pick_slot()
                self.active_slot = slot
                if slot is not None:
                    raw = xinput.get_state(slot)
                    self._active_input_type = "xinput"
                    self._active_di_index = None

            if raw is None and not self.source_mode.startswith("xinput:"):
                self.active_slot = None
                di_idx = self._pick_dinput_index()
                self._active_di_index = di_idx
                if di_idx is not None:
                    raw = self.dinput.get_state(di_idx)
                    self._active_input_type = "dinput"
            elif raw is None:
                self._active_di_index = None

            if raw is None and now - self._last_dinput_refresh > 2.5:
                self._last_dinput_refresh = now
                self.dinput.refresh()

            # Auto-load bound profile when a device connects
            dev_key = self._current_device_key()
            if dev_key and dev_key != self._last_device_key:
                self._last_device_key = dev_key
                bound = self.settings.get("device_profiles", {}).get(dev_key)
                if bound and bound != self.active_profile_name:
                    with self._lock:
                        self.processor.set_profile(self.load_profile(bound))
                        self.active_profile_name = bound
            elif not dev_key:
                self._last_device_key = None

            if raw is not None:
                if not self._was_connected:
                    self._was_connected = True
                    threading.Thread(target=hidhide.sync_on_reconnect, daemon=True).start()

                with self._lock:
                    processed = self.processor.process(raw, now)
                    vpad = self._vpad if self.virtual_enabled else None

                if vpad is not None:
                    vpad.update(
                        processed["buttons"],
                        processed["lt"],
                        processed["rt"],
                        processed["lx"],
                        processed["ly"],
                        processed["rx"],
                        processed["ry"],
                    )

                if slot is not None:
                    bat = self._battery_cache.get(slot) or xinput.get_battery(slot)
                    caps = xinput.get_capabilities(slot)
                else:
                    bat = {"type": "USB/DInput", "level": "FULL", "percent": None}
                    caps = {"subtype": "DirectInput", "wireless": False}

                # Prefer Sony HID exact battery % if available and XInput reports UNKNOWN
                if bat.get("percent") is None and self._hid_cache:
                    for hd in self._hid_cache:
                        if hd.get("battery") and hd["battery"].get("percent") is not None:
                            bat = hd["battery"]
                            break

                self.latest_telemetry = {
                    "connected": True,
                    "input_type": self._active_input_type,
                    "slot": slot if slot is not None else f"DI:{di_idx}",
                    "virtual_enabled": self.virtual_enabled,
                    "virtual_slot": self.virtual_slot,
                    "virtual_error": self.virtual_error,
                    "polling_hz": self._actual_hz,
                    "target_hz": target_hz,
                    "jitter_ms": self._jitter_ms,
                    "battery": bat,
                    "capabilities": caps,
                    "hid_devices": self._hid_cache,
                    "raw": processed["norm"]["raw"],
                    "out": processed["norm"]["out"],
                }
            else:
                if self._was_connected:
                    self._was_connected = False
                    with self._lock:
                        self.processor._prev_l = None
                        self.processor._prev_r = None
                        if self.virtual_enabled and self._vpad is not None:
                            self._vpad.reset()

                self.latest_telemetry = {
                    "connected": False,
                    "input_type": None,
                    "slot": None,
                    "virtual_enabled": self.virtual_enabled,
                    "virtual_slot": self.virtual_slot,
                    "virtual_error": self.virtual_error,
                    "polling_hz": self._actual_hz,
                    "target_hz": target_hz,
                    "jitter_ms": self._jitter_ms,
                    "battery": {"type": "DISCONNECTED", "level": "UNKNOWN", "percent": None},
                    "capabilities": None,
                    "hid_devices": self._hid_cache,
                    "raw": {"lx": 0.0, "ly": 0.0, "rx": 0.0, "ry": 0.0, "lt": 0.0, "rt": 0.0, "buttons": 0, "dinput_buttons": []},
                    "out": {"lx": 0.0, "ly": 0.0, "rx": 0.0, "ry": 0.0, "lt": 0.0, "rt": 0.0, "buttons": 0},
                }

            # Precise sleep
            spent = time.perf_counter() - now
            rem = interval - spent
            if rem > 0.0015:
                time.sleep(rem - 0.001)
            while time.perf_counter() - now < interval:
                pass

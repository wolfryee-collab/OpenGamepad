"""
Universal DirectInput / Generic USB Gamepad reader using pygame-ce (SDL2).
Enables support for any non-XInput / no-name / legacy / PS-style USB controller.
"""

from __future__ import annotations

import os

os.environ.setdefault("SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", "1")
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
# Disable RAWINPUT and WGI backends when using dummy video driver (no HWND),
# so SDL2 uses WinMM / DirectInput / XInput reliably in headless background threads.
os.environ.setdefault("SDL_JOYSTICK_RAWINPUT", "0")
os.environ.setdefault("SDL_JOYSTICK_WGI", "0")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

try:
    import pygame
except ImportError:
    pygame = None

from vigem import XUSB_BUTTON_MAP

# Standard fallback DirectInput button index -> XInput button name
DEFAULT_DINPUT_BTN_MAP = [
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


class DirectInputManager:
    def __init__(self):
        self._initialized = False
        self._joysticks: list = []
        self._last_scan = 0.0

    def ensure_init(self) -> bool:
        if pygame is None:
            return False
        if not self._initialized:
            try:
                pygame.display.init()
                pygame.joystick.init()
                self._initialized = True
                self.refresh()
            except Exception:
                return False
        return True

    def refresh(self):
        if not self.ensure_init():
            return
        try:
            pygame.joystick.quit()
            pygame.joystick.init()
            self._joysticks = []
            for i in range(pygame.joystick.get_count()):
                js = pygame.joystick.Joystick(i)
                self._joysticks.append(js)
        except Exception:
            self._joysticks = []

    def list_devices(self) -> list[dict]:
        if not self.ensure_init():
            return []
        out = []
        for idx, js in enumerate(self._joysticks):
            try:
                name = js.get_name() or f"Generic Gamepad {idx}"
                guid = (js.get_guid() or "").lower() if hasattr(js, "get_guid") else ""
                up = name.upper()
                # SDL2 marks XInput devices with '78' ('x') at byte 14 of the 16-byte GUID
                is_sdl_xinput = (len(guid) == 32 and guid[28:30] == "78") or up.startswith("XINPUT CONTROLLER")
                is_vigem_x360 = (
                    "XBOX 360 FOR WINDOWS" in up
                    or (len(guid) >= 20 and guid[8:12] == "5e04" and guid[16:20] == "8e02")
                )
                is_xinput_like = bool(is_sdl_xinput or is_vigem_x360)
                out.append({
                    "index": idx,
                    "name": name,
                    "guid": guid,
                    "axes": js.get_numaxes(),
                    "buttons": js.get_numbuttons(),
                    "hats": js.get_numhats(),
                    "is_xinput_like": is_xinput_like,
                    "is_virtual_vigem": bool(is_vigem_x360),
                })
            except Exception:
                pass
        return out

    def get_state(self, index: int = 0) -> dict | None:
        if not self.ensure_init():
            return None
        try:
            pygame.event.pump()
        except Exception:
            return None

        if index < 0 or index >= len(self._joysticks):
            return None

        js = self._joysticks[index]
        try:
            num_axes = js.get_numaxes()
            num_btns = js.get_numbuttons()
            num_hats = js.get_numhats()

            def _axis(i: int) -> float:
                return float(js.get_axis(i)) if i < num_axes else 0.0

            lx = int(max(-1.0, min(1.0, _axis(0))) * 32767)
            ly = int(max(-1.0, min(1.0, -_axis(1))) * 32767)

            # Most generic/no-name controllers put R-stick on axes (2, 3) or (3, 4)
            rx_raw = _axis(2) if num_axes >= 4 else 0.0
            ry_raw = -_axis(3) if num_axes >= 4 else 0.0
            rx = int(max(-1.0, min(1.0, rx_raw)) * 32767)
            ry = int(max(-1.0, min(1.0, ry_raw)) * 32767)

            # Triggers on axes 4, 5 if available (-1..1 -> 0..255)
            lt = 0
            rt = 0
            if num_axes >= 6:
                lt = int(max(0.0, min(1.0, (_axis(4) + 1.0) * 0.5)) * 255)
                rt = int(max(0.0, min(1.0, (_axis(5) + 1.0) * 0.5)) * 255)

            buttons_mask = 0
            raw_pressed: list[int] = []
            for b in range(min(32, num_btns)):
                if js.get_button(b):
                    raw_pressed.append(b)
                    if b < len(DEFAULT_DINPUT_BTN_MAP):
                        xname = DEFAULT_DINPUT_BTN_MAP[b]
                        buttons_mask |= XUSB_BUTTON_MAP.get(xname, 0)

            # Map hat 0 -> D-Pad
            if num_hats > 0:
                hx, hy = js.get_hat(0)
                if hy > 0:
                    buttons_mask |= XUSB_BUTTON_MAP["UP"]
                elif hy < 0:
                    buttons_mask |= XUSB_BUTTON_MAP["DOWN"]
                if hx < 0:
                    buttons_mask |= XUSB_BUTTON_MAP["LEFT"]
                elif hx > 0:
                    buttons_mask |= XUSB_BUTTON_MAP["RIGHT"]

            # Map digital L2/R2 buttons (6/7) on 12-button PS-style DInput pads without analog trigger axes
            if num_axes < 6 and num_btns >= 12:
                if js.get_button(6):
                    lt = 255
                if js.get_button(7):
                    rt = 255

            return {
                "packet": 0,
                "buttons": buttons_mask,
                "lt": lt,
                "rt": rt,
                "lx": lx,
                "ly": ly,
                "rx": rx,
                "ry": ry,
                "raw_dinput_buttons": raw_pressed,
            }
        except Exception:
            return None

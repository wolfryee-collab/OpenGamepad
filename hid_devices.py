"""
HID device scanner & battery reader for DualSense, DualShock 4, Switch Pro, Xbox, and generic HID gamepads.
"""

from __future__ import annotations

try:
    import hid
except ImportError:
    hid = None

# Known controller Vendor IDs & Product IDs
KNOWN_CONTROLLERS = {
    (0x054C, 0x0CE6): ("Sony DualSense", "dualsense"),
    (0x054C, 0x0DF2): ("Sony DualSense Edge", "dualsense"),
    (0x054C, 0x09CC): ("Sony DualShock 4 v2", "ds4"),
    (0x054C, 0x05C4): ("Sony DualShock 4 v1", "ds4"),
    (0x057E, 0x2009): ("Nintendo Switch Pro", "switch_pro"),
    (0x045E, 0x02EA): ("Xbox One S Controller", "xbox"),
    (0x045E, 0x0B12): ("Xbox Series X|S Controller", "xbox"),
    (0x045E, 0x0B13): ("Xbox Series X|S (BT)", "xbox"),
    (0x045E, 0x0B00): ("Xbox Elite Series 2", "xbox"),
    (0x045E, 0x028E): ("Xbox 360 Controller", "xbox"),
}

GAMEPAD_USAGES = {(0x01, 0x04), (0x01, 0x05)}  # Generic Desktop: Joystick, Gamepad


def is_virtual_vigem_hid(vid: int, pid: int, serial: str | None) -> bool:
    """Return True if this HID entry matches a ViGEmBus virtual Xbox 360 target (serial '01'..'04')."""
    if vid != 0x045E or pid != 0x028E:
        return False
    s = (serial or "").strip()
    return bool(s.isdigit() and 1 <= len(s) <= 2)


def scan_hid_gamepads(include_virtual: bool = False) -> list[dict]:
    """Return list of connected HID gamepads with VID/PID, name, interface, and battery if supported."""
    if hid is None:
        return []

    seen = set()
    devices = []
    try:
        enum_list = hid.enumerate()
    except Exception:
        return []

    for d in enum_list:
        vid = d.get("vendor_id", 0)
        pid = d.get("product_id", 0)
        usage_page = d.get("usage_page", 0)
        usage = d.get("usage", 0)
        is_known = (vid, pid) in KNOWN_CONTROLLERS
        is_gamepad = (usage_page, usage) in GAMEPAD_USAGES

        if not (is_known or is_gamepad):
            continue

        serial_str = d.get("serial_number") or ""
        if not include_virtual and is_virtual_vigem_hid(vid, pid, serial_str):
            continue

        key = (vid, pid, d.get("serial_number") or d.get("path"))
        if key in seen:
            continue
        seen.add(key)

        known_name, family = KNOWN_CONTROLLERS.get((vid, pid), (None, "generic"))
        product_name = d.get("product_string") or known_name or f"HID Gamepad ({vid:04X}:{pid:04X})"

        info = {
            "vid": f"0x{vid:04X}",
            "pid": f"0x{pid:04X}",
            "name": product_name,
            "manufacturer": d.get("manufacturer_string") or "",
            "serial": d.get("serial_number") or "",
            "family": family,
            "path": d.get("path", b"").decode(errors="ignore")
            if isinstance(d.get("path"), (bytes, bytearray))
            else str(d.get("path", "")),
            "battery": None,
        }

        # Try reading battery for DualSense / DualShock 4 non-blockingly
        if family in ("dualsense", "ds4"):
            info["battery"] = _read_sony_battery(d.get("path"), family)

        devices.append(info)

    return devices


def _read_sony_battery(path, family: str) -> dict | None:
    if hid is None or not path:
        return None
    dev = None
    try:
        dev = hid.device()
        dev.open_path(path)
        dev.set_nonblocking(True)
        data = dev.read(64)
        if not data:
            return None
        # DualSense USB (report 0x01, len 64) or BT (report 0x31)
        if family == "dualsense":
            offset = 53 if data[0] == 0x01 and len(data) > 54 else (54 if data[0] == 0x31 and len(data) > 55 else None)
            if offset is not None:
                bat_byte = data[offset]
                level_raw = bat_byte & 0x0F
                charging = bool((bat_byte >> 4) & 0x0F)
                pct = min(100, level_raw * 10 + 5)
                return {
                    "type": "CHARGING" if charging else "LI-ION",
                    "level": "FULL" if pct >= 80 else ("MEDIUM" if pct >= 40 else "LOW"),
                    "percent": pct,
                }
        elif family == "ds4":
            if data[0] == 0x01 and len(data) > 30:
                cable = bool(data[30] & 0x10)
                lvl = data[30] & 0x0F
                pct = min(100, lvl * 10 + (0 if cable else 5))
                return {
                    "type": "WIRED" if cable else "LI-ION",
                    "level": "FULL" if pct >= 80 else ("MEDIUM" if pct >= 40 else "LOW"),
                    "percent": pct,
                }
    except Exception:
        return None
    finally:
        if dev is not None:
            try:
                dev.close()
            except Exception:
                pass
    return None

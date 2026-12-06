"""
Windows XInput ctypes wrapper for reading controller state, rumble, capabilities, and battery info.
"""

import ctypes
from ctypes import c_uint32, c_ushort, c_ubyte, c_short, byref

ERROR_SUCCESS = 0
ERROR_DEVICE_NOT_CONNECTED = 1167

BATTERY_DEVTYPE_GAMEPAD = 0x00

BATTERY_TYPES = {
    0x00: "DISCONNECTED",
    0x01: "WIRED",
    0x02: "ALKALINE",
    0x03: "NIMH",
    0xFF: "UNKNOWN",
}

BATTERY_LEVELS = {
    0x00: ("EMPTY", 5),
    0x01: ("LOW", 25),
    0x02: ("MEDIUM", 65),
    0x03: ("FULL", 100),
}

SUBTYPES = {
    0x00: "Unknown",
    0x01: "Gamepad",
    0x02: "Wheel",
    0x03: "Arcade Stick",
    0x04: "Flight Stick",
    0x05: "Dance Pad",
    0x06: "Guitar",
    0x07: "Guitar Alt",
    0x08: "Drum Kit",
    0x0B: "Guitar Bass",
    0x13: "Arcade Pad",
}


class XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons", c_ushort),
        ("bLeftTrigger", c_ubyte),
        ("bRightTrigger", c_ubyte),
        ("sThumbLX", c_short),
        ("sThumbLY", c_short),
        ("sThumbRX", c_short),
        ("sThumbRY", c_short),
    ]


class XINPUT_STATE(ctypes.Structure):
    _fields_ = [
        ("dwPacketNumber", c_uint32),
        ("Gamepad", XINPUT_GAMEPAD),
    ]


class XINPUT_VIBRATION(ctypes.Structure):
    _fields_ = [
        ("wLeftMotorSpeed", c_ushort),
        ("wRightMotorSpeed", c_ushort),
    ]


class XINPUT_BATTERY_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BatteryType", c_ubyte),
        ("BatteryLevel", c_ubyte),
    ]


class XINPUT_CAPABILITIES(ctypes.Structure):
    _fields_ = [
        ("Type", c_ubyte),
        ("SubType", c_ubyte),
        ("Flags", c_ushort),
        ("Gamepad", XINPUT_GAMEPAD),
        ("Vibration", XINPUT_VIBRATION),
    ]


def _load_xinput():
    for dll_name in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
        try:
            return ctypes.WinDLL(dll_name), dll_name
        except OSError:
            continue
    raise RuntimeError("No XInput DLL found on system")


_xinput_dll, XINPUT_DLL_NAME = _load_xinput()

_xinput_dll.XInputGetState.argtypes = [c_uint32, ctypes.POINTER(XINPUT_STATE)]
_xinput_dll.XInputGetState.restype = c_uint32

_xinput_dll.XInputSetState.argtypes = [c_uint32, ctypes.POINTER(XINPUT_VIBRATION)]
_xinput_dll.XInputSetState.restype = c_uint32

_has_battery = hasattr(_xinput_dll, "XInputGetBatteryInformation")
if _has_battery:
    _xinput_dll.XInputGetBatteryInformation.argtypes = [
        c_uint32,
        c_ubyte,
        ctypes.POINTER(XINPUT_BATTERY_INFORMATION),
    ]
    _xinput_dll.XInputGetBatteryInformation.restype = c_uint32

_has_caps = hasattr(_xinput_dll, "XInputGetCapabilities")
if _has_caps:
    _xinput_dll.XInputGetCapabilities.argtypes = [
        c_uint32,
        c_uint32,
        ctypes.POINTER(XINPUT_CAPABILITIES),
    ]
    _xinput_dll.XInputGetCapabilities.restype = c_uint32


def get_state(user_index: int):
    state = XINPUT_STATE()
    res = _xinput_dll.XInputGetState(user_index, byref(state))
    if res != ERROR_SUCCESS:
        return None
    gp = state.Gamepad
    return {
        "packet": state.dwPacketNumber,
        "buttons": gp.wButtons,
        "lt": gp.bLeftTrigger,
        "rt": gp.bRightTrigger,
        "lx": gp.sThumbLX,
        "ly": gp.sThumbLY,
        "rx": gp.sThumbRX,
        "ry": gp.sThumbRY,
    }


def set_state(user_index: int, left_motor: float, right_motor: float) -> bool:
    """Set rumble motors (0.0 .. 1.0)."""
    vib = XINPUT_VIBRATION(
        wLeftMotorSpeed=int(max(0.0, min(1.0, left_motor)) * 65535),
        wRightMotorSpeed=int(max(0.0, min(1.0, right_motor)) * 65535),
    )
    return _xinput_dll.XInputSetState(user_index, byref(vib)) == ERROR_SUCCESS


def get_battery(user_index: int):
    if not _has_battery:
        return {"type": "UNKNOWN", "level": "UNKNOWN", "percent": None}
    info = XINPUT_BATTERY_INFORMATION()
    res = _xinput_dll.XInputGetBatteryInformation(
        user_index, BATTERY_DEVTYPE_GAMEPAD, byref(info)
    )
    if res != ERROR_SUCCESS:
        return {"type": "DISCONNECTED", "level": "UNKNOWN", "percent": None}
    btype = BATTERY_TYPES.get(info.BatteryType, "UNKNOWN")
    if btype == "WIRED":
        return {"type": "WIRED", "level": "FULL", "percent": 100}
    if btype == "DISCONNECTED":
        return {"type": "DISCONNECTED", "level": "UNKNOWN", "percent": None}
    lvl_name, pct = BATTERY_LEVELS.get(info.BatteryLevel, ("UNKNOWN", None))
    return {"type": btype, "level": lvl_name, "percent": pct}


def get_capabilities(user_index: int):
    if not _has_caps:
        return {"subtype": "Gamepad", "wireless": False}
    caps = XINPUT_CAPABILITIES()
    res = _xinput_dll.XInputGetCapabilities(user_index, 0, byref(caps))
    if res != ERROR_SUCCESS:
        return None
    return {
        "subtype": SUBTYPES.get(caps.SubType, "Gamepad"),
        "wireless": bool(caps.Flags & 0x0002),
        "ffb": bool(caps.Flags & 0x0001),
    }

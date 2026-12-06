"""
ViGEmClient.dll ctypes wrapper for Virtual Xbox 360 Controller emulation.
Uses the system's Nefarius ViGEmBus driver without requiring C++ compilation.
"""

import ctypes
import os
import sys
from ctypes import c_void_p, c_uint32, c_ushort, c_ubyte, c_short, CFUNCTYPE

VIGEM_ERROR_NONE = 0x20000000

XUSB_BUTTON_MAP = {
    "UP": 0x0001,
    "DOWN": 0x0002,
    "LEFT": 0x0004,
    "RIGHT": 0x0008,
    "START": 0x0010,
    "BACK": 0x0020,
    "LS": 0x0040,
    "RS": 0x0080,
    "LB": 0x0100,
    "RB": 0x0200,
    "GUIDE": 0x0400,
    "A": 0x1000,
    "B": 0x2000,
    "X": 0x4000,
    "Y": 0x8000,
}


class XUSB_REPORT(ctypes.Structure):
    _fields_ = [
        ("wButtons", c_ushort),
        ("bLeftTrigger", c_ubyte),
        ("bRightTrigger", c_ubyte),
        ("sThumbLX", c_short),
        ("sThumbLY", c_short),
        ("sThumbRX", c_short),
        ("sThumbRY", c_short),
    ]


# void CALLBACK notification(PVIGEM_CLIENT Client, PVIGEM_TARGET Target, UCHAR LargeMotor, UCHAR SmallMotor, UCHAR LedNumber, LPVOID UserData)
X360_NOTIFICATION_CB = CFUNCTYPE(
    None, c_void_p, c_void_p, c_ubyte, c_ubyte, c_ubyte, c_void_p
)


class ViGEmClient:
    def __init__(self, dll_path: str | None = None):
        if dll_path is None:
            res_dir = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
            dll_path = os.path.join(res_dir, "bin", "ViGEmClient.dll")
        if not os.path.exists(dll_path):
            raise FileNotFoundError(f"ViGEmClient.dll not found at {dll_path}")

        self._dll = ctypes.CDLL(dll_path)
        self._setup_signatures()
        self._client = self._dll.vigem_alloc()
        if not self._client:
            raise RuntimeError("vigem_alloc() failed")

        res = self._dll.vigem_connect(self._client) & 0xFFFFFFFF
        if res != VIGEM_ERROR_NONE:
            self._dll.vigem_free(self._client)
            self._client = None
            raise RuntimeError(f"vigem_connect() failed with code {hex(res)}. Is ViGEmBus installed?")

    def _setup_signatures(self):
        d = self._dll
        d.vigem_alloc.restype = c_void_p
        d.vigem_free.argtypes = [c_void_p]
        d.vigem_connect.argtypes = [c_void_p]
        d.vigem_connect.restype = c_uint32
        d.vigem_disconnect.argtypes = [c_void_p]

        d.vigem_target_x360_alloc.restype = c_void_p
        d.vigem_target_free.argtypes = [c_void_p]
        d.vigem_target_add.argtypes = [c_void_p, c_void_p]
        d.vigem_target_add.restype = c_uint32
        d.vigem_target_remove.argtypes = [c_void_p, c_void_p]
        d.vigem_target_remove.restype = c_uint32

        d.vigem_target_x360_update.argtypes = [c_void_p, c_void_p, XUSB_REPORT]
        d.vigem_target_x360_update.restype = c_uint32

        d.vigem_target_x360_register_notification.argtypes = [
            c_void_p, c_void_p, X360_NOTIFICATION_CB, c_void_p
        ]
        d.vigem_target_x360_register_notification.restype = c_uint32
        d.vigem_target_x360_unregister_notification.argtypes = [c_void_p]

    @property
    def handle(self):
        return self._client

    def close(self):
        if self._client:
            try:
                self._dll.vigem_disconnect(self._client)
            finally:
                self._dll.vigem_free(self._client)
                self._client = None


class VirtualX360Gamepad:
    """Virtual Xbox 360 controller powered by ViGEmBus."""

    def __init__(self, client: ViGEmClient | None = None):
        self._owns_client = client is None
        self._client = client or ViGEmClient()
        self._dll = self._client._dll
        self._target = self._dll.vigem_target_x360_alloc()
        if not self._target:
            raise RuntimeError("vigem_target_x360_alloc() failed")

        res = self._dll.vigem_target_add(self._client.handle, self._target) & 0xFFFFFFFF
        if res != VIGEM_ERROR_NONE:
            self._dll.vigem_target_free(self._target)
            self._target = None
            raise RuntimeError(f"vigem_target_add() failed: {hex(res)}")

        self._report = XUSB_REPORT()
        self._notif_cb_ref = None

    def register_rumble_callback(self, callback):
        """Register callback(large_motor_0_255, small_motor_0_255, led_number)."""
        def _cb(_client, _target, large_motor, small_motor, led_number, _user_data):
            try:
                callback(int(large_motor), int(small_motor), int(led_number))
            except Exception:
                pass

        self._notif_cb_ref = X360_NOTIFICATION_CB(_cb)
        self._dll.vigem_target_x360_register_notification(
            self._client.handle, self._target, self._notif_cb_ref, None
        )

    def update(
        self,
        buttons: int,
        lt: int,
        rt: int,
        lx: int,
        ly: int,
        rx: int,
        ry: int,
    ):
        if not self._target:
            return
        self._report.wButtons = buttons & 0xFFFF
        self._report.bLeftTrigger = max(0, min(255, lt))
        self._report.bRightTrigger = max(0, min(255, rt))
        self._report.sThumbLX = max(-32768, min(32767, lx))
        self._report.sThumbLY = max(-32768, min(32767, ly))
        self._report.sThumbRX = max(-32768, min(32767, rx))
        self._report.sThumbRY = max(-32768, min(32767, ry))
        self._dll.vigem_target_x360_update(self._client.handle, self._target, self._report)

    def reset(self):
        self.update(0, 0, 0, 0, 0, 0, 0)

    def close(self):
        if self._target:
            try:
                if self._notif_cb_ref is not None:
                    self._dll.vigem_target_x360_unregister_notification(self._target)
                    self._notif_cb_ref = None
                self._dll.vigem_target_remove(self._client.handle, self._target)
            finally:
                self._dll.vigem_target_free(self._target)
                self._target = None
        if self._owns_client and self._client:
            self._client.close()
            self._client = None

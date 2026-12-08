"""
Nefarius HidHide integration for OpenGamepad.
Completely hides physical XInput (XnaComposite) AND HIDClass gamepads from all games
and browsers while whitelisting OpenGamepad and placing the Virtual Xbox 360 controller on Slot 0.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from typing import Any

try:
    import hid
except ImportError:
    hid = None

HIDHIDE_CLI_PATHS = [
    r"C:\Program Files\Nefarius Software Solutions\HidHide\x64\HidHideCLI.exe",
    r"C:\Program Files\Nefarius Software Solutions\HidHide\HidHideCLI.exe",
]
HIDHIDE_RELEASES_API = "https://api.github.com/repos/nefarius/HidHide/releases/latest"

SEE_MASK_NOCLOSEPROCESS = 0x00000040
WAIT_TIMEOUT = 0x00000102


class SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIconOrMonitor", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


ctypes.windll.shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
ctypes.windll.shell32.ShellExecuteExW.restype = wintypes.BOOL


def find_hidhide_cli() -> str | None:
    for p in HIDHIDE_CLI_PATHS:
        if os.path.exists(p):
            return p
    return None


def _is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _run_cli_Fast(args: list[str]) -> tuple[int, str]:
    cli = find_hidhide_cli()
    if not cli:
        return -1, "HidHideCLI.exe not found"
    try:
        p = subprocess.run(
            [cli, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=5,
            creationflags=0x08000000,
        )
        out = (p.stdout or p.stderr or b"").decode("utf-8", errors="replace").strip()
        return p.returncode, out
    except Exception as exc:
        return 1, str(exc)


def _discover_physical_vid_pids() -> list[tuple[int, int, str]]:
    """Discover physical controller (VID, PID, Name) tuples, excluding ViGEmBus virtual X360."""
    # Check if 045E:028E has any real hardware XnaComposite instance (ViGEmBus uses USB\VID_045E&PID_028E\01..04)
    has_real_x360 = False
    found: dict[tuple[int, int], str] = {}
    try:
        ps = (
            "Get-PnpDevice -PresentOnly -Class XnaComposite -ErrorAction SilentlyContinue "
            "| Select-Object -ExpandProperty InstanceId"
        )
        p = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", ps],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=0x08000000,
        )
        for line in p.stdout.splitlines():
            inst = line.strip().upper()
            if re.match(r"^USB\\VID_045E&PID_028E\\\d{1,2}$", inst):
                continue
            if "VID_045E&PID_028E" in inst:
                has_real_x360 = True
            m = re.search(r"VID_([0-9A-F]{4})&PID_([0-9A-F]{4})", inst)
            if m:
                key = (int(m.group(1), 16), int(m.group(2), 16))
                found.setdefault(key, f"XInput Controller ({m.group(1)}:{m.group(2)})")
    except Exception:
        pass

    if hid is not None:
        try:
            for d in hid.enumerate():
                if (d.get("usage_page", 0), d.get("usage", 0)) not in {(1, 4), (1, 5)}:
                    continue
                vid = int(d.get("vendor_id", 0))
                pid = int(d.get("product_id", 0))
                if vid == 0x045E and pid == 0x028E and not has_real_x360:
                    continue
                pname = d.get("product_string") or f"Gamepad ({vid:04X}:{pid:04X})"
                if vid and pid:
                    found[(vid, pid)] = pname
        except Exception:
            pass

    return [(vid, pid, name) for (vid, pid), name in found.items()]


def _run_elevated_ps_with_callback(ps_code: str, on_poll=None, timeout_sec: float = 25.0) -> tuple[int, str]:
    temp_ps = os.path.join(tempfile.gettempdir(), f"og_hh_{os.getpid()}_{int(time.time()*1000)}.ps1")
    with open(temp_ps, "w", encoding="utf-8-sig") as f:
        f.write(ps_code)

    try:
        params = f'-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "{temp_ps}"'
        sei = SHELLEXECUTEINFOW()
        sei.cbSize = ctypes.sizeof(SHELLEXECUTEINFOW)
        sei.fMask = SEE_MASK_NOCLOSEPROCESS
        sei.lpVerb = None if _is_admin() else "runas"
        sei.lpFile = "powershell.exe"
        sei.lpParameters = params
        sei.nShow = 0

        if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei)):
            return 1, "Elevation cancelled or failed"

        hproc = sei.hProcess
        if not hproc:
            return 0, "OK"

        try:
            deadline = time.monotonic() + timeout_sec
            while time.monotonic() < deadline:
                res = ctypes.windll.kernel32.WaitForSingleObject(hproc, 60)
                if on_poll:
                    on_poll()
                if res != WAIT_TIMEOUT:
                    break
            exit_code = wintypes.DWORD(0)
            ctypes.windll.kernel32.GetExitCodeProcess(hproc, ctypes.byref(exit_code))
            return int(exit_code.value), "OK"
        finally:
            ctypes.windll.kernel32.CloseHandle(hproc)
    finally:
        try:
            if os.path.exists(temp_ps):
                os.remove(temp_ps)
        except Exception:
            pass


def get_status() -> dict[str, Any]:
    cli = find_hidhide_cli()
    if not cli:
        return {
            "installed": False,
            "cloaking": False,
            "whitelisted": False,
            "devices": [],
            "hidden_instances": [],
        }

    cloaking = False
    whitelisted = False
    hidden_instances: list[str] = []

    rc, out = _run_cli_Fast(["--cloak-state"])
    if rc == 0 and out:
        cloaking = "--cloak-on" in out.lower()

    rc2, out2 = _run_cli_Fast(["--app-list"])
    exe_lower = os.path.abspath(sys.executable).lower()
    if rc2 == 0 and out2:
        whitelisted = exe_lower in out2.lower()

    rc3, out3 = _run_cli_Fast(["--dev-list"])
    if rc3 == 0 and out3:
        hidden_instances = re.findall(r'--dev-hide\s+"([^"]+)"', out3)

    devices = [
        {"vid_pid": f"{vid:04X}:{pid:04X}", "name": name}
        for vid, pid, name in _discover_physical_vid_pids()
    ]
    return {
        "installed": True,
        "cloaking": cloaking,
        "whitelisted": whitelisted,
        "devices": devices,
        "hidden_instances": hidden_instances,
    }


def enable_cloaking(engine=None) -> dict[str, Any]:
    cli = find_hidhide_cli()
    if not cli:
        return {"ok": False, "error": "HidHide is not installed"}

    was_virtual = bool(engine and engine.virtual_enabled)
    if was_virtual:
        engine.set_virtual_enabled(False)
        time.sleep(0.25)

    vid_pids = _discover_physical_vid_pids()
    if not vid_pids:
        if was_virtual:
            engine.set_virtual_enabled(True)
        return {"ok": False, "error": "No physical gamepad detected"}

    exe_path = os.path.abspath(sys.executable).replace("'", "''")
    cli_escaped = cli.replace("'", "''")

    flag_free = os.path.join(tempfile.gettempdir(), f"og_slot0_free_{os.getpid()}.flag")
    flag_claimed = os.path.join(tempfile.gettempdir(), f"og_slot0_claimed_{os.getpid()}.flag")
    for fl in (flag_free, flag_claimed):
        if os.path.exists(fl):
            try:
                os.remove(fl)
            except Exception:
                pass

    patterns = ", ".join(f"'*VID_{v:04X}&PID_{p:04X}*'" for v, p, _ in vid_pids)
    usb_patterns = ", ".join(f"'USB\\VID_{v:04X}&PID_{p:04X}*'" for v, p, _ in vid_pids)
    ff_esc = flag_free.replace("'", "''")
    fc_esc = flag_claimed.replace("'", "''")

    ps_code = f"""
$cli = '{cli_escaped}'
$exe = '{exe_path}'
$patterns = @({patterns})
$usbPatterns = @({usb_patterns})

@() | & $cli '--app-reg' $exe

$matchedInst = @()
foreach ($d in (Get-PnpDevice -ErrorAction SilentlyContinue | Where-Object {{ $_.Class -eq 'XnaComposite' -or $_.Class -eq 'HIDClass' -or $_.Class -eq 'Mouse' -or $_.Class -eq 'Keyboard' }})) {{
    foreach ($pat in $patterns) {{
        if ($d.InstanceId -like $pat) {{
            $matchedInst += $d.InstanceId
            break
        }}
    }}
}}
foreach ($inst in $matchedInst) {{
    @() | & $cli '--dev-hide' $inst
}}
@() | & $cli '--inv-off' '--cloak-on'

$usbParents = @()
foreach ($u in (Get-PnpDevice -PresentOnly -Class USB -ErrorAction SilentlyContinue)) {{
    foreach ($upat in $usbPatterns) {{
        if ($u.InstanceId -like $upat) {{
            $usbParents += $u.InstanceId
            break
        }}
    }}
}}

Set-Content -LiteralPath '{ff_esc}' -Value '1'
foreach ($up in $usbParents) {{
    pnputil /restart-device $up | Out-Null
}}

Start-Sleep -Milliseconds 1200
foreach ($d in (Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object {{ $_.Class -eq 'XnaComposite' -or $_.Class -eq 'HIDClass' -or $_.Class -eq 'Mouse' -or $_.Class -eq 'Keyboard' }})) {{
    foreach ($pat in $patterns) {{
        if ($d.InstanceId -like $pat) {{
            @() | & $cli '--dev-hide' $d.InstanceId
            break
        }}
    }}
}}
"""

    claimed_done = {"done": False}

    def _poll_handshake():
        if not claimed_done["done"] and os.path.exists(flag_free):
            claimed_done["done"] = True
            # Poll every 30ms for up to 4s until pnputil /restart-device drops Slot 0
            try:
                import xinput as _xi
                for _ in range(130):
                    if _xi.get_state(0) is None:
                        break
                    time.sleep(0.03)
            except Exception:
                time.sleep(0.5)
            if engine is not None:
                engine.set_virtual_enabled(True)
            with open(flag_claimed, "w") as f:
                f.write("1")

    try:
        rc, msg = _run_elevated_ps_with_callback(ps_code, on_poll=_poll_handshake, timeout_sec=30.0)
    finally:
        if engine is not None and was_virtual and not engine.virtual_enabled:
            engine.set_virtual_enabled(True)
        for fl in (flag_free, flag_claimed):
            if os.path.exists(fl):
                try:
                    os.remove(fl)
                except Exception:
                    pass

    if rc != 0:
        return {"ok": False, "error": msg}
    return {"ok": True, "status": get_status()}


def sync_on_reconnect():
    """Silently hide any newly-created PnP instances of already-hidden VID:PIDs when running elevated."""
    if not _is_admin():
        return
    cli = find_hidhide_cli()
    if not cli:
        return
    st = get_status()
    if not st.get("cloaking"):
        return
    hidden = set(st.get("hidden_instances", []))
    vid_pids = _discover_physical_vid_pids()
    if not vid_pids:
        return
    patterns = ", ".join(f"'*VID_{v:04X}&PID_{p:04X}*'" for v, p, _ in vid_pids)
    ps = (
        f"$patterns = @({patterns}); "
        "Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | "
        "Where-Object { $_.Class -eq 'XnaComposite' -or $_.Class -eq 'HIDClass' -or $_.Class -eq 'Mouse' -or $_.Class -eq 'Keyboard' } | "
        "ForEach-Object { foreach ($pat in $patterns) { if ($_.InstanceId -like $pat) { $_.InstanceId; break } } }"
    )
    try:
        p = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", ps],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=0x08000000,
        )
        new_insts = [x.strip() for x in p.stdout.splitlines() if x.strip() and x.strip() not in hidden]
        if new_insts:
            args = ["--app-reg", os.path.abspath(sys.executable)]
            for inst in new_insts:
                args.extend(["--dev-hide", inst])
            _run_cli_Fast(args)
    except Exception:
        pass


def disable_cloaking(_engine=None) -> dict[str, Any]:
    cli = find_hidhide_cli()
    if not cli:
        return {"ok": False, "error": "HidHide is not installed"}

    st = get_status()
    hidden = st.get("hidden_instances", [])
    cli_escaped = cli.replace("'", "''")

    # Collect VID_xxxx&PID_xxxx from hidden instances so we can restart their USB parents
    vp_set = set()
    for inst in hidden:
        m = re.search(r"VID_([0-9A-F]{4})&PID_([0-9A-F]{4})", inst.upper())
        if m:
            vp_set.add((m.group(1), m.group(2)))
    for v, p, _ in _discover_physical_vid_pids():
        vp_set.add((f"{v:04X}", f"{p:04X}"))

    unhide_lines = "\n".join(
        f"@() | & $cli '--dev-unhide' '{inst.replace(chr(39), chr(39)*2)}'"
        for inst in hidden
        if inst
    )
    usb_patterns = ", ".join(f"'USB\\VID_{v}&PID_{p}*'" for v, p in vp_set)

    ps_code = f"""
$cli = '{cli_escaped}'
@() | & $cli '--cloak-off'
{unhide_lines}
$usbPatterns = @({usb_patterns})
foreach ($u in (Get-PnpDevice -PresentOnly -Class USB -ErrorAction SilentlyContinue)) {{
    foreach ($upat in $usbPatterns) {{
        if ($u.InstanceId -like $upat) {{
            pnputil /restart-device $u.InstanceId | Out-Null
            break
        }}
    }}
}}
"""
    rc, msg = _run_elevated_ps_with_callback(ps_code, timeout_sec=25.0)
    if rc != 0:
        return {"ok": False, "error": msg}
    return {"ok": True, "status": get_status()}


def install_hidhide() -> dict[str, Any]:
    """Download the official Nefarius HidHide installer (.exe or .msi) from GitHub and launch it."""
    try:
        req = urllib.request.Request(
            HIDHIDE_RELEASES_API,
            headers={"Accept": "application/vnd.github+json", "User-Agent": "OpenGamepad"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            rel = json.loads(resp.read().decode("utf-8"))

        dl_url = None
        asset_name = ""
        for asset in rel.get("assets", []):
            name = asset.get("name", "")
            low = name.lower()
            if (low.endswith(".exe") or low.endswith(".msi")) and ("x64" in low or "hidhide" in low):
                dl_url = asset.get("browser_download_url")
                asset_name = name
                break
        if not dl_url:
            for asset in rel.get("assets", []):
                name = asset.get("name", "")
                low = name.lower()
                if low.endswith(".exe") or low.endswith(".msi"):
                    dl_url = asset.get("browser_download_url")
                    asset_name = name
                    break
        if not dl_url:
            return {"ok": False, "error": "HidHide installer asset not found"}

        ext = ".msi" if asset_name.lower().endswith(".msi") else ".exe"
        inst_path = os.path.join(tempfile.gettempdir(), f"HidHide_Setup{ext}")
        dl_req = urllib.request.Request(dl_url, headers={"User-Agent": "OpenGamepad"})
        with urllib.request.urlopen(dl_req, timeout=90) as resp, open(inst_path, "wb") as f:
            f.write(resp.read())

        if ext == ".msi":
            subprocess.Popen(["msiexec", "/i", inst_path])
        else:
            ctypes.windll.shell32.ShellExecuteW(None, "runas", inst_path, None, None, 1)
        return {"ok": True, "installer_path": inst_path}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

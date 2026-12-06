"""
Nefarius HidHide integration for OpenGamepad.
Prevents double-input in games (e.g. GTA IV, Elden Ring) by hiding the physical
gamepad from all apps except OpenGamepad while keeping the ViGEmBus virtual controller visible.
"""

from __future__ import annotations

import ctypes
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


def _run_cli(args: list[str], elevate: bool = False) -> tuple[int, str]:
    cli = find_hidhide_cli()
    if not cli:
        return -1, "HidHideCLI.exe not found"

    if elevate and not _is_admin():
        arg_str = " ".join(f'"{a}"' if " " in a else a for a in args)
        res = ctypes.windll.shell32.ShellExecuteW(None, "runas", cli, arg_str, None, 0)
        if res > 32:
            time.sleep(0.7)
            return 0, "OK"
        return 1, f"Elevation cancelled or failed ({res})"

    try:
        p = subprocess.run(
            [cli, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=5,
            creationflags=0x08000000,  # CREATE_NO_WINDOW
        )
        out = (p.stdout or p.stderr or b"").decode("utf-8", errors="replace").strip()
        return p.returncode, out
    except Exception as exc:
        return 1, str(exc)


def _enumerate_physical_hid_instances() -> list[dict[str, str]]:
    """Use hidapi to reliably find physical gamepad Windows Device Instance IDs."""
    if hid is None:
        return []
    found: dict[str, str] = {}
    try:
        for d in hid.enumerate():
            up = d.get("usage_page", 0)
            u = d.get("usage", 0)
            if (up, u) not in {(0x01, 0x04), (0x01, 0x05)}:
                continue
            vid = d.get("vendor_id", 0)
            pid = d.get("product_id", 0)
            pname = d.get("product_string") or f"HID Gamepad ({vid:04X}:{pid:04X})"
            raw_path = d.get("path", b"")
            p = raw_path.decode(errors="ignore") if isinstance(raw_path, (bytes, bytearray)) else str(raw_path)
            parts = p.lstrip("\\?").split("#")
            if len(parts) < 3:
                continue
            inst = "\\".join(parts[:3]).upper()
            # Skip ViGEmBus virtual Xbox 360 controller
            if "VID_045E&PID_028E" in inst and "XBOX 360 FOR WINDOWS" in pname.upper():
                continue
            found[inst] = pname
    except Exception:
        pass
    return [{"instance": k, "name": v} for k, v in found.items()]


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

    rc, out = _run_cli(["--cloak-state"])
    if rc == 0 and out:
        cloaking = "--cloak-on" in out.lower()

    rc2, out2 = _run_cli(["--app-list"])
    exe_lower = os.path.abspath(sys.executable).lower()
    if rc2 == 0 and out2:
        whitelisted = exe_lower in out2.lower()

    rc3, out3 = _run_cli(["--dev-list"])
    if rc3 == 0 and out3:
        hidden_instances = re.findall(r'--dev-hide\s+"([^"]+)"', out3)

    devices = _enumerate_physical_hid_instances()
    return {
        "installed": True,
        "cloaking": cloaking,
        "whitelisted": whitelisted,
        "devices": devices,
        "hidden_instances": hidden_instances,
    }


def _run_elevated_script(commands: list[str]) -> tuple[int, str]:
    """Run one or more commands in a single elevated PowerShell process (single UAC prompt)."""
    ps_body = "\n".join(commands)
    temp_ps = os.path.join(tempfile.gettempdir(), f"og_hidhide_{os.getpid()}.ps1")
    with open(temp_ps, "w", encoding="utf-8-sig") as f:
        f.write(ps_body + f"\nRemove-Item -LiteralPath '{temp_ps}' -ErrorAction SilentlyContinue\n")

    if _is_admin():
        p = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", temp_ps],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=15,
            creationflags=0x08000000,
        )
        return p.returncode, (p.stdout or p.stderr or b"").decode("utf-8", errors="replace").strip()

    res = ctypes.windll.shell32.ShellExecuteW(
        None, "runas", "powershell.exe", f'-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "{temp_ps}"', None, 0
    )
    if res > 32:
        time.sleep(1.2)
        return 0, "OK"
    return 1, f"Elevation cancelled or failed ({res})"


def enable_cloaking() -> dict[str, Any]:
    cli = find_hidhide_cli()
    if not cli:
        return {"ok": False, "error": "HidHide is not installed"}

    st = get_status()
    exe_path = os.path.abspath(sys.executable)
    args = ["--app-reg", exe_path]

    hidden_instances: list[str] = []
    for dev in st.get("devices", []):
        inst = dev.get("instance", "")
        if inst:
            args.extend(["--dev-hide", inst])
            hidden_instances.append(inst)

    args.extend(["--inv-off", "--cloak-on"])
    arg_str = " ".join(f'"{a}"' if " " in a else a for a in args)
    cmds = [f'& "{cli}" {arg_str}']
    for inst in hidden_instances:
        cmds.append(f'pnputil /restart-device "{inst}" | Out-Null')

    rc, msg = _run_elevated_script(cmds)
    if rc != 0:
        return {"ok": False, "error": msg}

    return {"ok": True, "hidden_any": bool(hidden_instances), "status": get_status()}


def disable_cloaking() -> dict[str, Any]:
    cli = find_hidhide_cli()
    if not cli:
        return {"ok": False, "error": "HidHide is not installed"}

    st = get_status()
    args = ["--cloak-off"]
    all_inst = list(dict.fromkeys([*st.get("hidden_instances", []), *(d.get("instance", "") for d in st.get("devices", []))]))
    for inst in all_inst:
        if inst:
            args.extend(["--dev-unhide", inst])

    arg_str = " ".join(f'"{a}"' if " " in a else a for a in args)
    cmds = [f'& "{cli}" {arg_str}']
    for inst in all_inst:
        if inst:
            cmds.append(f'pnputil /restart-device "{inst}" | Out-Null')

    rc, msg = _run_elevated_script(cmds)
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

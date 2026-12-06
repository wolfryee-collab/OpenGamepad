"""
Nefarius HidHide integration for OpenGamepad.
Prevents double-input in games (e.g. GTA IV, Elden Ring) by hiding the physical
gamepad from all apps except OpenGamepad while keeping the ViGEmBus virtual controller visible.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from typing import Any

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
        # Run elevated via PowerShell Start-Process -Verb RunAs -Wait
        arg_str = " ".join(f'"{a}"' if " " in a else a for a in args)
        res = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", cli, arg_str, None, 0
        )
        # ShellExecuteW returns > 32 on success
        return (0, "OK") if res > 32 else (1, f"Elevation cancelled or failed ({res})")

    p = subprocess.run(
        [cli, *args],
        capture_output=True,
        text=True,
        creationflags=0x08000000,  # CREATE_NO_WINDOW
    )
    return p.returncode, (p.stdout or p.stderr or "").strip()


def get_status() -> dict[str, Any]:
    cli = find_hidhide_cli()
    if not cli:
        return {
            "installed": False,
            "cloaking": False,
            "whitelisted": False,
            "devices": [],
        }

    cloaking = False
    whitelisted = False
    devices: list[dict] = []

    rc, out = _run_cli(["--cloak-state"])
    if rc == 0 and out:
        try:
            data = json.loads(out)
            cloaking = bool(data.get("cloak", False)) if isinstance(data, dict) else False
        except Exception:
            cloaking = "true" in out.lower()

    rc2, out2 = _run_cli(["--app-list"])
    exe_lower = os.path.abspath(sys.executable).lower()
    if rc2 == 0 and out2:
        whitelisted = exe_lower in out2.lower()

    rc3, out3 = _run_cli(["--dev-gaming"])
    if rc3 == 0 and out3:
        try:
            parsed = json.loads(out3)
            if isinstance(parsed, list):
                for item in parsed:
                    devices.append({
                        "name": item.get("friendlyName") or item.get("product") or "Controller",
                        "instance": item.get("deviceInstancePath") or "",
                        "hidden": bool(item.get("hidden", False)),
                    })
        except Exception:
            pass

    return {
        "installed": True,
        "cloaking": cloaking,
        "whitelisted": whitelisted,
        "devices": devices,
    }


def enable_cloaking() -> dict[str, Any]:
    cli = find_hidhide_cli()
    if not cli:
        return {"ok": False, "error": "HidHide is not installed"}

    st = get_status()
    exe_path = os.path.abspath(sys.executable)
    args = ["--app-reg", exe_path]

    # Hide physical controllers, skip ViGEm virtual Xbox 360 (VID_045E&PID_028E if virtual, or hide all non-ViGEm)
    hidden_any = False
    for dev in st.get("devices", []):
        inst = dev.get("instance", "")
        if not inst:
            continue
        # ViGEmBus Xbox 360 virtual device instances typically contain IG_ or VID_045E&PID_028E&...;
        # avoid hiding virtual ViGEm devices if identifiable by friendlyName
        fname = (dev.get("name") or "").lower()
        if "virtual" in fname or "vigem" in fname:
            continue
        args.extend(["--dev-hide", inst])
        hidden_any = True

    args.extend(["--inv-off", "--cloak-on"])
    rc, msg = _run_cli(args, elevate=True)
    if rc != 0:
        return {"ok": False, "error": msg}

    return {"ok": True, "hidden_any": hidden_any, "status": get_status()}


def disable_cloaking() -> dict[str, Any]:
    cli = find_hidhide_cli()
    if not cli:
        return {"ok": False, "error": "HidHide is not installed"}

    st = get_status()
    args = ["--cloak-off"]
    for dev in st.get("devices", []):
        inst = dev.get("instance", "")
        if inst:
            args.extend(["--dev-unhide", inst])

    rc, msg = _run_cli(args, elevate=True)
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

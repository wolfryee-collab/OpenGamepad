"""
OpenGamepad Auto-Updater: checks GitHub Releases and performs safe self-replacement on Windows.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import urllib.request
from typing import Any

APP_VERSION = "1.2.0"
GITHUB_REPO = "wolfryee-collab/OpenGamepad"
RELEASES_LATEST_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"


def _parse_ver(tag: str) -> tuple[int, ...]:
    clean = tag.strip().lstrip("vV")
    parts = []
    for p in clean.split("."):
        num = "".join(ch for ch in p if ch.isdigit())
        parts.append(int(num) if num else 0)
    return tuple(parts)


class AppUpdater:
    def __init__(self, on_exit_callback=None):
        self.on_exit_callback = on_exit_callback
        self._lock = threading.Lock()
        self.status: dict[str, Any] = {
            "state": "idle",  # idle | checking | downloading | restarting | error
            "progress": 0,
            "message": "",
        }
        self._cached_release: dict[str, Any] | None = None
        if getattr(sys, "frozen", False):
            stale_new = os.path.abspath(sys.executable) + ".new"
            if os.path.exists(stale_new):
                try:
                    os.remove(stale_new)
                except Exception:
                    pass

    def check_for_updates(self) -> dict[str, Any]:
        with self._lock:
            self.status = {"state": "checking", "progress": 0, "message": "Проверка обновлений..."}
        try:
            req = urllib.request.Request(
                RELEASES_LATEST_URL,
                headers={
                    "Accept": "application/vnd.github+json",
                    "User-Agent": f"OpenGamepad/{APP_VERSION}",
                },
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                rel = json.loads(resp.read().decode("utf-8"))

            latest_tag = rel.get("tag_name", f"v{APP_VERSION}")
            latest_ver = latest_tag.lstrip("vV")
            update_avail = _parse_ver(latest_ver) > _parse_ver(APP_VERSION)

            download_url = None
            asset_size = 0
            for asset in rel.get("assets", []):
                if asset.get("name", "").lower() == "opengamepad.exe":
                    download_url = asset.get("browser_download_url")
                    asset_size = int(asset.get("size", 0))
                    break

            info = {
                "current_version": APP_VERSION,
                "latest_version": latest_ver,
                "update_available": bool(update_avail and download_url),
                "release_url": rel.get("html_url", ""),
                "release_notes": rel.get("body", ""),
                "download_url": download_url,
                "asset_size": asset_size,
                "is_frozen": bool(getattr(sys, "frozen", False)),
            }
            self._cached_release = info
            with self._lock:
                self.status = {"state": "idle", "progress": 0, "message": ""}
            return info
        except Exception as exc:
            with self._lock:
                self.status = {"state": "error", "progress": 0, "message": str(exc)}
            return {
                "current_version": APP_VERSION,
                "latest_version": APP_VERSION,
                "update_available": False,
                "error": str(exc),
                "is_frozen": bool(getattr(sys, "frozen", False)),
            }

    def start_update(self) -> dict[str, Any]:
        if not getattr(sys, "frozen", False):
            return {
                "ok": False,
                "error": "Автообновление .exe доступно только в собранном OpenGamepad.exe. Для исходников используйте git pull.",
            }

        with self._lock:
            if self.status["state"] in ("downloading", "restarting"):
                return {"ok": True, "already_running": True}

        info = self._cached_release or self.check_for_updates()
        if not info.get("update_available") or not info.get("download_url"):
            return {"ok": False, "error": "Обновление не найдено"}

        threading.Thread(
            target=self._download_and_apply,
            args=(info["download_url"], info.get("asset_size", 0)),
            daemon=True,
        ).start()
        return {"ok": True}

    def _download_and_apply(self, url: str, expected_size: int):
        exe_path = os.path.abspath(sys.executable)
        new_path = exe_path + ".new"
        try:
            with self._lock:
                self.status = {"state": "downloading", "progress": 0, "message": "Скачивание обновления..."}

            req = urllib.request.Request(url, headers={"User-Agent": f"OpenGamepad/{APP_VERSION}"})
            with urllib.request.urlopen(req, timeout=120) as resp:
                total = int(resp.headers.get("Content-Length") or expected_size or 0)
                downloaded = 0
                with open(new_path, "wb") as f:
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        f.write(chunk)
                        downloaded += len(chunk)
                        if total > 0:
                            pct = min(99, int(downloaded * 100 / total))
                            with self._lock:
                                self.status = {
                                    "state": "downloading",
                                    "progress": pct,
                                    "message": f"Скачивание: {pct}%",
                                }

            # Validate PE executable header
            with open(new_path, "rb") as f:
                if f.read(2) != b"MZ":
                    raise RuntimeError("Скачанный файл повреждён (не является .exe)")

            with self._lock:
                self.status = {"state": "restarting", "progress": 100, "message": "Установка и перезапуск..."}

            pid = os.getpid()
            ppid = os.getppid()
            # Escape single quotes for PowerShell single-quoted strings
            ps_exe = exe_path.replace("'", "''")
            ps_new = new_path.replace("'", "''")
            ps_script = (
                "Get-ChildItem Env: | Where-Object { $_.Name -like '_MEI*' -or $_.Name -like '_PYI*' } | ForEach-Object { Remove-Item \"Env:$($_.Name)\" -ErrorAction SilentlyContinue };\n"
                "$env:PYINSTALLER_RESET_ENVIRONMENT = '1';\n"
                f"foreach ($id in @({pid}, {ppid})) {{\n"
                "  try { $pr = Get-Process -Id $id -ErrorAction SilentlyContinue; if ($pr) { $pr.WaitForExit(10000) | Out-Null } } catch {}\n"
                "}\n"
                "Start-Sleep -Milliseconds 500;\n"
                "$replaced = $false;\n"
                "for ($i = 0; $i -lt 30; $i++) {\n"
                "  try {\n"
                f"    Move-Item -LiteralPath '{ps_new}' -Destination '{ps_exe}' -Force -ErrorAction Stop;\n"
                "    $replaced = $true;\n"
                "    break;\n"
                "  } catch {\n"
                "    Start-Sleep -Milliseconds 300;\n"
                "  }\n"
                "}\n"
                "if ($replaced) {\n"
                f"  Start-Process -FilePath 'explorer.exe' -ArgumentList '\"{ps_exe}\"';\n"
                "}\n"
            )
            encoded = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
            clean_env = {
                k: v for k, v in os.environ.items()
                if not k.upper().startswith("_MEI") and not k.upper().startswith("_PYI")
            }
            clean_env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
            # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP (do NOT combine with DETACHED_PROCESS or PowerShell exits silently)
            creationflags = 0x08000000 | 0x00000200
            subprocess.Popen(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-WindowStyle",
                    "Hidden",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-EncodedCommand",
                    encoded,
                ],
                cwd=tempfile.gettempdir(),
                env=clean_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
                close_fds=True,
            )

            if self.on_exit_callback:
                self.on_exit_callback()
            os._exit(0)
        except Exception as exc:
            if os.path.exists(new_path):
                try:
                    os.remove(new_path)
                except Exception:
                    pass
            with self._lock:
                self.status = {"state": "error", "progress": 0, "message": str(exc)}

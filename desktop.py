"""
OpenGamepad Standalone Desktop Application (pywebview + pystray + local aiohttp bridge).
"""

from __future__ import annotations

import asyncio
import ctypes
import os
import socket
import sys
import threading

import pystray
import webview
from aiohttp import web
from PIL import Image

from engine import OpenGamepadEngine
from server import create_app
from updater import AppUpdater

RES_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))

MB_YESNOCANCEL = 0x00000003
MB_ICONQUESTION = 0x00000020
MB_TOPMOST = 0x00040000
IDYES = 6
IDNO = 7


def _find_free_port(preferred: int = 18765) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(("127.0.0.1", preferred)) != 0:
            return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _ask_close_or_tray(lang: str = "en") -> int:
    if lang == "ru":
        msg = (
            "Свернуть OpenGamepad в системный трей?\n\n"
            "• Да — свернуть в трей (драйвер и профиль продолжат работать)\n"
            "• Нет — полностью закрыть приложение\n"
            "• Отмена — вернуться в окно"
        )
    else:
        msg = (
            "Minimize OpenGamepad to the system tray?\n\n"
            "• Yes — minimize to tray (driver & profile keep running)\n"
            "• No — exit OpenGamepad completely\n"
            "• Cancel — stay in window"
        )
    return ctypes.windll.user32.MessageBoxW(
        0,
        msg,
        "OpenGamepad",
        MB_YESNOCANCEL | MB_ICONQUESTION | MB_TOPMOST,
    )


def main():
    port = _find_free_port(18765)
    engine = OpenGamepadEngine()
    ready = threading.Event()
    state = {"force_exit": False, "tray": None, "window": None}

    def _clean_shutdown():
        state["force_exit"] = True
        if state["tray"] is not None:
            try:
                state["tray"].stop()
            except Exception:
                pass
        engine.stop()

    updater = AppUpdater(on_exit_callback=_clean_shutdown)

    def _run_server():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        app = create_app(engine, updater=updater)
        runner = web.AppRunner(app)

        async def _start():
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", port)
            await site.start()
            ready.set()

        loop.run_until_complete(_start())
        try:
            loop.run_forever()
        finally:
            loop.run_until_complete(runner.cleanup())
            loop.close()

    threading.Thread(target=_run_server, name="OpenGamepadServer", daemon=True).start()
    ready.wait(timeout=10.0)

    url = f"http://127.0.0.1:{port}/"
    window = webview.create_window(
        "OpenGamepad — Gamepad Configurator & Tester",
        url,
        width=1320,
        height=860,
        min_size=(980, 680),
        background_color="#0b0e14",
    )
    state["window"] = window

    def _show_window(_icon=None, _item=None):
        window.show()
        try:
            window.restore()
        except Exception:
            pass

    def _toggle_virtual(_icon=None, _item=None):
        engine.set_virtual_enabled(not engine.virtual_enabled)

    def _quit_app(_icon=None, _item=None):
        state["force_exit"] = True
        if state["tray"] is not None:
            try:
                state["tray"].stop()
            except Exception:
                pass
        engine.stop()
        try:
            window.destroy()
        except Exception:
            pass

    icon_path = os.path.join(RES_DIR, "web", "icon.png")
    tray_img = Image.open(icon_path) if os.path.exists(icon_path) else Image.new("RGBA", (64, 64), (0, 229, 255, 255))
    tray = pystray.Icon(
        "OpenGamepad",
        tray_img,
        "OpenGamepad",
        menu=pystray.Menu(
            pystray.MenuItem(
                lambda _item: "Открыть OpenGamepad" if engine.settings.get("language") == "ru" else "Open OpenGamepad",
                _show_window,
                default=True,
            ),
            pystray.MenuItem(
                lambda _item: (
                    f"Виртуальный драйвер: {'ВКЛ' if engine.virtual_enabled else 'ВЫКЛ'}"
                    if engine.settings.get("language") == "ru"
                    else f"Virtual Driver: {'ON' if engine.virtual_enabled else 'OFF'}"
                ),
                _toggle_virtual,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                lambda _item: "Выход" if engine.settings.get("language") == "ru" else "Exit",
                _quit_app,
            ),
        ),
    )
    state["tray"] = tray
    threading.Thread(target=tray.run, name="OpenGamepadTray", daemon=True).start()

    def _on_closing():
        if state["force_exit"]:
            return True
        choice = _ask_close_or_tray(engine.settings.get("language", "en"))
        if choice == IDYES:
            window.hide()
            return False
        if choice == IDNO:
            state["force_exit"] = True
            try:
                tray.stop()
            except Exception:
                pass
            engine.stop()
            return True
        return False

    window.events.closing += _on_closing
    webview.start()
    try:
        tray.stop()
    except Exception:
        pass
    engine.stop()


if __name__ == "__main__":
    main()

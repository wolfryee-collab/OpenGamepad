"""
OpenGamepad Local Bridge & Web Server (HTTP + WebSocket).
Serves the OpenGamepad Web UI and streams live controller telemetry.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import webbrowser

from aiohttp import web

import hidhide
from engine import OpenGamepadEngine
from updater import AppUpdater, APP_VERSION

RES_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(RES_DIR, "web")
BROADCASTER_KEY = web.AppKey("broadcaster", asyncio.Task)


def create_app(engine: OpenGamepadEngine, updater: AppUpdater | None = None, on_show_window=None) -> web.Application:
    app = web.Application()
    updater = updater or AppUpdater(on_exit_callback=engine.stop)
    ws_clients: set[web.WebSocketResponse] = set()

    async def index(_req):
        return web.FileResponse(os.path.join(WEB_DIR, "index.html"))

    async def api_devices(_req):
        return web.json_response(engine.scan_devices())

    async def api_profiles(_req):
        return web.json_response({
            "active": engine.active_profile_name,
            "profiles": engine.list_profiles(),
            "current_config": engine.processor.profile,
        })

    async def api_select_profile(req):
        body = await req.json()
        name = body.get("name", "Default")
        cfg = engine.select_profile(name)
        return web.json_response({"active": engine.active_profile_name, "config": cfg})

    async def api_save_profile(req):
        body = await req.json()
        save = body.pop("_save", True)
        cfg = engine.apply_profile(body, save=bool(save))
        return web.json_response({"active": engine.active_profile_name, "config": cfg})

    async def api_delete_profile(req):
        name = req.match_info["name"]
        ok = engine.delete_profile(name)
        return web.json_response({"deleted": ok, "active": engine.active_profile_name})

    async def api_virtual_toggle(req):
        body = await req.json()
        enabled = bool(body.get("enabled", False))
        res = engine.set_virtual_enabled(enabled)
        return web.json_response(res)

    async def api_rumble(req):
        body = await req.json()
        left = float(body.get("left", 0.5))
        right = float(body.get("right", 0.5))
        duration = int(body.get("duration_ms", 400))
        ok = engine.test_rumble(left, right, duration)
        return web.json_response({"ok": ok})

    async def api_source(req):
        body = await req.json()
        engine.source_mode = str(body.get("source", "auto"))
        return web.json_response({"source": engine.source_mode})

    async def api_get_settings(_req):
        return web.json_response(engine.settings)

    async def api_save_settings(req):
        body = await req.json()
        if "language" in body and body["language"] in ("en", "ru"):
            engine.settings["language"] = body["language"]
        if "auto_virtual" in body:
            engine.settings["auto_virtual"] = bool(body["auto_virtual"])
        engine.save_settings()
        return web.json_response(engine.settings)

    async def api_update_check(_req):
        loop = asyncio.get_running_loop()
        info = await loop.run_in_executor(None, updater.check_for_updates)
        return web.json_response(info)

    async def api_update_apply(_req):
        return web.json_response(updater.start_update())

    async def api_update_status(_req):
        return web.json_response({**updater.status, "current_version": APP_VERSION})

    async def api_hidhide_status(_req):
        loop = asyncio.get_running_loop()
        return web.json_response(await loop.run_in_executor(None, hidhide.get_status))

    async def api_hidhide_enable(_req):
        loop = asyncio.get_running_loop()
        return web.json_response(await loop.run_in_executor(None, hidhide.enable_cloaking, engine))

    async def api_hidhide_disable(_req):
        loop = asyncio.get_running_loop()
        return web.json_response(await loop.run_in_executor(None, hidhide.disable_cloaking, engine))

    async def api_hidhide_install(_req):
        loop = asyncio.get_running_loop()
        return web.json_response(await loop.run_in_executor(None, hidhide.install_hidhide))

    async def api_window_show(_req):
        if on_show_window:
            on_show_window()
        return web.json_response({"ok": True})

    async def ws_handler(req):
        ws = web.WebSocketResponse()
        await ws.prepare(req)
        ws_clients.add(ws)
        try:
            async for msg in ws:
                if msg.type == web.WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                        if data.get("type") == "apply_profile":
                            engine.apply_profile(data["profile"], save=bool(data.get("save", False)))
                        elif data.get("type") == "rumble":
                            engine.test_rumble(
                                float(data.get("left", 0)),
                                float(data.get("right", 0)),
                                int(data.get("duration_ms", 300)),
                            )
                    except Exception:
                        pass
        finally:
            ws_clients.discard(ws)
        return ws

    async def telemetry_broadcaster(app_inst):
        try:
            while True:
                if ws_clients:
                    payload = json.dumps(engine.latest_telemetry)
                    dead = []
                    for ws in list(ws_clients):
                        try:
                            await ws.send_str(payload)
                        except Exception:
                            dead.append(ws)
                    for d in dead:
                        ws_clients.discard(d)
                await asyncio.sleep(1 / 60.0)
        except asyncio.CancelledError:
            pass

    async def on_startup(app_inst):
        engine.start()
        app_inst[BROADCASTER_KEY] = asyncio.create_task(telemetry_broadcaster(app_inst))

    async def on_cleanup(app_inst):
        task = app_inst.get(BROADCASTER_KEY)
        if task:
            task.cancel()
        for ws in list(ws_clients):
            try:
                await ws.close()
            except Exception:
                pass
        ws_clients.clear()
        engine.stop()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)

    app.router.add_get("/", index)
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/api/devices", api_devices)
    app.router.add_get("/api/profiles", api_profiles)
    app.router.add_post("/api/profile/select", api_select_profile)
    app.router.add_post("/api/profile/save", api_save_profile)
    app.router.add_delete("/api/profile/{name}", api_delete_profile)
    app.router.add_post("/api/virtual", api_virtual_toggle)
    app.router.add_post("/api/rumble", api_rumble)
    app.router.add_post("/api/source", api_source)
    app.router.add_get("/api/settings", api_get_settings)
    app.router.add_post("/api/settings", api_save_settings)
    app.router.add_get("/api/update/check", api_update_check)
    app.router.add_post("/api/update/apply", api_update_apply)
    app.router.add_get("/api/update/status", api_update_status)
    app.router.add_get("/api/hidhide/status", api_hidhide_status)
    app.router.add_post("/api/hidhide/enable", api_hidhide_enable)
    app.router.add_post("/api/hidhide/disable", api_hidhide_disable)
    app.router.add_post("/api/hidhide/install", api_hidhide_install)
    app.router.add_post("/api/window/show", api_window_show)
    app.router.add_static("/static", WEB_DIR)

    return app


def main():
    parser = argparse.ArgumentParser(description="OpenGamepad Bridge & Configurator")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    engine = OpenGamepadEngine()
    app = create_app(engine)

    url = f"http://{args.host}:{args.port}"
    print(f"OpenGamepad Bridge running at {url}")
    if not args.no_browser:
        webbrowser.open(url)

    web.run_app(app, host=args.host, port=args.port, print=None)


if __name__ == "__main__":
    main()

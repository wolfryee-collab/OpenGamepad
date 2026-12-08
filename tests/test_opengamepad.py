"""
Comprehensive automated test suite for OpenGamepad v1.2.0.
Covers DSP math, curves, XInput & DirectInput remapping, Turbo/Toggle, SDL2 background discovery,
ViGEmBus driver lifecycle, HidHide integration, profile deep-merging, single-instance mutex,
HTTP/WebSocket API endpoints, and frontend HTML/JS/i18n consistency.
"""

from __future__ import annotations

import asyncio
import ctypes
import json
import os
import re
import sys
import unittest

import aiohttp
from aiohttp import web

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import desktop
import dinput
import dsp
import engine as engine_mod
import hid_devices
import hidhide
import server
import updater
import vigem


def _raw(
    lx: int = 0,
    ly: int = 0,
    rx: int = 0,
    ry: int = 0,
    lt: int = 0,
    rt: int = 0,
    buttons: int = 0,
    raw_dinput_buttons: list[int] | None = None,
) -> dict:
    d = {
        "packet": 1,
        "lx": lx,
        "ly": ly,
        "rx": rx,
        "ry": ry,
        "lt": lt,
        "rt": rt,
        "buttons": buttons,
    }
    if raw_dinput_buttons is not None:
        d["raw_dinput_buttons"] = raw_dinput_buttons
    return d


class TestDSPPipeline(unittest.TestCase):
    def test_deep_merge_legacy_partial_profile(self):
        partial = {
            "name": "Legacy",
            "left_stick": {"deadzone_inner": 0.12},  # missing curve_type, custom_points, etc.
            "right_trigger": {"deadzone_outer": 0.25},  # missing deadzone_inner, digital_mode, etc.
            "button_remap": {"A": "B"},  # missing other 14 buttons
        }
        merged = dsp.deep_merge_profile(partial)
        self.assertEqual(merged["left_stick"]["deadzone_inner"], 0.12)
        self.assertEqual(merged["left_stick"]["curve_type"], "linear")
        self.assertEqual(len(merged["left_stick"]["custom_points"]), 5)
        self.assertEqual(merged["right_trigger"]["deadzone_outer"], 0.25)
        self.assertEqual(merged["right_trigger"]["deadzone_inner"], 0.04)
        self.assertEqual(merged["button_remap"]["A"], "B")
        self.assertEqual(merged["button_remap"]["Y"], "Y")

    def test_stick_deadzones_and_curves(self):
        cfg = dsp.default_stick_config()
        cfg["deadzone_inner"] = 0.10
        cfg["deadzone_outer"] = 0.90
        cfg["anti_deadzone"] = 0.05

        # Inside inner deadzone -> (0, 0)
        self.assertEqual(dsp.process_stick(0.05, 0.05, cfg), (0.0, 0.0))

        # Beyond outer deadzone -> magnitude 1.0
        ox, oy = dsp.process_stick(0.95, 0.0, cfg)
        self.assertAlmostEqual(ox, 1.0, places=4)
        self.assertAlmostEqual(oy, 0.0, places=4)

        # Just outside inner deadzone -> jumps to anti_deadzone
        ox2, _ = dsp.process_stick(0.101, 0.0, cfg)
        self.assertGreaterEqual(ox2, 0.05)

        # Axial deadzone zeros single axis within deadzone while keeping other axis active
        cfg_ax = dsp.default_stick_config()
        cfg_ax["deadzone_shape"] = "axial"
        cfg_ax["deadzone_inner"] = 0.15
        ax_x, ax_y = dsp.process_stick(0.08, 0.60, cfg_ax)
        self.assertEqual(ax_x, 0.0)
        self.assertGreater(ax_y, 0.4)

        # Test all 6 curve types produce monotonic [0..1] outputs
        for ctype in ("linear", "power", "instant", "precision", "s_curve", "custom"):
            c = dsp.default_stick_config()
            c["deadzone_inner"] = 0.0
            c["curve_type"] = ctype
            c["curve_exponent"] = 1.5
            c["custom_points"] = [[0.0, 0.0], [0.3, 0.15], [0.7, 0.85], [1.0, 1.0]]
            prev_val = -0.01
            for step in range(0, 11):
                vx, _ = dsp.process_stick(step / 10.0, 0.0, c)
                self.assertGreaterEqual(vx, prev_val - 1e-6, f"Non-monotonic {ctype}")
                prev_val = vx
            self.assertAlmostEqual(prev_val, 1.0, places=4)

    def test_stick_invert_smoothing_and_extreme_int16(self):
        p = dsp.default_profile()
        p["left_stick"]["deadzone_inner"] = 0.0
        p["left_stick"]["invert_x"] = True
        p["left_stick"]["invert_y"] = True
        p["left_stick"]["smoothing"] = 0.5

        proc = dsp.GamepadProcessor(p)
        # Verify -32768 extreme int16 clamps cleanly without overflow (single axis -> full 32767)
        out1 = proc.process(_raw(lx=-32768, ly=0), now=1.0)
        self.assertEqual(out1["lx"], 32767)
        self.assertEqual(out1["ly"], 0)

        # Smoothing blends toward 0 on next frame
        out2 = proc.process(_raw(lx=0, ly=0), now=1.01)
        self.assertAlmostEqual(out2["norm"]["out"]["lx"], 0.5, places=2)

        # Verify diagonal (-32768, 32767) projects onto unit circle (hypot == 1.0) in radial mode
        p["left_stick"]["smoothing"] = 0.0
        proc_rad = dsp.GamepadProcessor(p)
        out_diag = proc_rad.process(_raw(lx=-32768, ly=32767), now=2.0)
        self.assertAlmostEqual(
            (out_diag["norm"]["out"]["lx"] ** 2 + out_diag["norm"]["out"]["ly"] ** 2) ** 0.5,
            1.0,
            places=3,
        )

    def test_triggers_hair_digital_and_swaps(self):
        p = dsp.default_profile()
        p["left_trigger"]["deadzone_inner"] = 0.05
        p["left_trigger"]["deadzone_outer"] = 0.20  # Hair-trigger at 20%!
        p["right_trigger"]["digital_mode"] = True
        p["right_trigger"]["digital_threshold"] = 0.30
        p["swap_triggers"] = True
        p["swap_sticks"] = True
        p["swap_bumpers"] = True

        proc = dsp.GamepadProcessor(p)
        # Physical RT=60 (0.235) -> swapped into LT -> exceeds 0.20 hair-trigger -> LT out = 255!
        # Physical LT=50 (0.196) -> swapped into RT -> below 0.30 digital threshold -> RT out = 0!
        res = proc.process(
            _raw(
                lx=20000,
                rx=0,
                lt=50,
                rt=60,
                buttons=vigem.XUSB_BUTTON_MAP["LB"],
            ),
            now=1.0,
        )
        self.assertEqual(res["lt"], 255)
        self.assertEqual(res["rt"], 0)
        self.assertGreater(res["rx"], 15000)
        self.assertEqual(res["lx"], 0)
        self.assertEqual(res["buttons"], vigem.XUSB_BUTTON_MAP["RB"])

    def test_xinput_remap_toggle_and_turbo(self):
        p = dsp.default_profile()
        p["button_remap"]["X"] = "A"
        p["button_remap"]["A"] = "NONE"
        p["toggle_buttons"] = ["LS"]
        p["turbo_buttons"] = {"A": 10}  # 10 Hz -> 0.1s period (ON for [0..0.05), OFF for [0.05..0.10))

        proc = dsp.GamepadProcessor(p)
        a_bit = vigem.XUSB_BUTTON_MAP["A"]
        x_bit = vigem.XUSB_BUTTON_MAP["X"]
        ls_bit = vigem.XUSB_BUTTON_MAP["LS"]

        # Disabled A produces nothing
        self.assertEqual(proc.process(_raw(buttons=a_bit), now=0.01)["buttons"], 0)

        # Pressing physical X triggers virtual A with 10 Hz Turbo!
        self.assertEqual(proc.process(_raw(buttons=x_bit), now=0.01)["buttons"] & a_bit, a_bit)
        self.assertEqual(proc.process(_raw(buttons=x_bit), now=0.07)["buttons"] & a_bit, 0)

        # Toggle LS: press -> latch ON -> release -> stays ON -> press again -> latch OFF
        self.assertEqual(proc.process(_raw(buttons=ls_bit), now=1.0)["buttons"] & ls_bit, ls_bit)
        self.assertEqual(proc.process(_raw(buttons=0), now=1.1)["buttons"] & ls_bit, ls_bit)
        self.assertEqual(proc.process(_raw(buttons=ls_bit), now=1.2)["buttons"] & ls_bit, 0)
        self.assertEqual(proc.process(_raw(buttons=0), now=1.3)["buttons"] & ls_bit, 0)

    def test_directinput_remap_fallback_turbo_toggle_and_digital_triggers(self):
        p = dsp.default_profile()
        # Bind DI #0 -> Y, DI #6 -> LT, disable DI #2 -> NONE; leave DI #1 unmapped (should fallback to B!)
        p["dinput_remap"] = {"0": "Y", "2": "NONE", "6": "LT"}
        p["toggle_buttons"] = ["Y"]
        p["turbo_buttons"] = {"B": 20}
        p["swap_bumpers"] = True

        proc = dsp.GamepadProcessor(p)
        y_bit = vigem.XUSB_BUTTON_MAP["Y"]
        b_bit = vigem.XUSB_BUTTON_MAP["B"]
        rb_bit = vigem.XUSB_BUTTON_MAP["RB"]
        up_bit = vigem.XUSB_BUTTON_MAP["UP"]

        # Press DI #0 (mapped to Y with toggle), DI #2 (disabled), DI #4 (fallback LB -> swapped to RB),
        # DI #6 (mapped to LT -> 255), plus D-Pad UP hat bit
        r1 = proc.process(
            _raw(buttons=up_bit, raw_dinput_buttons=[0, 2, 4, 6]),
            now=0.01,
        )
        self.assertTrue(r1["buttons"] & y_bit)
        self.assertTrue(r1["buttons"] & rb_bit)
        self.assertTrue(r1["buttons"] & up_bit)
        self.assertFalse(r1["buttons"] & vigem.XUSB_BUTTON_MAP["X"])
        self.assertEqual(r1["lt"], 255)

        # Release all buttons: Y stays latched ON because of toggle_buttons!
        r2 = proc.process(_raw(buttons=0, raw_dinput_buttons=[]), now=0.02)
        self.assertEqual(r2["buttons"], y_bit)
        self.assertEqual(r2["lt"], 0)

        # Fallback DI #1 -> B with 20 Hz Turbo oscillates ON at t=0.01 and OFF at t=0.035
        r_on = proc.process(_raw(buttons=0, raw_dinput_buttons=[1]), now=0.01)
        r_off = proc.process(_raw(buttons=0, raw_dinput_buttons=[1]), now=0.035)
        self.assertTrue(r_on["buttons"] & b_bit)
        self.assertFalse(r_off["buttons"] & b_bit)


class TestDriversAndHardware(unittest.TestCase):
    def test_dinput_manager_headless_init(self):
        mgr = dinput.DirectInputManager()
        self.assertTrue(mgr.ensure_init())
        devs = mgr.list_devices()
        self.assertIsInstance(devs, list)
        for d in devs:
            self.assertIn("index", d)
            self.assertIn("name", d)
            self.assertIn("is_virtual_vigem", d)

    def test_hid_virtual_vigem_filter(self):
        self.assertTrue(hid_devices.is_virtual_vigem_hid(0x045E, 0x028E, "01"))
        self.assertTrue(hid_devices.is_virtual_vigem_hid(0x045E, 0x028E, "2"))
        self.assertFalse(hid_devices.is_virtual_vigem_hid(0x045E, 0x028E, "0891432"))
        self.assertFalse(hid_devices.is_virtual_vigem_hid(0x2DC8, 0x310A, "01"))

    def test_vigem_virtual_controller_lifecycle(self):
        vpad = vigem.VirtualX360Gamepad()
        try:
            vpad.update(vigem.XUSB_BUTTON_MAP["A"], 120, 240, 1000, -1000, 0, 0)
            vpad.reset()
        finally:
            vpad.close()

    def test_hidhide_status_excludes_virtual_x360(self):
        st = hidhide.get_status()
        self.assertIn("installed", st)
        self.assertIn("cloaking", st)
        for d in st.get("devices", []):
            # Physical discovery must not treat ViGEmBus virtual pad as physical
            self.assertNotEqual(d.get("name"), "Controller (XBOX 360 For Windows)")

    def test_updater_version_and_mutex(self):
        self.assertEqual(updater.APP_VERSION, "1.2.0")
        self.assertGreater(updater._parse_ver("v1.2.0"), updater._parse_ver("1.1.2"))
        self.assertGreater(updater._parse_ver("1.10.0"), updater._parse_ver("1.2.0"))

        test_mutex_name = "Local\\OpenGamepad_UnitTest_Mutex_120"
        h1 = ctypes.windll.kernel32.CreateMutexW(None, False, test_mutex_name)
        self.assertNotEqual(h1, 0)
        try:
            h2 = ctypes.windll.kernel32.CreateMutexW(None, False, test_mutex_name)
            err = ctypes.windll.kernel32.GetLastError()
            self.assertEqual(err, desktop.ERROR_ALREADY_EXISTS)
            if h2:
                ctypes.windll.kernel32.CloseHandle(h2)
        finally:
            ctypes.windll.kernel32.CloseHandle(h1)


class TestFrontendIntegrity(unittest.TestCase):
    def test_html_i18n_and_dom_ids(self):
        web_dir = os.path.join(ROOT_DIR, "web")
        with open(os.path.join(web_dir, "index.html"), "r", encoding="utf-8") as f:
            html = f.read()
        with open(os.path.join(web_dir, "i18n.js"), "r", encoding="utf-8") as f:
            i18n_js = f.read()
        with open(os.path.join(web_dir, "app.js"), "r", encoding="utf-8") as f:
            app_js = f.read()

        # Verify version badge in index.html matches updater.APP_VERSION
        self.assertIn(f"v{updater.APP_VERSION}", html)

        # Extract en and ru blocks from i18n.js
        en_part = i18n_js.split("en: {")[1].split("ru: {")[0]
        ru_part = i18n_js.split("ru: {")[1].split("};")[0]
        en_keys = set(re.findall(r"^\s*([a-zA-Z0-9_]+)\s*:", en_part, re.MULTILINE))
        ru_keys = set(re.findall(r"^\s*([a-zA-Z0-9_]+)\s*:", ru_part, re.MULTILINE))
        self.assertEqual(en_keys, ru_keys, f"EN/RU key mismatch: {en_keys ^ ru_keys}")

        # Verify every data-i18n* attribute in index.html exists in i18n.js
        html_i18n_keys = set(re.findall(r'data-i18n(?:-ph|-title)?="([^"]+)"', html))
        missing_html_keys = html_i18n_keys - en_keys
        self.assertFalse(missing_html_keys, f"Missing i18n keys in index.html: {missing_html_keys}")

        # Verify every t("key") call in app.js exists in i18n.js
        js_t_keys = set(re.findall(r'\bt\("([a-zA-Z0-9_]+)"\)', app_js))
        missing_js_keys = js_t_keys - en_keys
        self.assertFalse(missing_js_keys, f"Missing i18n keys in app.js: {missing_js_keys}")

        # Verify every static $("id") lookup in app.js exists in index.html (excluding dynamic bcard-LT/RT)
        html_ids = set(re.findall(r'\bid="([^"]+)"', html))
        dynamic_ids = {"bcard-LT", "bcard-RT"}
        js_ids = set(re.findall(r'\$\("([a-zA-Z0-9_-]+)"\)', app_js)) - dynamic_ids
        missing_dom_ids = js_ids - html_ids
        self.assertFalse(missing_dom_ids, f"DOM IDs referenced in app.js but missing in index.html: {missing_dom_ids}")


class TestServerIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_http_and_websocket_endpoints(self):
        eng = engine_mod.OpenGamepadEngine()
        # Avoid toggling live system ViGEmBus during server API test (already tested in TestDriversAndHardware)
        orig_auto = eng.settings.get("auto_virtual", True)
        orig_lang = eng.settings.get("language", "en")
        orig_prof = eng.settings.get("last_profile", "Default")
        eng.settings["auto_virtual"] = False

        app = server.create_app(eng)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        temp_prof_name = "_UnitTestProfile120"

        try:
            async with aiohttp.ClientSession() as sess:
                # Static & index
                async with sess.get(f"{base}/") as r:
                    self.assertEqual(r.status, 200)
                    txt = await r.text()
                    self.assertIn("OpenGamepad", txt)

                for asset in ("app.js", "style.css", "i18n.js"):
                    async with sess.get(f"{base}/static/{asset}") as r:
                        self.assertEqual(r.status, 200)

                # Devices & source mode sync
                async with sess.post(f"{base}/api/source", json={"source": "xinput:0"}) as r:
                    self.assertEqual((await r.json())["source"], "xinput:0")
                async with sess.get(f"{base}/api/devices") as r:
                    d = await r.json()
                    self.assertEqual(d["source_mode"], "xinput:0")
                await sess.post(f"{base}/api/source", json={"source": "auto"})

                # Profile CRUD
                p_data = dsp.default_profile(temp_prof_name)
                p_data["left_stick"]["deadzone_inner"] = 0.14
                async with sess.post(f"{base}/api/profile/save", json={**p_data, "_save": True}) as r:
                    saved = await r.json()
                    self.assertEqual(saved["active"], temp_prof_name)
                    self.assertEqual(saved["config"]["left_stick"]["deadzone_inner"], 0.14)

                # Cannot delete Default
                async with sess.delete(f"{base}/api/profile/Default") as r:
                    self.assertFalse((await r.json())["deleted"])

                # Delete temporary profile
                async with sess.delete(f"{base}/api/profile/{temp_prof_name}") as r:
                    self.assertTrue((await r.json())["deleted"])

                # HidHide, Update status & Window show endpoints
                async with sess.get(f"{base}/api/hidhide/status") as r:
                    self.assertEqual(r.status, 200)
                    self.assertIn("installed", await r.json())

                async with sess.get(f"{base}/api/update/status") as r:
                    st = await r.json()
                    self.assertEqual(st["current_version"], "1.2.0")

                async with sess.post(f"{base}/api/window/show", json={}) as r:
                    self.assertTrue((await r.json())["ok"])

                # WebSocket telemetry + live apply_profile
                async with sess.ws_connect(f"{base}/ws") as ws:
                    msg = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                    self.assertIn("connected", msg)
                    self.assertIn("raw", msg)
                    self.assertIn("out", msg)

                    live_p = copy_prof = dsp.default_profile("Default")
                    copy_prof["polling_rate_hz"] = 500
                    await ws.send_json({"type": "apply_profile", "profile": live_p, "save": False})
                    await asyncio.sleep(0.08)
                    self.assertEqual(eng.processor.profile["polling_rate_hz"], 500)
        finally:
            eng.settings["auto_virtual"] = orig_auto
            eng.settings["language"] = orig_lang
            eng.settings["last_profile"] = orig_prof
            eng.select_profile(orig_prof)
            eng.save_settings()
            await runner.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=2)

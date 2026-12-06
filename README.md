# OpenGamepad

**OpenGamepad** is an open-source gamepad configurator, live tester, and virtual Xbox 360 driver for Windows (inspired by [OpenMouse](https://github.com/OpenMouse-Project)).

Configure analog sticks, interactive response curves, deadzones, Hair-Triggers, button remapping, Turbo (Rapid-Fire), stick circularity accuracy, rumble motors, and battery telemetry — in a standalone desktop app with system tray support and auto-updates.

---

## Features

- **Virtual Xbox 360 Driver (ViGEmBus)** — system-wide driver replacement for games with automatic startup and per-device profile binding (`VID:PID` / XInput slot).
- **Sticks & Interactive Response Curves**:
  - Inner/outer deadzones (radial or axial) and anti-deadzone
  - Presets: `Linear`, `Power`, `Precision`, `Instant`, `S-Curve`, and `Custom`
  - **Interactive Curve Graph**: drag fixation points or the curve directly, click to add points, right-click to remove, with bidirectional slider sync
  - Per-axis X/Y sensitivity, smoothing (jitter filter), invert X/Y, and stick swap
- **Triggers & Bumpers**:
  - Start deadzone and **Hair-Trigger** (instant 100% pull at low threshold)
  - Digital mode, curve exponent, LT/RT & LB/RB swap
- **Buttons**: full remapping, disable, **Turbo (Rapid-Fire)**, and **Toggle** latch mode
- **Tester & Diagnostics**:
  - Live SVG controller visualizer (raw vs processed input)
  - Stick circularity & error test (`Circularity Error %`)
  - Battery monitoring (XInput + Sony DualSense / DualShock 4 HID)
  - Left/Right rumble motor tester, polling rate (125–1000 Hz) & jitter monitor
- **Bilingual UI (English / Russian)** — defaults to English, switchable in Settings (persisted in `settings.json`).
- **System Tray & Auto-Updater** — minimize to tray on close and update in one click from GitHub Releases.

## Requirements

- Windows 10 / 11 (x64)
- **[Nefarius ViGEmBus](https://github.com/nefarius/ViGEmBus/releases)** driver (required for virtual controller emulation in games)
- **[Nefarius HidHide](https://github.com/nefarius/HidHide/releases)** driver *(optional, installable from inside the app)* — hides the physical gamepad from games like GTA IV so only the virtual ViGEmBus controller is registered (prevents double input)
- Python 3.11+ (if running from source)

## Download

Grab the latest standalone `OpenGamepad.exe` from **[Releases](https://github.com/wolfryee-collab/OpenGamepad/releases/latest)**.

## Run from Source

```bash
git clone https://github.com/wolfryee-collab/OpenGamepad.git
cd OpenGamepad
pip install -r requirements.txt
python desktop.py
```

Or run the web server only:
```bash
python server.py
```

## Build `.exe`

```bash
python -m PyInstaller --noconfirm --onefile --windowed --name OpenGamepad --icon assets/opengamepad.ico --add-data "web;web" --add-binary "bin/ViGEmClient.dll;bin" --hidden-import aiohttp --hidden-import hid desktop.py
```

---

## Русская версия (кратко)

**OpenGamepad** — открытый конфигуратор, тестер и виртуальный драйвер для геймпадов под Windows.
- Поддерживает настройку стиков, интерактивное перетягивание кривой отклика, Hair-Trigger, ремап кнопок, Турбо, тест круговости стиков, вибрацию, мониторинг заряда, сворачивание в трей и автообновление.
- Язык интерфейса (English / Русский) переключается во вкладке **Profiles & Driver** и сохраняется в `settings.json`.

## License

MIT License — see [LICENSE](LICENSE).

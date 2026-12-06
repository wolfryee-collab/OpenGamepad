# OpenGamepad

**OpenGamepad** — открытый конфигуратор, тестер и виртуальный драйвер для геймпадов под Windows (вдохновлённый проектом [OpenMouse](https://github.com/OpenMouse-Project)).

Позволяет гибко настраивать стики, кривые отклика, мёртвые зоны, триггеры (включая **Hair-Trigger**), переназначать кнопки, включать **Turbo / Rapid-Fire**, проверять точность стиков, вибрацию и заряд батареи — как в отдельном десктопном приложении, так и через локальный веб-интерфейс.

## Возможности

- **Виртуальный драйвер Xbox 360 (ViGEmBus)** — работает во всех играх с автоматическим запуском и привязкой профиля к конкретному геймпаду (`VID:PID` / слот).
- **Стики и кривые отклика**:
  - Внутренняя и внешняя мёртвая зона (радиальная / осевая), анти-мёртвая зона
  - Кривые: `Linear`, `Power`, `Precision`, `Instant`, `S-Curve`, а также своя 5-точечная кривая
  - Чувствительность по X / Y, сглаживание дрожания, инверсия, обмен стиков
- **Триггеры и бамперы**:
  - Мёртвая зона начала и **Hair-Trigger** (мгновенное срабатывание на 100% при лёгком нажатии)
  - Цифровой режим, экспонента кривой, обмен LT/RT и LB/RB
- **Кнопки**: переназначение, отключение, **Турбо (Rapid-Fire)** и **Залипание (Toggle)**
- **Тестер и диагностика**:
  - Живой SVG-визуализатор (сырой ввод vs обработанный)
  - Тест круговости и ошибки стиков (`Circularity Error %`)
  - Мониторинг заряда батареи (XInput + Sony DualSense / DualShock 4 HID)
  - Тест вибромоторов, частота опроса (125–1000 Hz) и jitter
- **Системный трей**: сворачивание в трей при закрытии окна с сохранением работы виртуального драйвера.

## Требования

- Windows 10 / 11 (x64)
- Драйвер **[Nefarius ViGEmBus](https://github.com/nefarius/ViGEmBus/releases)**
- Python 3.11+ (для запуска из исходников)

## Быстрый старт (из исходников)

```bash
git clone https://github.com/wolfryee-collab/OpenGamepad.git
cd OpenGamepad
pip install -r requirements.txt
python desktop.py
```

Для запуска только веб-версии (в браузере):
```bash
python server.py
```

## Сборка `.exe`

```bash
python -m PyInstaller --noconfirm --onefile --windowed --name OpenGamepad --icon assets/opengamepad.ico --add-data "web;web" --add-binary "bin/ViGEmClient.dll;bin" --hidden-import aiohttp --hidden-import hid desktop.py
```

Готовый файл появится в `dist/OpenGamepad.exe`.

## Лицензия

MIT License — см. [LICENSE](LICENSE).

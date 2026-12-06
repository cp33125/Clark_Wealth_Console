"""Settings for Clark Wealth Console, read from config.json next to the app.

config.json holds secrets (Telegram bot token, tablet password), so it is
kept out of git. Copy config.example.json to config.json and fill it in.
Environment variables CWC_TELEGRAM_BOT_TOKEN and CWC_TELEGRAM_CHAT_ID, if
set, override the file. CWC_CONFIG points to a different config file.
"""

import json
import logging
import os
import sys

log = logging.getLogger(__name__)

DEFAULTS = {
    "telegram": {
        "bot_token": "",
        "chat_id": "",
    },
    "tablet": {
        "backend": "fully",          # "fully" (Fully Kiosk Browser) or "adb"
        "host": "",                  # tablet's IP on your Wi-Fi; empty = no tablet
        "fully_port": 2323,
        "fully_password": "",
        "adb_port": 5555,
        "adb_path": "adb",
        "start_url": "",             # page /reload opens with the adb backend
        "watchdog_interval_seconds": 60,
        "low_battery_percent": 20,
    },
}


def app_dir():
    """Folder of the .exe when built with PyInstaller, else of this script."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def config_path():
    return os.environ.get("CWC_CONFIG") or os.path.join(app_dir(), "config.json")


def load_config(path=None):
    path = path or config_path()
    cfg = {section: dict(values) for section, values in DEFAULTS.items()}

    if os.path.exists(path):
        try:
            # utf-8-sig: Windows Notepad may save the file with a BOM.
            with open(path, encoding="utf-8-sig") as f:
                data = json.load(f)
        except (OSError, ValueError) as exc:
            log.error("Could not read %s: %s", path, exc)
            data = {}
        for section, values in data.items():
            if section in cfg and isinstance(values, dict):
                cfg[section].update(values)
    else:
        log.warning("No config file at %s (copy config.example.json to config.json)", path)

    tg = cfg["telegram"]
    tg["bot_token"] = os.environ.get("CWC_TELEGRAM_BOT_TOKEN", tg["bot_token"])
    tg["chat_id"] = os.environ.get("CWC_TELEGRAM_CHAT_ID", tg["chat_id"])
    tg["bot_token"] = str(tg["bot_token"] or "").strip()
    tg["chat_id"] = str(tg["chat_id"] or "").strip()
    return cfg

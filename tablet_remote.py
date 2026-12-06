"""Remote management for the wall-mounted Samsung tablet.

The console (running on the PC) talks to the tablet over the home Wi-Fi and
listens for commands from you on Telegram, so you can manage the tablet from
anywhere without opening ports on your router.

Tablet backends:
  * FullyKioskTablet - Fully Kiosk Browser's Remote Admin REST API (recommended)
  * AdbTablet        - Android Debug Bridge over Wi-Fi (free; needs adb on the PC)

TelegramRemote:
  * answers commands such as /tablet, /wake, /sleep, /brightness 40,
    /screenshot, /reload, /sell 3100 (see HELP below) - only from your chat ID
  * a watchdog that messages you when the tablet goes offline, comes back,
    is unplugged from its charger or runs low on battery
"""

import logging
import re
import shlex
import subprocess
import threading
import time

import requests

log = logging.getLogger(__name__)


class TabletError(Exception):
    """The tablet could not be reached or refused a command."""


class NotSupported(TabletError):
    """The selected backend cannot do this."""


# --------------------------------------------------------------------------
# Fully Kiosk Browser backend
# --------------------------------------------------------------------------
class FullyKioskTablet:
    """Fully Kiosk Browser Remote Admin REST API: http://<tablet-ip>:2323/?cmd=..."""

    name = "Fully Kiosk"

    def __init__(self, host, port=2323, password="", timeout=10):
        self.host = host
        self.base_url = f"http://{host}:{port}/"
        self.password = password
        self.timeout = timeout

    def _request(self, cmd, **params):
        query = {"cmd": cmd, "password": self.password, "type": "json"}
        query.update({k: str(v) for k, v in params.items() if v is not None})
        try:
            resp = requests.get(self.base_url, params=query, timeout=self.timeout)
        except requests.RequestException as exc:
            # Never include str(exc): it contains the URL, password and all.
            raise TabletError(
                f"can't reach the tablet at {self.host} ({exc.__class__.__name__})"
            ) from None
        if resp.status_code != 200:
            raise TabletError(f"tablet answered HTTP {resp.status_code}")

        ctype = resp.headers.get("Content-Type", "")
        if ctype.startswith("image/") or ctype.startswith("application/octet-stream"):
            return resp.content
        try:
            data = resp.json()
        except ValueError:
            raise TabletError(
                "unexpected reply from Fully Kiosk - check the Remote Admin password"
            ) from None
        if isinstance(data, dict) and str(data.get("status", "")).lower() == "error":
            text = data.get("statustext") or data.get("statusText") or "command refused"
            raise TabletError(f"Fully Kiosk: {text}")
        return data

    def status(self):
        info = self._request("deviceInfo")
        if not isinstance(info, dict):
            raise TabletError("Fully Kiosk sent no device info")
        brightness = info.get("screenBrightness")
        screen_on = info.get("isScreenOn", info.get("screenOn"))
        return {
            "battery": _int_or_none(info.get("batteryLevel")),
            "plugged": info.get("plugged", info.get("isPlugged")),
            "screen_on": screen_on,
            "brightness": _to_percent(brightness),
            "url": info.get("currentPage") or info.get("startUrl"),
            "ip": info.get("ip4") or self.host,
            "model": info.get("deviceModel") or info.get("deviceName"),
            "app": f"Fully Kiosk {info.get('appVersionName', '')}".strip(),
        }

    def screen_on(self):
        self._request("screenOn")

    def screen_off(self):
        self._request("screenOff")

    def set_brightness(self, percent):
        self._request("setStringSetting", key="screenBrightness",
                      value=round(percent * 255 / 100))

    def reload(self):
        self._request("loadStartUrl")

    def open_url(self, url):
        self._request("loadUrl", url=url)

    def screenshot(self):
        data = self._request("getScreenshot")
        if not isinstance(data, bytes):
            raise TabletError(
                "no screenshot returned - screenshots need Fully Kiosk PLUS and "
                "'Screenshot' allowed under Remote Administration"
            )
        return data

    def set_volume(self, percent):
        self._request("setAudioVolume", level=percent, stream=3)  # 3 = media

    def say(self, text):
        self._request("textToSpeech", text=text)

    def restart_app(self):
        self._request("restartApp")

    def reboot(self):
        self._request("rebootDevice")  # Fully only allows this on rooted tablets


# --------------------------------------------------------------------------
# ADB-over-Wi-Fi backend
# --------------------------------------------------------------------------
class AdbTablet:
    """Android Debug Bridge over Wi-Fi. Needs Android platform-tools on the PC."""

    name = "ADB"

    def __init__(self, host, port=5555, adb_path="adb", start_url="", timeout=20):
        self.host = host
        self.serial = f"{host}:{port}"
        self.adb_path = adb_path or "adb"
        self.start_url = start_url
        self.timeout = timeout
        self._lock = threading.Lock()  # the bot and the watchdog share adb

    def _run(self, args, binary=False, check=True):
        try:
            proc = subprocess.run(
                [self.adb_path, *args],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=self.timeout,
                # The .exe is built with --noconsole: don't flash a cmd window.
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except FileNotFoundError:
            raise TabletError(
                f"adb not found ('{self.adb_path}') - install Android platform-tools "
                "or set tablet.adb_path in config.json"
            ) from None
        except subprocess.TimeoutExpired:
            raise TabletError("adb timed out - is the tablet on Wi-Fi?") from None
        out = proc.stdout if binary else proc.stdout.decode("utf-8", "replace")
        if check and proc.returncode != 0:
            err = proc.stderr.decode("utf-8", "replace").strip()
            if not err and not binary:
                err = out.strip()
            raise TabletError((err.splitlines() or ["adb failed"])[-1])
        return out

    def _connect(self):
        out = self._run(["connect", self.serial], check=False).strip()
        if not re.match(r"(already )?connected to", out):
            raise TabletError(
                f"adb can't connect to {self.serial} ({out or 'no answer'}). "
                "ADB over Wi-Fi switches off when the tablet restarts - "
                "re-enable it (see TABLET_REMOTE.md)"
            )

    def _adb(self, *args, binary=False):
        with self._lock:
            self._connect()
            return self._run(["-s", self.serial, *args], binary=binary)

    def _shell(self, command):
        return self._adb("shell", command)

    def status(self):
        out = self._shell(
            "dumpsys battery; echo @@; dumpsys power | grep -m1 mWakefulness=; echo @@; "
            "settings get system screen_brightness; echo @@; getprop ro.product.model"
        )
        battery_txt, power_txt, bright_txt, model_txt = (out.split("@@") + [""] * 4)[:4]
        level = re.search(r"^\s*level:\s*(\d+)", battery_txt, re.M)
        plugged = any(
            re.search(rf"^\s*{src} powered:\s*true", battery_txt, re.M)
            for src in ("AC", "USB", "Wireless", "Dock")
        )
        wake = re.search(r"mWakefulness=(\w+)", power_txt)
        return {
            "battery": int(level.group(1)) if level else None,
            "plugged": plugged if level else None,
            "screen_on": (wake.group(1) == "Awake") if wake else None,
            "brightness": _to_percent(bright_txt.strip()),
            "url": None,
            "ip": self.host,
            "model": model_txt.strip() or None,
            "app": "ADB",
        }

    def screen_on(self):
        self._shell("input keyevent KEYCODE_WAKEUP")

    def screen_off(self):
        self._shell("input keyevent KEYCODE_SLEEP")

    def set_brightness(self, percent):
        value = max(1, round(percent * 255 / 100))
        # Auto-brightness would immediately override a manual value.
        self._shell(f"settings put system screen_brightness_mode 0; "
                    f"settings put system screen_brightness {value}")

    def reload(self):
        if not self.start_url:
            raise NotSupported("set tablet.start_url in config.json so /reload knows what to open")
        self.open_url(self.start_url)

    def open_url(self, url):
        self._shell("am start -a android.intent.action.VIEW -d " + shlex.quote(url))

    def screenshot(self):
        data = self._adb("exec-out", "screencap -p", binary=True)
        if not data.startswith(b"\x89PNG"):
            raise TabletError("the tablet did not return a screenshot")
        return data

    def set_volume(self, percent):
        out = self._shell("cmd media_session volume --stream 3 --get")
        top = re.search(r"\[\d+\.\.(\d+)\]", out)
        steps = int(top.group(1)) if top else 15
        self._shell(f"cmd media_session volume --stream 3 --set {round(percent * steps / 100)}")

    def say(self, text):
        raise NotSupported("text-to-speech needs the Fully Kiosk backend")

    def restart_app(self):
        raise NotSupported("restarting the kiosk app needs the Fully Kiosk backend")

    def reboot(self):
        self._adb("reboot")


def make_tablet(tablet_cfg):
    """Build the tablet backend from the "tablet" section of config.json."""
    host = str(tablet_cfg.get("host") or "").strip()
    if not host:
        return None
    backend = str(tablet_cfg.get("backend") or "fully").strip().lower()
    if backend == "fully":
        return FullyKioskTablet(host, int(tablet_cfg.get("fully_port") or 2323),
                                str(tablet_cfg.get("fully_password") or ""))
    if backend == "adb":
        return AdbTablet(host, int(tablet_cfg.get("adb_port") or 5555),
                         str(tablet_cfg.get("adb_path") or "adb"),
                         str(tablet_cfg.get("start_url") or ""))
    raise ValueError(f"unknown tablet backend {backend!r} - use 'fully' or 'adb'")


# --------------------------------------------------------------------------
# Formatting helpers
# --------------------------------------------------------------------------
def _int_or_none(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _to_percent(value_0_255):
    n = _int_or_none(value_0_255)
    return None if n is None else max(0, min(100, round(n * 100 / 255)))


def short_status(st):
    """One line for the console window, e.g. 'Tablet: online - 87% charging - screen on'."""
    if st is None:
        return "Tablet: OFFLINE"
    parts = ["Tablet: online"]
    if st.get("battery") is not None:
        charge = "charging" if st.get("plugged") else "ON BATTERY" if st.get("plugged") is False else ""
        parts.append(f"{st['battery']}% {charge}".strip())
    if st.get("screen_on") is not None:
        parts.append("screen on" if st["screen_on"] else "screen off")
    return " - ".join(parts)


def long_status(st, backend_name):
    lines = [f"📱 Tablet ({backend_name}): online"]
    if st.get("model"):
        lines.append(f"Model: {st['model']}")
    if st.get("screen_on") is not None:
        screen = "on" if st["screen_on"] else "off"
        if st.get("brightness") is not None:
            screen += f", brightness {st['brightness']}%"
        lines.append(f"Screen: {screen}")
    if st.get("battery") is not None:
        power = {True: "⚡ charging", False: "🔋 on battery"}.get(st.get("plugged"), "")
        lines.append(f"Battery: {st['battery']}% {power}".rstrip())
    if st.get("url"):
        lines.append(f"Page: {st['url']}")
    if st.get("ip"):
        lines.append(f"IP: {st['ip']}")
    return "\n".join(lines)


def _parse_percent(arg):
    try:
        n = int(float(arg.strip().rstrip("%")))
    except ValueError:
        n = -1
    if not 0 <= n <= 100:
        raise ValueError("give a number from 0 to 100, e.g. /brightness 40")
    return n


def _parse_price(arg):
    try:
        price = float(arg.replace("$", "").replace(",", "").strip())
    except ValueError:
        price = 0
    if price <= 0:
        raise ValueError("give a price, e.g. /sell 3100")
    return price


def _parse_on_off(arg, usage):
    value = arg.strip().lower()
    if value in ("on", "1", "yes", "true"):
        return True
    if value in ("off", "0", "no", "false"):
        return False
    raise ValueError(f"use {usage} on or {usage} off")


HELP = """Clark Wealth Console remote

Console
/status - price, alert settings and tablet
/sell 3100 - set the SELL alert price
/buy 2900 - set the BUY alert price
/sellalerts on|off - SELL alerts on or off
/buyalerts on|off - BUY alerts on or off

Tablet
/tablet - battery, screen, page
/wake - turn the screen on
/sleep - turn the screen off
/brightness 0-100 - screen brightness
/reload - reload the start page
/open <url> - show a web page
/screenshot - photo of the screen
/volume 0-100 - media volume
/say <text> - speak through the tablet
/restartapp - restart the kiosk app
/reboot confirm - restart the tablet"""


# --------------------------------------------------------------------------
# Telegram remote control + tablet watchdog
# --------------------------------------------------------------------------
class TelegramRemote:
    OFFLINE_AFTER_FAILURES = 3

    def __init__(self, token, chat_id, tablet=None, console=None,
                 watchdog_interval=60, low_battery=20, on_tablet_status=None):
        """
        console: object with status_text(), set_sell_price(float),
                 set_buy_price(float), set_alerts("sell"|"buy", bool); or None.
        on_tablet_status: called with the latest status dict (None = offline)
                 from the watchdog thread, e.g. to update the console window.
        """
        self.token = token
        self.chat_id = str(chat_id or "").strip()
        self.tablet = tablet
        self.console = console
        self.watchdog_interval = max(15, int(watchdog_interval or 60))
        self.low_battery = int(low_battery or 0)
        self.on_tablet_status = on_tablet_status
        self._offset = None
        # watchdog state
        self._failures = 0
        self._online = None  # None = not known yet
        self._warned_unplugged = False
        self._warned_low = False
        self._commands = {
            "start": self._cmd_help,
            "help": self._cmd_help,
            "status": self._cmd_status,
            "sell": self._cmd_sell,
            "buy": self._cmd_buy,
            "sellalerts": lambda a: self._cmd_alerts("sell", a),
            "buyalerts": lambda a: self._cmd_alerts("buy", a),
            "tablet": self._cmd_tablet,
            "wake": self._cmd_wake,
            "screenon": self._cmd_wake,
            "sleep": self._cmd_sleep,
            "screenoff": self._cmd_sleep,
            "brightness": self._cmd_brightness,
            "reload": self._cmd_reload,
            "open": self._cmd_open,
            "screenshot": self._cmd_screenshot,
            "volume": self._cmd_volume,
            "say": self._cmd_say,
            "restartapp": self._cmd_restartapp,
            "reboot": self._cmd_reboot,
        }

    # ---- Telegram API ---------------------------------------------------
    @property
    def can_send(self):
        return bool(self.token and self.chat_id)

    def _safe(self, exc):
        """Error text without the bot token (it is part of every API URL)."""
        text = str(exc)
        return text.replace(self.token, "***") if self.token else text

    def _api(self, method, http_timeout=20, files=None, **params):
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        resp = requests.post(url, data=params, files=files, timeout=http_timeout)
        try:
            data = resp.json()
        except ValueError:
            raise RuntimeError(f"Telegram {method}: HTTP {resp.status_code}") from None
        if not data.get("ok"):
            raise RuntimeError(f"Telegram {method}: {data.get('description', resp.status_code)}")
        return data.get("result")

    def send(self, text, chat_id=None):
        chat_id = chat_id or self.chat_id
        if not (self.token and chat_id):
            log.info("Telegram not configured; message not sent: %s", text)
            return False
        try:
            self._api("sendMessage", chat_id=chat_id, text=text[:4000])
            return True
        except Exception as exc:  # network down, bad token, ...
            log.warning("Telegram send failed: %s", self._safe(exc))
            return False

    def send_photo(self, png, caption=""):
        files = {"photo": ("tablet.png", png, "image/png")}
        try:
            self._api("sendPhoto", http_timeout=60, files=files,
                      chat_id=self.chat_id, caption=caption)
        except Exception:
            # Very tall/wide images are refused as photos; send as a file.
            files = {"document": ("tablet.png", png, "image/png")}
            self._api("sendDocument", http_timeout=60, files=files,
                      chat_id=self.chat_id, caption=caption)

    # ---- threads ---------------------------------------------------------
    def start(self):
        if self.token:
            threading.Thread(target=self._poll_loop, name="telegram-remote", daemon=True).start()
        if self.tablet:
            threading.Thread(target=self._watchdog_loop, name="tablet-watchdog", daemon=True).start()

    def _poll_loop(self):
        self._skip_backlog()
        backoff = 5
        while True:
            try:
                params = {"timeout": 30, "allowed_updates": '["message"]'}
                if self._offset is not None:
                    params["offset"] = self._offset
                updates = self._api("getUpdates", http_timeout=45, **params) or []
                backoff = 5
            except Exception as exc:
                # 409 = another copy of the console (or a webhook) uses this bot.
                log.warning("Telegram polling error: %s", self._safe(exc))
                time.sleep(backoff)
                backoff = min(backoff * 2, 300)
                continue
            for update in updates:
                self._offset = update["update_id"] + 1
                try:
                    self.handle_update(update)
                except Exception:
                    log.exception("Error handling Telegram command")

    def _skip_backlog(self):
        """Ignore commands sent while the console was off (e.g. an old /reboot)."""
        while True:
            try:
                last = self._api("getUpdates", offset=-1, timeout=0) or []
                if last:
                    self._offset = last[-1]["update_id"] + 1
                return
            except Exception as exc:
                log.warning("Telegram not reachable yet: %s", self._safe(exc))
                time.sleep(15)

    # ---- commands --------------------------------------------------------
    def handle_update(self, update):
        msg = update.get("message") or {}
        chat_id = str((msg.get("chat") or {}).get("id", ""))
        text = (msg.get("text") or "").strip()
        if not chat_id:
            return

        if not self.chat_id:
            # Setup mode: nothing is controllable until chat_id is configured.
            self.send(f"Your chat ID is {chat_id}. Put it in config.json as "
                      "telegram.chat_id and restart the console.", chat_id=chat_id)
            return
        if chat_id != self.chat_id:
            log.warning("Ignored Telegram message from unauthorized chat %s", chat_id)
            return

        reply = self.run_command(text)
        if reply:
            self.send(reply)

    def run_command(self, text):
        if not text.startswith("/"):
            return "Send /help to see what I can do."
        word, _, arg = text.partition(" ")
        name = word[1:].split("@")[0].lower()
        handler = self._commands.get(name)
        if handler is None:
            return f"Unknown command /{name}. Send /help for the list."
        try:
            return handler(arg.strip())
        except NotSupported as exc:
            return f"⚠️ Not available with the {self.tablet.name} backend: {exc}"
        except TabletError as exc:
            return f"❌ Tablet: {exc}"
        except ValueError as exc:
            return f"⚠️ {str(exc)[:1].upper()}{str(exc)[1:]}"
        except Exception as exc:
            log.exception("Command /%s failed", name)
            return f"❌ /{name} failed: {self._safe(exc)}"

    def _need_tablet(self):
        if self.tablet is None:
            raise ValueError('no tablet configured - set tablet.host in config.json')
        return self.tablet

    def _need_console(self):
        if self.console is None:
            raise ValueError("console controls are not available")
        return self.console

    def _cmd_help(self, arg):
        return HELP

    def _cmd_status(self, arg):
        parts = []
        if self.console is not None:
            parts.append(self.console.status_text())
        if self.tablet is None:
            parts.append("📱 Tablet: not configured")
        else:
            try:
                parts.append(long_status(self.tablet.status(), self.tablet.name))
            except TabletError as exc:
                parts.append(f"📱 Tablet: unreachable ({exc})")
        return "\n\n".join(parts)

    def _cmd_sell(self, arg):
        price = _parse_price(arg)
        self._need_console().set_sell_price(price)
        return f"✅ SELL alert price set to ${price:,.2f}"

    def _cmd_buy(self, arg):
        price = _parse_price(arg)
        self._need_console().set_buy_price(price)
        return f"✅ BUY alert price set to ${price:,.2f}"

    def _cmd_alerts(self, kind, arg):
        on = _parse_on_off(arg, f"/{kind}alerts")
        self._need_console().set_alerts(kind, on)
        return f"✅ {kind.upper()} alerts {'ON' if on else 'OFF'}"

    def _cmd_tablet(self, arg):
        tablet = self._need_tablet()
        return long_status(tablet.status(), tablet.name)

    def _cmd_wake(self, arg):
        self._need_tablet().screen_on()
        return "💡 Screen on"

    def _cmd_sleep(self, arg):
        self._need_tablet().screen_off()
        return "🌙 Screen off"

    def _cmd_brightness(self, arg):
        percent = _parse_percent(arg)
        self._need_tablet().set_brightness(percent)
        return f"🔆 Brightness {percent}%"

    def _cmd_reload(self, arg):
        self._need_tablet().reload()
        return "🔄 Reloaded the start page"

    def _cmd_open(self, arg):
        url = arg.strip()
        if not url or " " in url:
            raise ValueError("give a web address, e.g. /open https://example.com")
        if not re.match(r"https?://", url, re.I):
            url = "https://" + url
        self._need_tablet().open_url(url)
        return f"🌐 Opened {url}"

    def _cmd_screenshot(self, arg):
        png = self._need_tablet().screenshot()
        self.send_photo(png, caption=time.strftime("Tablet screen at %H:%M:%S"))
        return None

    def _cmd_volume(self, arg):
        percent = _parse_percent(arg)
        self._need_tablet().set_volume(percent)
        return f"🔊 Volume {percent}%"

    def _cmd_say(self, arg):
        if not arg:
            raise ValueError("give the text to speak, e.g. /say dinner is ready")
        self._need_tablet().say(arg)
        return "🗣 Speaking"

    def _cmd_restartapp(self, arg):
        self._need_tablet().restart_app()
        return "♻️ Restarting the kiosk app"

    def _cmd_reboot(self, arg):
        tablet = self._need_tablet()
        if arg.lower() != "confirm":
            return "Send /reboot confirm to restart the tablet."
        tablet.reboot()
        msg = "🔁 Tablet is restarting"
        if isinstance(tablet, AdbTablet):
            msg += (". ADB over Wi-Fi usually switches off after a restart, so remote "
                    "control may stop until you re-enable it.")
        return msg

    # ---- watchdog --------------------------------------------------------
    def _watchdog_loop(self):
        while True:
            self.check_tablet_once()
            time.sleep(self.watchdog_interval)

    def check_tablet_once(self):
        """Poll the tablet once; message you only when something changes."""
        try:
            st = self.tablet.status()
        except Exception as exc:
            self._failures += 1
            log.info("Tablet check failed (%d): %s", self._failures, exc)
            if self._failures >= self.OFFLINE_AFTER_FAILURES and self._online is not False:
                self._online = False
                self.send("⚠️ Wall tablet is OFFLINE - not answering on the network. "
                          "Check its power and Wi-Fi.")
                self._report(None)
            return None

        self._failures = 0
        if self._online is False:
            self.send("✅ Wall tablet is back online.")
        self._online = True
        self._report(st)

        plugged = st.get("plugged")
        if plugged is False and not self._warned_unplugged:
            self._warned_unplugged = True
            self.send("🔌 Wall tablet is running on battery - is the charger unplugged?")
        elif plugged:
            self._warned_unplugged = False

        battery = st.get("battery")
        if battery is not None and self.low_battery:
            if battery <= self.low_battery and not plugged and not self._warned_low:
                self._warned_low = True
                self.send(f"🪫 Wall tablet battery is low: {battery}%")
            elif battery > self.low_battery + 5 or plugged:
                self._warned_low = False
        return st

    def _report(self, st):
        if self.on_tablet_status:
            try:
                self.on_tablet_status(st)
            except Exception:
                log.exception("on_tablet_status callback failed")

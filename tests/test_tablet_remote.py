"""Tests for tablet_remote.py. Run with:  python -m unittest discover tests"""

import os
import sys
import unittest
from unittest import mock

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tablet_remote as tr  # noqa: E402


def fake_response(json_data=None, content=b"", content_type="application/json", status=200):
    resp = mock.Mock()
    resp.status_code = status
    resp.headers = {"Content-Type": content_type}
    resp.content = content
    resp.json.return_value = json_data
    return resp


class FullyKioskTests(unittest.TestCase):
    def setUp(self):
        self.tablet = tr.FullyKioskTablet("192.168.1.50", 2323, "s3cret")

    @mock.patch("tablet_remote.requests.get")
    def test_sends_cmd_password_and_json_type(self, get):
        get.return_value = fake_response({"status": "OK", "statustext": "Screen on"})
        self.tablet.screen_on()
        url = get.call_args.args[0]
        params = get.call_args.kwargs["params"]
        self.assertEqual(url, "http://192.168.1.50:2323/")
        self.assertEqual(params["cmd"], "screenOn")
        self.assertEqual(params["password"], "s3cret")
        self.assertEqual(params["type"], "json")

    @mock.patch("tablet_remote.requests.get")
    def test_brightness_percent_is_scaled_to_0_255(self, get):
        get.return_value = fake_response({"status": "OK"})
        self.tablet.set_brightness(40)
        params = get.call_args.kwargs["params"]
        self.assertEqual(params["cmd"], "setStringSetting")
        self.assertEqual(params["key"], "screenBrightness")
        self.assertEqual(params["value"], "102")

    @mock.patch("tablet_remote.requests.get")
    def test_error_status_raises(self, get):
        get.return_value = fake_response({"status": "Error", "statustext": "Please login"})
        with self.assertRaisesRegex(tr.TabletError, "Please login"):
            self.tablet.screen_off()

    @mock.patch("tablet_remote.requests.get")
    def test_unreachable_error_does_not_leak_password(self, get):
        get.side_effect = requests.ConnectionError(
            "Max retries exceeded with url: /?cmd=deviceInfo&password=s3cret")
        with self.assertRaises(tr.TabletError) as ctx:
            self.tablet.status()
        self.assertNotIn("s3cret", str(ctx.exception))

    @mock.patch("tablet_remote.requests.get")
    def test_status_is_normalized(self, get):
        get.return_value = fake_response({
            "batteryLevel": 87, "plugged": True, "isScreenOn": True,
            "screenBrightness": 255, "currentPage": "http://dash.local/",
            "ip4": "192.168.1.50", "deviceModel": "SM-X200", "appVersionName": "1.56",
        })
        st = self.tablet.status()
        self.assertEqual(st["battery"], 87)
        self.assertIs(st["plugged"], True)
        self.assertIs(st["screen_on"], True)
        self.assertEqual(st["brightness"], 100)
        self.assertEqual(st["url"], "http://dash.local/")
        self.assertEqual(st["model"], "SM-X200")

    @mock.patch("tablet_remote.requests.get")
    def test_screenshot_returns_image_bytes(self, get):
        get.return_value = fake_response(content=b"\x89PNGdata", content_type="image/png")
        self.assertEqual(self.tablet.screenshot(), b"\x89PNGdata")

    @mock.patch("tablet_remote.requests.get")
    def test_screenshot_without_image_explains_plus(self, get):
        get.return_value = fake_response({"status": "OK"})
        with self.assertRaisesRegex(tr.TabletError, "PLUS"):
            self.tablet.screenshot()


ADB_STATUS = """Current Battery Service state:
  AC powered: true
  USB powered: false
  Wireless powered: false
  status: 2
  level: 64
@@
  mWakefulness=Asleep
@@
128
@@
SM-X200
"""


class AdbTests(unittest.TestCase):
    def setUp(self):
        self.tablet = tr.AdbTablet("192.168.1.50", 5555, "adb", start_url="http://dash.local/")
        self.calls = []

        def run(args, binary=False, check=True):
            self.calls.append(args)
            if args[0] == "connect":
                return "already connected to 192.168.1.50:5555"
            if args[-1].startswith("dumpsys battery"):
                return ADB_STATUS
            return b"\x89PNG" if binary else ""

        self.tablet._run = run

    def test_status_is_parsed(self):
        st = self.tablet.status()
        self.assertEqual(st["battery"], 64)
        self.assertIs(st["plugged"], True)
        self.assertIs(st["screen_on"], False)
        self.assertEqual(st["brightness"], 50)
        self.assertEqual(st["model"], "SM-X200")

    def test_open_url_is_shell_quoted(self):
        self.tablet.open_url("http://x/?a=1&b=2;reboot")
        self.assertEqual(self.calls[-1][-1],
                         "am start -a android.intent.action.VIEW -d 'http://x/?a=1&b=2;reboot'")

    def test_reload_opens_start_url(self):
        self.tablet.reload()
        self.assertIn("http://dash.local/", self.calls[-1][-1])

    def test_connect_failure_is_reported(self):
        self.tablet._run = lambda args, binary=False, check=True: (
            "failed to connect to '192.168.1.50:5555': Connection refused")
        with self.assertRaisesRegex(tr.TabletError, "re-enable"):
            self.tablet.screen_on()

    def test_say_not_supported(self):
        with self.assertRaises(tr.NotSupported):
            self.tablet.say("hi")


def update(chat_id, text):
    return {"update_id": 1, "message": {"chat": {"id": chat_id}, "text": text}}


class TelegramRemoteTests(unittest.TestCase):
    def setUp(self):
        self.tablet = mock.Mock(spec=tr.FullyKioskTablet)
        self.tablet.name = "Fully Kiosk"
        self.console = mock.Mock()
        self.remote = tr.TelegramRemote("TOKEN", "111", tablet=self.tablet, console=self.console)
        self.sent = []
        self.remote.send = lambda text, chat_id=None: self.sent.append((chat_id, text)) or True

    def test_ignores_other_chats(self):
        self.remote.handle_update(update(999, "/sleep"))
        self.tablet.screen_off.assert_not_called()
        self.assertEqual(self.sent, [])

    def test_owner_can_sleep_screen(self):
        self.remote.handle_update(update(111, "/sleep"))
        self.tablet.screen_off.assert_called_once()
        self.assertIn("Screen off", self.sent[-1][1])

    def test_setup_mode_only_reveals_chat_id(self):
        remote = tr.TelegramRemote("TOKEN", "", tablet=self.tablet)
        sent = []
        remote.send = lambda text, chat_id=None: sent.append((chat_id, text))
        remote.handle_update(update(555, "/reboot confirm"))
        self.tablet.reboot.assert_not_called()
        self.assertEqual(sent[0][0], "555")
        self.assertIn("555", sent[0][1])

    def test_brightness_validation(self):
        self.assertIn("0 to 100", self.remote.run_command("/brightness 150"))
        self.tablet.set_brightness.assert_not_called()
        self.remote.run_command("/brightness 40%")
        self.tablet.set_brightness.assert_called_once_with(40)

    def test_bot_username_suffix_is_accepted(self):
        self.remote.run_command("/wake@ClarkConsoleBot")
        self.tablet.screen_on.assert_called_once()

    def test_reboot_needs_confirm(self):
        self.assertIn("/reboot confirm", self.remote.run_command("/reboot"))
        self.tablet.reboot.assert_not_called()
        self.remote.run_command("/reboot confirm")
        self.tablet.reboot.assert_called_once()

    def test_open_adds_scheme(self):
        self.remote.run_command("/open example.com/dash")
        self.tablet.open_url.assert_called_once_with("https://example.com/dash")

    def test_console_commands(self):
        self.assertIn("$3,100.00", self.remote.run_command("/sell $3,100"))
        self.console.set_sell_price.assert_called_once_with(3100.0)
        self.remote.run_command("/buyalerts off")
        self.console.set_alerts.assert_called_once_with("buy", False)
        self.assertIn("on or", self.remote.run_command("/sellalerts maybe"))

    def test_tablet_errors_are_reported_not_raised(self):
        self.tablet.screen_on.side_effect = tr.TabletError("can't reach the tablet")
        self.assertIn("can't reach", self.remote.run_command("/wake"))

    def test_not_supported_is_explained(self):
        self.tablet.say.side_effect = tr.NotSupported("needs Fully")
        self.assertIn("Not available", self.remote.run_command("/say hello"))

    def test_unknown_and_plain_text(self):
        self.assertIn("Unknown command", self.remote.run_command("/selfdestruct"))
        self.assertIn("/help", self.remote.run_command("hello"))

    def test_no_tablet_configured(self):
        remote = tr.TelegramRemote("TOKEN", "111")
        self.assertIn("tablet.host", remote.run_command("/wake"))


class WatchdogTests(unittest.TestCase):
    def setUp(self):
        self.tablet = mock.Mock()
        self.remote = tr.TelegramRemote("TOKEN", "111", tablet=self.tablet, low_battery=20)
        self.sent = []
        self.remote.send = lambda text, chat_id=None: self.sent.append(text) or True

    def test_offline_alert_once_after_three_failures_then_back_online(self):
        self.tablet.status.side_effect = tr.TabletError("down")
        for _ in range(5):
            self.remote.check_tablet_once()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("OFFLINE", self.sent[0])

        self.tablet.status.side_effect = None
        self.tablet.status.return_value = {"battery": 90, "plugged": True}
        self.remote.check_tablet_once()
        self.remote.check_tablet_once()
        self.assertEqual(len(self.sent), 2)
        self.assertIn("back online", self.sent[1])

    def test_unplugged_and_low_battery_alert_once(self):
        self.tablet.status.return_value = {"battery": 50, "plugged": False}
        self.remote.check_tablet_once()
        self.remote.check_tablet_once()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("charger", self.sent[0])

        self.tablet.status.return_value = {"battery": 15, "plugged": False}
        self.remote.check_tablet_once()
        self.remote.check_tablet_once()
        self.assertEqual(len(self.sent), 2)
        self.assertIn("15%", self.sent[1])

        # Plugged back in, then unplugged again: warns again.
        self.tablet.status.return_value = {"battery": 16, "plugged": True}
        self.remote.check_tablet_once()
        self.tablet.status.return_value = {"battery": 16, "plugged": False}
        self.remote.check_tablet_once()
        self.assertEqual(len(self.sent), 4)

    def test_status_reported_to_console_window(self):
        seen = []
        self.remote.on_tablet_status = seen.append
        self.tablet.status.return_value = {"battery": 80, "plugged": True, "screen_on": True}
        self.remote.check_tablet_once()
        self.assertEqual(tr.short_status(seen[0]), "Tablet: online - 80% charging - screen on")


if __name__ == "__main__":
    unittest.main()

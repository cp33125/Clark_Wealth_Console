# Remote control for the wall tablet

Clark Wealth Console runs on your PC and manages the Samsung tablet on your
wall over your home Wi-Fi. You send it commands on **Telegram**, so it works
from anywhere without opening ports on your router. It also messages you if
the tablet goes offline, is unplugged, or runs low on battery.

```
 You (Telegram, anywhere) ──► Telegram ──► Console on your PC ──Wi-Fi──► Wall tablet
```

The PC must be switched on, running the console, and on the same network as
the tablet.

## 1. Telegram bot (do this first)

The old version had the bot token written in `clark_wealth_console.py`. This
repository is public, so that token is exposed. Replace it:

1. In Telegram, open **@BotFather** and send `/mybots`. Pick your bot, then
   **API Token → Revoke current token**. Copy the new token.
2. Copy `config.example.json` to `config.json` in the same folder as the
   console (next to `clark_wealth_console.exe` if you use the built .exe).
3. Put the new token in `telegram.bot_token` and your chat ID in
   `telegram.chat_id`.
   If you don't know your chat ID, leave it empty, start the console and send
   your bot any message: it replies with your chat ID. Nothing on the tablet
   can be controlled until the chat ID is set.

`config.json` is in `.gitignore`, so it isn't committed to git.

## 2. Set up the tablet

Choose **one** way for the console to talk to the tablet.

### Option A: Fully Kiosk Browser (recommended)

This is the usual setup for wall-mounted tablets. It shows your dashboard
full screen, starts by itself after a reboot, and has a remote-control API.
Remote Administration needs a **Fully Kiosk PLUS** license, a one-time
purchase per device. You can try the PLUS features free first; they show a
watermark.

1. Install **Fully Kiosk Browser** on the tablet and set its **Start URL** to
   the page you want on the wall.
2. In Fully's settings, open **Remote Administration**:
   - turn on **Enable Remote Administration**
   - set a **Remote Admin Password**
   - allow Remote Admin **from the local network**
   - allow **screenshots** if you want `/screenshot`
3. In `config.json`, set `"backend": "fully"`, the tablet's IP as `host`, and
   the password as `fully_password`. The port is `2323`.

### Option B: ADB over Wi-Fi (free)

1. On the tablet, go to **Settings → About tablet → Software information**
   and tap **Build number** 7 times to turn on Developer options.
2. Go to **Settings → Developer options** and turn on **USB debugging**.
3. On the PC, install Google's **Android SDK Platform-Tools** (which includes
   `adb`).
4. Connect the tablet by USB. Run `adb devices` and accept the prompt on the
   tablet (tick *Always allow*).
5. Run `adb tcpip 5555`, unplug the cable, then run `adb connect <tablet-ip>:5555`.
6. In `config.json`, set `"backend": "adb"` and `host`. If `adb` isn't on
   your PATH, set `adb_path`, for example
   `"adb_path": "C:/platform-tools/adb.exe"`. Set `start_url` if you want
   `/reload` to work.

The catch: on a normal (non-rooted) tablet, ADB over Wi-Fi switches off
whenever the tablet restarts, so you have to repeat steps 4 and 5. With this
backend, `/say` and `/restartapp` are not available.

### Tips for any always-on wall tablet

- **Keep the tablet's IP fixed.** Reserve its address in your router (DHCP
  reservation). Otherwise the console can lose track of it.
- **Protect the battery.** Turn on **Settings → Battery → Battery
  protection** (called *Protect battery* on older One UI versions). This stops
  the battery charging to 100% all the time, which helps it last.
- **Stop Samsung putting your kiosk app to sleep.** Add it to **Settings →
  Battery → Background usage limits → Never sleeping apps**.

## 3. Commands

Send these to your bot. It only answers your own chat ID.

| Command | What it does |
|---|---|
| `/status` | ETH price, alert settings and tablet status |
| `/sell 3100`, `/buy 2900` | Change the alert prices |
| `/sellalerts on\|off`, `/buyalerts on\|off` | Mute or unmute alerts |
| `/tablet` | Battery, charging, screen, brightness, current page |
| `/wake`, `/sleep` | Turn the screen on or off |
| `/brightness 0-100` | Screen brightness |
| `/reload` | Reload the start page |
| `/open <url>` | Show a different web page |
| `/screenshot` | Sends a photo of the screen |
| `/volume 0-100` | Media volume |
| `/say <text>` | Tablet speaks the text (Fully only) |
| `/restartapp` | Restart Fully Kiosk (Fully only) |
| `/reboot confirm` | Restart the tablet (ADB, or Fully on rooted tablets) |
| `/help` | Shows this list |

Commands sent while the console was off are ignored when it starts, so an
old `/reboot` can't run unexpectedly.

Automatic messages (sent only when something changes):
- tablet offline for about 3 minutes, and back online again
- tablet running on battery (charger unplugged)
- battery at or below `low_battery_percent` (default 20%)

The console window also shows a **Tablet:** status line.

## 4. Seeing and tapping the screen remotely

The commands above cover day-to-day management. To see the tablet's screen
live and tap it remotely, use a remote-desktop app on the tablet:

- **At home:** [scrcpy](https://github.com/Genymobile/scrcpy) is free and
  mirrors and controls the tablet from your PC. It uses ADB (see Option B).
  Run `scrcpy --tcpip=<tablet-ip>:5555`.
- **From anywhere:** install **RustDesk**, **AnyDesk** or **TeamViewer** on
  the tablet. All three support full remote control of Samsung devices. Turn
  on unattended access, so nobody has to tap "accept" at the wall.

## Troubleshooting

- **"can't reach the tablet"**: check the IP address, that the tablet is on
  Wi-Fi, and that Fully is running (or that ADB is still enabled).
- **"Please login"**: `fully_password` doesn't match Fully's Remote Admin
  password.
- **The bot doesn't answer**: check `bot_token` and `chat_id`. Make sure only
  one copy of the console is running, because two copies can't share one bot.
- **Run the tests:** `python -m unittest discover tests`

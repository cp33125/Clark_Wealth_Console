import logging
import queue
import tkinter as tk
import requests
import threading
import time

from console_config import config_path, load_config
from tablet_remote import TelegramRemote, make_tablet, short_status

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
CONFIG = load_config()
remote = None  # TelegramRemote, created after the window is built

# === TELEGRAM ALERTS ===
def send_telegram_alert(message):
    # Bot token and chat ID now live in config.json (see config.example.json).
    if remote is not None:
        remote.send(message)
    else:
        print(message)

# === SETTINGS ===
UPDATE_INTERVAL = 10  # seconds
sell_limit_price = 3070.00  # editable
buy_alert_price = 2930.00   # editable

sell_alerts_on = True
buy_alerts_on = True
realized_profit = 0.00
heartbeat_state = True
last_price = None
last_api_status = "API: Connecting..."

# === PRICE FETCHING ===
def fetch_eth_price():
    try:
        response = requests.get("https://api.binance.com/api/v3/ticker/price?symbol=ETHUSDT", timeout=5)
        data = response.json()
        price = float(data['price'])
        api_status = "Binance ✅"
        return price, api_status
    except:
        try:
            response = requests.get("https://api.coinbase.com/v2/prices/ETH-USD/spot", timeout=5)
            data = response.json()
            price = float(data['data']['amount'])
            api_status = "Coinbase 🟠"
            return price, api_status
        except:
            api_status = "API Error ❌"
            return None, api_status

# === UPDATE FUNCTION ===
def update_price():
    global realized_profit, sell_limit_price, buy_alert_price, last_price, last_api_status
    price, api_status = fetch_eth_price()
    last_api_status = api_status
    if price:
        last_price = price
        price_var.set(f"ETH Price: ${price:,.2f}")
        api_status_var.set(api_status)

        if sell_alerts_on and price >= sell_limit_price:
            alert_var.set(f"🚨 SELL ALERT: ETH hit ${price:,.2f}")
            send_telegram_alert(f"🚨 SELL ALERT: ETH hit ${price:,.2f}")
        elif buy_alerts_on and price <= buy_alert_price:
            alert_var.set(f"📢 BUY ALERT: ETH dropped to ${price:,.2f}")
            send_telegram_alert(f"📢 BUY ALERT: ETH dropped to ${price:,.2f}")
        else:
            alert_var.set("✅ Monitoring...")
    else:
        price_var.set("ETH Price: Error")
        api_status_var.set(api_status)

    root.after(UPDATE_INTERVAL * 1000, lambda: threading.Thread(target=update_price, daemon=True).start())

# === HEARTBEAT ===
def animate_heartbeat():
    global heartbeat_state
    heartbeat_label.config(text="💠" if heartbeat_state else "💤")
    heartbeat_state = not heartbeat_state
    root.after(1000, animate_heartbeat)

# === TOGGLE & UPDATE ===
def refresh_alert_buttons():
    sell_button.config(text=f"SELL Alerts: {'ON' if sell_alerts_on else 'OFF'}")
    buy_button.config(text=f"BUY Alerts: {'ON' if buy_alerts_on else 'OFF'}")

def toggle_sell_alerts():
    global sell_alerts_on
    sell_alerts_on = not sell_alerts_on
    refresh_alert_buttons()

def toggle_buy_alerts():
    global buy_alerts_on
    buy_alerts_on = not buy_alerts_on
    refresh_alert_buttons()

def clear_position():
    global realized_profit
    realized_profit = 0.00
    profit_var.set(f"Realized Profit: ${realized_profit:.2f}")

def update_thresholds():
    global sell_limit_price, buy_alert_price
    try:
        sell_limit_price = float(sell_entry.get())
        buy_alert_price = float(buy_entry.get())
        alert_var.set("✅ Thresholds updated")
    except ValueError:
        alert_var.set("⚠ Invalid threshold values")

# === THREAD-SAFE GUI UPDATES ===
# Tkinter may only be touched from the main thread; background threads
# (Telegram remote, tablet watchdog) queue their GUI changes here.
ui_queue = queue.Queue()

def run_on_ui(func):
    ui_queue.put(func)

def process_ui_queue():
    while True:
        try:
            func = ui_queue.get_nowait()
        except queue.Empty:
            break
        try:
            func()
        except Exception as e:
            print(f"UI update error: {e}")
    root.after(200, process_ui_queue)

def set_entry(entry, value):
    entry.delete(0, tk.END)
    entry.insert(0, str(value))

# === REMOTE CONTROL (Telegram) ===
class ConsoleControls:
    """What the Telegram remote may read and change in this console."""

    def status_text(self):
        price = f"${last_price:,.2f}" if last_price else "unknown"
        return (
            f"💹 ETH: {price} ({last_api_status})\n"
            f"SELL alert: ${sell_limit_price:,.2f} ({'ON' if sell_alerts_on else 'OFF'})\n"
            f"BUY alert: ${buy_alert_price:,.2f} ({'ON' if buy_alerts_on else 'OFF'})\n"
            f"Realized profit: ${realized_profit:,.2f}"
        )

    def set_sell_price(self, price):
        global sell_limit_price
        sell_limit_price = price
        run_on_ui(lambda: (set_entry(sell_entry, price), alert_var.set("✅ SELL price set remotely")))

    def set_buy_price(self, price):
        global buy_alert_price
        buy_alert_price = price
        run_on_ui(lambda: (set_entry(buy_entry, price), alert_var.set("✅ BUY price set remotely")))

    def set_alerts(self, kind, on):
        global sell_alerts_on, buy_alerts_on
        if kind == "sell":
            sell_alerts_on = on
        else:
            buy_alerts_on = on
        run_on_ui(refresh_alert_buttons)

def show_tablet_status(status):
    text = short_status(status)
    run_on_ui(lambda: tablet_var.set(text))

def start_remote():
    global remote
    tg = CONFIG["telegram"]
    tcfg = CONFIG["tablet"]
    try:
        tablet = make_tablet(tcfg)
        tablet_var.set(f"Tablet: checking ({tablet.name})..." if tablet else "Tablet: not set up (config.json)")
    except ValueError as e:
        tablet = None
        tablet_var.set(f"Tablet: config error ({e})")
    remote = TelegramRemote(
        tg["bot_token"], tg["chat_id"], tablet=tablet, console=ConsoleControls(),
        watchdog_interval=tcfg.get("watchdog_interval_seconds", 60),
        low_battery=tcfg.get("low_battery_percent", 20),
        on_tablet_status=show_tablet_status,
    )
    if not tg["bot_token"]:
        print(f"Telegram is off: add your bot token to {config_path()}")
    remote.start()

# === GUI ===
root = tk.Tk()
root.title("Clark Wealth Console 4.2")
root.geometry("450x560")
root.configure(bg="#1E1E1E")
root.resizable(False, False)

price_var = tk.StringVar(value="ETH Price: Loading...")
alert_var = tk.StringVar(value="Initializing...")
profit_var = tk.StringVar(value=f"Realized Profit: ${realized_profit:.2f}")
api_status_var = tk.StringVar(value="API: Connecting...")
tablet_var = tk.StringVar(value="Tablet: starting...")

# Labels
tk.Label(root, textvariable=price_var, font=("Arial", 20), fg="white", bg="#1E1E1E").pack(pady=10)
tk.Label(root, textvariable=profit_var, font=("Arial", 16), fg="lime", bg="#1E1E1E").pack()
tk.Label(root, textvariable=alert_var, font=("Arial", 14), fg="cyan", bg="#1E1E1E").pack(pady=5)
tk.Label(root, textvariable=api_status_var, font=("Arial", 12), fg="orange", bg="#1E1E1E").pack()
tk.Label(root, textvariable=tablet_var, font=("Arial", 11), fg="skyblue", bg="#1E1E1E").pack()

# Heartbeat label
heartbeat_label = tk.Label(root, text="💠", font=("Arial", 20), fg="skyblue", bg="#1E1E1E")
heartbeat_label.pack(pady=5)

# Editable thresholds
tk.Label(root, text="SELL Alert Price ($):", fg="white", bg="#1E1E1E").pack()
sell_entry = tk.Entry(root, font=("Arial", 12), justify="center")
sell_entry.insert(0, str(sell_limit_price))
sell_entry.pack()

tk.Label(root, text="BUY Alert Price ($):", fg="white", bg="#1E1E1E").pack()
buy_entry = tk.Entry(root, font=("Arial", 12), justify="center")
buy_entry.insert(0, str(buy_alert_price))
buy_entry.pack()

tk.Button(root, text="Update Thresholds", command=update_thresholds, font=("Arial", 12), bg="green", fg="white").pack(pady=5)

# Buttons
sell_button = tk.Button(root, text="SELL Alerts: ON", command=toggle_sell_alerts, font=("Arial", 12), bg="#007ACC", fg="white")
sell_button.pack(pady=3)

buy_button = tk.Button(root, text="BUY Alerts: ON", command=toggle_buy_alerts, font=("Arial", 12), bg="#007ACC", fg="white")
buy_button.pack(pady=3)

clear_button = tk.Button(root, text="Clear Position", command=clear_position, font=("Arial", 12), bg="red", fg="white")
clear_button.pack(pady=5)

exit_button = tk.Button(root, text="Exit", command=root.destroy, font=("Arial", 12), bg="gray", fg="white")
exit_button.pack(pady=5)

# Start background tasks
process_ui_queue()
start_remote()
threading.Thread(target=update_price, daemon=True).start()
animate_heartbeat()

root.mainloop()

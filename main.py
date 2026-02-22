import requests, time, hmac, hashlib, base64, json
import pandas as pd

# ==========================
# CONFIG
# ==========================

API_KEY = "YOUR_KEY"
API_SECRET = "YOUR_SECRET"
BASE_URL = "https://api.coinbase.com"

PRODUCT_ID = "BTC-PERP-INTX"

BASE_RISK = 0.02
ATR_MULTIPLIER = 1.2
MAX_DRAWDOWN = 0.08
MAX_CONSECUTIVE_LOSSES = 2
MIN_TREND_STRENGTH = 0.001
MIN_ATR_PERCENT = 0.0015
MIN_RR = 1.2

# ==========================
# STATE VARIABLES
# ==========================

peak_equity = 0
consecutive_losses = 0
position_open = False  # NEW: track if a trade is currently open

# ==========================
# AUTH
# ==========================

def get_headers(method, path, body=""):
    timestamp = str(int(time.time()))
    message = timestamp + method + path + body
    hmac_key = base64.b64decode(API_SECRET)
    signature = hmac.new(hmac_key, message.encode(), hashlib.sha256)
    signature_b64 = base64.b64encode(signature.digest()).decode()
    return {
        "CB-ACCESS-KEY": API_KEY,
        "CB-ACCESS-SIGN": signature_b64,
        "CB-ACCESS-TIMESTAMP": timestamp,
        "Content-Type": "application/json"
    }

# ==========================
# DATA FUNCTIONS
# ==========================

def get_price():
    path = f"/api/v3/brokerage/products/{PRODUCT_ID}"
    headers = get_headers("GET", path)
    r = requests.get(BASE_URL + path, headers=headers).json()
    return float(r["price"])

def get_candles():
    path = f"/api/v3/brokerage/products/{PRODUCT_ID}/candles?granularity=ONE_MINUTE"
    headers = get_headers("GET", path)
    r = requests.get(BASE_URL + path, headers=headers).json()
    df = pd.DataFrame(r["candles"])
    df["close"] = df["close"].astype(float)
    df["high"] = df["high"].astype(float)
    df["low"] = df["low"].astype(float)
    df = df.sort_values("start")
    return df

# ==========================
# ATR & TREND
# ==========================

def calculate_atr(df, period=14):
    df['hl'] = df['high'] - df['low']
    df['hc'] = abs(df['high'] - df['close'].shift())
    df['lc'] = abs(df['low'] - df['close'].shift())
    tr = df[['hl','hc','lc']].max(axis=1)
    return tr.rolling(period).mean().iloc[-1]

def get_signal(df):
    ema_fast = df['close'].ewm(span=10).mean().iloc[-1]
    ema_slow = df['close'].ewm(span=30).mean().iloc[-1]
    if ema_fast > ema_slow: return "BUY"
    if ema_fast < ema_slow: return "SELL"
    return None

def is_strong_edge(df, current_price):
    ema_fast = df['close'].ewm(span=10).mean().iloc[-1]
    ema_slow = df['close'].ewm(span=30).mean().iloc[-1]
    trend_strength = abs(ema_fast - ema_slow) / current_price
    if trend_strength < MIN_TREND_STRENGTH: return False
    atr = calculate_atr(df)
    if atr / current_price < MIN_ATR_PERCENT: return False
    stop_distance = atr * ATR_MULTIPLIER
    if (stop_distance * 1.2) / stop_distance < MIN_RR: return False
    return True

# ==========================
# ACCOUNT & RISK
# ==========================

def get_equity():
    path = "/api/v3/brokerage/accounts"
    headers = get_headers("GET", path)
    r = requests.get(BASE_URL + path, headers=headers).json()
    for acc in r["accounts"]:
        if "FUTURES" in acc["type"]:
            return float(acc["available_balance"]["value"])
    return 0

def risk_multiplier(drawdown):
    if drawdown < 0.03: return 1
    if drawdown < 0.06: return 0.5
    if drawdown < 0.1: return 0.25
    return 0

def check_drawdown(equity):
    global peak_equity
    if equity > peak_equity: peak_equity = equity
    dd = (peak_equity - equity) / peak_equity
    if dd >= MAX_DRAWDOWN:
        print("MAX DRAWDOWN HIT. STOPPING BOT")
        return False
    return True

# ==========================
# ORDERS
# ==========================

def place_market(side, size):
    path = "/api/v3/brokerage/orders"
    body = json.dumps({
        "client_order_id": str(int(time.time())),
        "product_id": PRODUCT_ID,
        "side": side,
        "order_configuration": {"market_market_ioc": {"base_size": str(size)}}
    })
    headers = get_headers("POST", path, body)
    return requests.post(BASE_URL + path, headers=headers, data=body).json()

def place_limit(side, size, price):
    path = "/api/v3/brokerage/orders"
    body = json.dumps({
        "client_order_id": str(int(time.time())),
        "product_id": PRODUCT_ID,
        "side": side,
        "order_configuration": {"limit_limit_gtc": {"base_size": str(size), "limit_price": str(price)}}
    })
    headers = get_headers("POST", path, body)
    return requests.post(BASE_URL + path, headers=headers, data=body).json()

# ==========================
# SCALPING EXECUTION – SINGLE POSITION
# ==========================

def scalp_trade():
    global consecutive_losses, position_open

    if position_open:
        # Skip if a trade is already active
        print("Position already open. Waiting for it to close.")
        return

    df = get_candles()
    current_price = get_price()

    if not is_strong_edge(df, current_price):
        print("No strong edge. Skipping trade.")
        return

    signal = get_signal(df)
    if not signal: return

    atr = calculate_atr(df)
    stop_distance = atr * ATR_MULTIPLIER
    stop_percent = stop_distance / current_price

    equity = get_equity()
    drawdown = (peak_equity - equity) / peak_equity if peak_equity else 0
    rm = risk_multiplier(drawdown)
    if rm == 0: return

    risk_amount = equity * BASE_RISK * rm
    position_value = risk_amount / stop_percent
    size = round(position_value / current_price, 6)

    print(f"SCALPING {signal} | Size: {size} | Price: {current_price}")

    place_market(signal, size)

    # Mark position as open
    position_open = True

    # Set TP / SL
    if signal == "BUY":
        tp_price = current_price + stop_distance * 1.2
        sl_price = current_price - stop_distance
        place_limit("SELL", size, tp_price)
        place_limit("SELL", size, sl_price)
    else:
        tp_price = current_price - stop_distance * 1.2
        sl_price = current_price + stop_distance
        place_limit("BUY", size, tp_price)
        place_limit("BUY", size, sl_price)

    # Wait for trade to resolve (placeholder)
    time.sleep(5)
    new_equity = get_equity()
    pnl = new_equity - equity
    if pnl < 0:
        consecutive_losses += 1
    else:
        consecutive_losses = 0

    # Close position
    position_open = False

    if consecutive_losses >= MAX_CONSECUTIVE_LOSSES:
        print("Too many consecutive losses. Pausing trading.")

# ==========================
# MAIN LOOP
# ==========================

while True:
    scalp_trade()
    time.sleep(10)  # small delay between potential scalps

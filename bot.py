"""
Crypto Trading Bot - Paper Trading Mode
Cautious strategy using RSI + Moving Average signals
Supports BTC and ETH via Coinbase Advanced Trade API

PAPER TRADING MODE: No real money is used. All trades are simulated.
When ready to go live, set PAPER_TRADING = False and add real API keys.
"""

import json
import time
import random
import datetime 
from zoneinfo import ZoneInfo
import os
import urllib.request
import urllib.error

# Daily reporter (Google Sheets + Email)
try:
    import reporter
    REPORTER_AVAILABLE = True
except ImportError:
    REPORTER_AVAILABLE = False
    print("  [Warning] reporter.py not found — daily reports disabled.")

# Persistent database (Supabase)
try:
    import database
    DB_AVAILABLE = True
except ImportError:
    DB_AVAILABLE = False
    print("  [Warning] database.py not found — using local files only.")

# ─────────────────────────────────────────────
#  CONFIGURATION — Edit these settings
# ─────────────────────────────────────────────

PAPER_TRADING = True          # KEEP True until you're confident in the strategy
STARTING_BALANCE_GBP = 310.0  # Your starting balance

# Coinbase API keys (leave blank while paper trading)
API_KEY    = ""
API_SECRET = ""

# Coins to trade
COINS = ["BTC-GBP", "ETH-GBP"]

# Cautious strategy settings
RSI_OVERSOLD     = 38    # Buy signal: RSI below this = asset is cheap
RSI_OVERBOUGHT   = 62    # Sell signal: RSI above this = asset is expensive
MA_SHORT_PERIOD  = 7     # Short moving average (days)
MA_LONG_PERIOD   = 14    # Long moving average (days)
MAX_TRADE_PCT    = 0.20  # Max 20% of balance per trade (cautious)
MIN_TRADE_GBP    = 10.0  # Minimum trade size in GBP
CHECK_INTERVAL   = 300   # Check market every 5 minutes (seconds)

# ─────────────────────────────────────────────
#  STATE FILE — Saves portfolio between runs
# ─────────────────────────────────────────────

STATE_FILE = "portfolio_state.json"
LOG_FILE   = "trade_log.json"


def load_state():
    # Try Supabase first (survives Railway restarts)
    if DB_AVAILABLE and database.is_configured():
        db_state = database.load_portfolio_state(STARTING_BALANCE_GBP)
        if db_state:
            print("  [DB] Portfolio state loaded from Supabase.")
            return db_state
    # Fall back to local file
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r") as f:
            return json.load(f)
    return {
        "cash_gbp": STARTING_BALANCE_GBP,
        "holdings": {"BTC-GBP": 0.0, "ETH-GBP": 0.0},
        "total_trades": 0,
        "started": datetime.datetime.now().isoformat()
    }


def save_state(state):
    # Save to Supabase (persistent across restarts)
    if DB_AVAILABLE and database.is_configured():
        database.save_portfolio_state(state)
    # Also save locally as fallback
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


def load_log():
    # Try Supabase first
    if DB_AVAILABLE and database.is_configured():
        trades = database.get_all_trades()
        if trades:
            print(f"  [DB] Loaded {len(trades)} trades from Supabase.")
            return trades
    # Fall back to local file
    if os.path.exists(LOG_FILE):
        with open(LOG_FILE, "r") as f:
            return json.load(f)
    return []


def save_log(log):
    with open(LOG_FILE, "w") as f:
        json.dump(log, f, indent=2)


# ─────────────────────────────────────────────
#  MARKET DATA — Fetches real prices from CoinGecko (free, no key needed)
# ─────────────────────────────────────────────

COINGECKO_IDS = {
    "BTC-GBP": "bitcoin",
    "ETH-GBP": "ethereum"
}


def fetch_price(coin):
    """Fetch current price in GBP from CoinGecko."""
    cg_id = COINGECKO_IDS.get(coin)
    url = f"https://api.coingecko.com/api/v3/simple/price?ids={cg_id}&vs_currencies=gbp"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "CryptoBot/1.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
            return float(data[cg_id]["gbp"])
    except Exception as e:
        print(f"  [Price fetch error for {coin}: {e}]")
        return None


def fetch_price_history(coin, days=30):
    """Fetch historical prices for MA and RSI calculation."""
    cg_id = COINGECKO_IDS.get(coin)
    url = f"https://api.coingecko.com/api/v3/coins/{cg_id}/market_chart?vs_currency=gbp&days={days}&interval=daily"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "CryptoBot/1.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
            prices = [p[1] for p in data["prices"]]
            return prices
    except Exception as e:
        print(f"  [History fetch error for {coin}: {e}]")
        return None


# ─────────────────────────────────────────────
#  TECHNICAL INDICATORS
# ─────────────────────────────────────────────

def calculate_rsi(prices, period=14):
    """Relative Strength Index — measures momentum. <30 = oversold, >70 = overbought."""
    if len(prices) < period + 1:
        return 50.0  # Neutral if not enough data
    
    gains, losses = [], []
    for i in range(1, period + 1):
        change = prices[-i] - prices[-(i+1)]
        (gains if change > 0 else losses).append(abs(change))
    
    avg_gain = sum(gains) / period if gains else 0
    avg_loss = sum(losses) / period if losses else 0
    
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def calculate_ma(prices, period):
    """Simple Moving Average over N days."""
    if len(prices) < period:
        return None
    return sum(prices[-period:]) / period


def calculate_signal(prices):
    """
    Returns a trading signal based on RSI + Moving Average crossover.
    Cautious mode: requires BOTH indicators to agree before trading.
    
    Returns: "BUY", "SELL", or "HOLD"
    """
    if not prices or len(prices) < MA_LONG_PERIOD + 1:
        return "HOLD", 50.0, None, None

    rsi = calculate_rsi(prices)
    ma_short = calculate_ma(prices, MA_SHORT_PERIOD)
    ma_long  = calculate_ma(prices, MA_LONG_PERIOD)

    if ma_short is None or ma_long is None:
        return "HOLD", rsi, ma_short, ma_long

    # BUY: RSI oversold AND short MA crossing above long MA
    if rsi < RSI_OVERSOLD and ma_short > ma_long:
        return "BUY", rsi, ma_short, ma_long

    # SELL: RSI overbought AND short MA crossing below long MA
    if rsi > RSI_OVERBOUGHT and ma_short < ma_long:
        return "SELL", rsi, ma_short, ma_long

    return "HOLD", rsi, ma_short, ma_long


# ─────────────────────────────────────────────
#  NEWS SENTIMENT (Simple headline check)
# ─────────────────────────────────────────────

NEGATIVE_WORDS = ["crash", "ban", "hack", "collapse", "fraud", "scam", "lawsuit", "fall", "drop", "plunge", "fear"]
POSITIVE_WORDS = ["surge", "rally", "adoption", "approved", "record", "high", "bullish", "rise", "growth", "launch"]


def fetch_news_sentiment(coin_name):
    """
    Fetches recent crypto news from CryptoPanic (free tier).
    Returns: "positive", "negative", or "neutral"
    """
    try:
        url = f"https://cryptopanic.com/api/v1/posts/?auth_token=free&currencies={coin_name}&kind=news"
        req = urllib.request.Request(url, headers={"User-Agent": "CryptoBot/1.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read())
            headlines = " ".join([p.get("title", "").lower() for p in data.get("results", [])[:10]])
            pos = sum(1 for w in POSITIVE_WORDS if w in headlines)
            neg = sum(1 for w in NEGATIVE_WORDS if w in headlines)
            if pos > neg + 1:
                return "positive"
            elif neg > pos + 1:
                return "negative"
            return "neutral"
    except Exception:
        return "neutral"  # Default to neutral if news fetch fails


# ─────────────────────────────────────────────
#  PAPER TRADING ENGINE
# ─────────────────────────────────────────────

def paper_buy(state, log, coin, price, reason):
    """Simulate a buy order."""
    available = state["cash_gbp"]
    trade_amount = min(available * MAX_TRADE_PCT, available)

    if trade_amount < MIN_TRADE_GBP:
        print(f"  [SKIP BUY] Not enough cash (£{available:.2f} available, min £{MIN_TRADE_GBP})")
        return

    fee = trade_amount * 0.006  # Coinbase ~0.6% fee
    net_amount = trade_amount - fee
    units = net_amount / price

    state["cash_gbp"] -= trade_amount
    state["holdings"][coin] = state["holdings"].get(coin, 0) + units
    state["total_trades"] += 1

    entry = {
        "type": "BUY",
        "coin": coin,
        "price_gbp": round(price, 2),
        "amount_gbp": round(trade_amount, 2),
        "units": round(units, 8),
        "fee_gbp": round(fee, 2),
        "reason": reason,
        "timestamp": datetime.datetime.now().isoformat(),
        "paper": True
    }
    log.append(entry)
    # Save to Supabase immediately — protects against Railway restart
    if DB_AVAILABLE and database.is_configured():
        database.save_trade(entry)
    print(f"  ✅ PAPER BUY  {coin}: £{trade_amount:.2f} → {units:.6f} units @ £{price:,.2f} | {reason}")


def paper_sell(state, log, coin, price, reason):
    """Simulate a sell order."""
    units = state["holdings"].get(coin, 0)

    if units <= 0:
        print(f"  [SKIP SELL] No {coin} holdings to sell")
        return

    gross = units * price
    fee = gross * 0.006
    net = gross - fee

    state["cash_gbp"] += net
    state["holdings"][coin] = 0.0
    state["total_trades"] += 1

    entry = {
        "type": "SELL",
        "coin": coin,
        "price_gbp": round(price, 2),
        "units_sold": round(units, 8),
        "gross_gbp": round(gross, 2),
        "fee_gbp": round(fee, 2),
        "net_gbp": round(net, 2),
        "reason": reason,
        "timestamp": datetime.datetime.now().isoformat(),
        "paper": True
    }
    log.append(entry)
    # Save to Supabase immediately — protects against Railway restart
    if DB_AVAILABLE and database.is_configured():
        database.save_trade(entry)
    print(f"  💰 PAPER SELL {coin}: {units:.6f} units @ £{price:,.2f} → £{net:.2f} | {reason}")


# ─────────────────────────────────────────────
#  PORTFOLIO VALUE
# ─────────────────────────────────────────────

def get_portfolio_value(state, prices):
    """Calculate total portfolio value in GBP."""
    total = state["cash_gbp"]
    for coin, units in state["holdings"].items():
        if units > 0 and coin in prices:
            total += units * prices[coin]
    return total


def write_dashboard_data(state, log, prices, signals):
    """Write a JSON snapshot that the dashboard HTML reads."""
    holdings_value = {}
    for coin, units in state["holdings"].items():
        if coin in prices:
            holdings_value[coin] = {
                "units": round(units, 8),
                "price_gbp": round(prices[coin], 2),
                "value_gbp": round(units * prices[coin], 2)
            }

    total_value = get_portfolio_value(state, prices)
    profit = total_value - STARTING_BALANCE_GBP
    profit_pct = (profit / STARTING_BALANCE_GBP) * 100

    dashboard = {
        "updated": datetime.datetime.now(ZoneInfo("Europe/London")).isoformat(),
        "paper_trading": PAPER_TRADING,
        "portfolio": {
            "cash_gbp": round(state["cash_gbp"], 2),
            "total_value_gbp": round(total_value, 2),
            "starting_balance_gbp": STARTING_BALANCE_GBP,
            "profit_gbp": round(profit, 2),
            "profit_pct": round(profit_pct, 2),
            "total_trades": state["total_trades"]
        },
        "holdings": holdings_value,
        "signals": signals,
        "recent_trades": log[-20:]  # Last 20 trades
    }

    with open("dashboard_data.json", "w") as f:
        json.dump(dashboard, f, indent=2)


# ─────────────────────────────────────────────
#  MAIN LOOP
# ─────────────────────────────────────────────

def run():
    print("=" * 55)
    print("  🤖 Crypto Trading Bot — PAPER TRADING MODE")
    print("  Coins: BTC-GBP, ETH-GBP")
    print("  Strategy: Cautious RSI + Moving Average")
    print("=" * 55)

    state = load_state()
    log   = load_log()

    print(f"\n  Starting balance: £{state['cash_gbp']:.2f}")
    print(f"  Total trades so far: {state['total_trades']}\n")

    last_report_date   = None
    last_snapshot_date = None

    while True:
        now     = datetime.datetime.now(ZoneInfo("Europe/London"))
        now_str = now.strftime("%H:%M:%S")
        today   = now.date()

        # Midnight snapshot — records opening value for tomorrow's report
        if last_snapshot_date != today:
            prices_snap = {}
            for coin in COINS:
                p = fetch_price(coin)
                if p: prices_snap[coin] = p
            snap_value = get_portfolio_value(state, prices_snap)
            today_str = today.isoformat()
            # Save to Supabase (persistent) and local file (fallback)
            if DB_AVAILABLE and database.is_configured():
                database.save_daily_snapshot(today_str, snap_value)
            if REPORTER_AVAILABLE:
                reporter.save_opening_snapshot(snap_value)
            last_snapshot_date = today
            print(f"  [Snapshot] Opening value recorded: £{snap_value:.2f}")

        # 8am daily report
        if REPORTER_AVAILABLE and now.hour == 8 and last_report_date != today:
            prices_rep = {}
            for coin in COINS:
                p = fetch_price(coin)
                if p: prices_rep[coin] = p
            current_value = get_portfolio_value(state, prices_rep)
            reporter.run_daily_report(state, log, current_value, PAPER_TRADING)
            last_report_date = today

        print(f"\n[{now_str}] Checking market...")

        prices  = {}
        signals = {}

        for coin in COINS:
            print(f"\n  {coin}:")
            price = fetch_price(coin)
            if price is None:
                print(f"  Could not fetch price, skipping.")
                continue

            prices[coin] = price
            print(f"    Price: £{price:,.2f}")

            history = fetch_price_history(coin, days=30)
            if not history:
                print(f"    Could not fetch history, skipping.")
                continue

            signal, rsi, ma_s, ma_l = calculate_signal(history)
            coin_name = "BTC" if "BTC" in coin else "ETH"
            sentiment = fetch_news_sentiment(coin_name)

            print(f"    RSI: {rsi:.1f} | MA{MA_SHORT_PERIOD}: £{ma_s:,.0f} | MA{MA_LONG_PERIOD}: £{ma_l:,.0f}")
            print(f"    Signal: {signal} | News: {sentiment}")

            signals[coin] = {
                "signal": signal,
                "rsi": round(rsi, 1),
                "ma_short": round(ma_s, 2) if ma_s else None,
                "ma_long": round(ma_l, 2) if ma_l else None,
                "sentiment": sentiment,
                "price_gbp": round(price, 2)
            }

            # Only trade if news doesn't contradict the signal (extra caution)
            reason = f"RSI={rsi:.0f}, MA crossover, sentiment={sentiment}"

            if signal == "BUY" and sentiment != "negative":
                paper_buy(state, log, coin, price, reason)
            elif signal == "SELL" and sentiment != "positive":
                paper_sell(state, log, coin, price, reason)
            elif signal == "BUY" and sentiment == "negative":
                print(f"    → BUY signal blocked by negative news")
            elif signal == "SELL" and sentiment == "positive":
                print(f"    → SELL signal blocked by positive news")
            else:
                print(f"    → HOLDING (no strong signal or conflicting news)")

            time.sleep(2)  # Rate limiting between API calls

        # Save everything
        save_state(state)
        save_log(log)
        write_dashboard_data(state, log, prices, signals)

        total = get_portfolio_value(state, prices)
        profit = total - STARTING_BALANCE_GBP
        print(f"\n  Portfolio value: £{total:.2f} | P&L: £{profit:+.2f}")
        print(f"  Next check in {CHECK_INTERVAL // 60} minutes...")
        print(f"  (Open dashboard.html in your browser to see live stats)\n")

        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    run()

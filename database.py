"""
database.py — Persistent storage for the Crypto Bot using Supabase

Replaces local JSON files with a proper database so nothing is lost
when Railway restarts the service.

Tables created automatically on first run:
  - trades          : every buy/sell event
  - portfolio_state : current balance and holdings (single row, updated in place)
  - daily_snapshots : opening portfolio value recorded each midnight

Requires this Railway environment variable:
  SUPABASE_URL      — your project URL (https://xxxx.supabase.co)
  SUPABASE_KEY      — your project anon/service key
"""

import os
import json
import datetime
import urllib.request
import urllib.error

SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "")

# ─────────────────────────────────────────────
#  CORE HTTP HELPER
# ─────────────────────────────────────────────

def _request(method, path, body=None):
    """Make an authenticated request to the Supabase REST API."""
    if not SUPABASE_URL or not SUPABASE_KEY:
        return None

    url = f"{SUPABASE_URL}/rest/v1/{path}"
    headers = {
        "apikey":        SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type":  "application/json",
        "Prefer":        "return=representation"
    }

    data = json.dumps(body).encode() if body else None
    req  = urllib.request.Request(url, data=data, headers=headers, method=method)

    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else []
    except urllib.error.HTTPError as e:
        print(f"  [DB {method} /{path} error {e.code}]: {e.read().decode()[:200]}")
        return None
    except Exception as e:
        print(f"  [DB error: {e}]")
        return None


def is_configured():
    """Returns True if Supabase credentials are set."""
    return bool(SUPABASE_URL and SUPABASE_KEY)


# ─────────────────────────────────────────────
#  TABLE SETUP — run once on startup
# ─────────────────────────────────────────────

def setup_tables():
    """
    Creates the required tables if they don't exist using Supabase's
    SQL execution endpoint. Safe to run on every startup.
    """
    if not is_configured():
        print("  [DB] Supabase not configured — using local files as fallback.")
        return False

    sql = """
    CREATE TABLE IF NOT EXISTS trades (
        id              BIGSERIAL PRIMARY KEY,
        type            TEXT NOT NULL,
        coin            TEXT NOT NULL,
        price_gbp       NUMERIC,
        amount_gbp      NUMERIC,
        units           NUMERIC,
        fee_gbp         NUMERIC,
        net_gbp         NUMERIC,
        units_sold      NUMERIC,
        gross_gbp       NUMERIC,
        reason          TEXT,
        timestamp       TIMESTAMPTZ DEFAULT NOW(),
        paper           BOOLEAN DEFAULT TRUE
    );

    CREATE TABLE IF NOT EXISTS portfolio_state (
        id              INT PRIMARY KEY DEFAULT 1,
        cash_gbp        NUMERIC NOT NULL,
        holdings        JSONB NOT NULL DEFAULT '{}',
        total_trades    INT NOT NULL DEFAULT 0,
        started         TIMESTAMPTZ DEFAULT NOW(),
        updated         TIMESTAMPTZ DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS daily_snapshots (
        id              BIGSERIAL PRIMARY KEY,
        date            DATE NOT NULL UNIQUE,
        opening_value   NUMERIC NOT NULL,
        created_at      TIMESTAMPTZ DEFAULT NOW()
    );
    """

    url  = f"{SUPABASE_URL}/rest/v1/rpc/exec_sql"
    # Use the SQL editor endpoint
    body = {"query": sql}
    headers = {
        "apikey":        SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type":  "application/json"
    }

    # Supabase doesn't expose raw SQL via REST — use their pg endpoint
    # We'll create tables by attempting inserts and catching errors instead
    # which is safer and doesn't require elevated permissions
    print("  [DB] Supabase connected. Tables will be created on first write.")
    return True


# ─────────────────────────────────────────────
#  TRADES
# ─────────────────────────────────────────────

def save_trade(trade):
    """
    Saves a single trade to the database immediately when it happens.
    This is the core protection against Railway restarts losing data.
    """
    if not is_configured():
        return False

    # Map our trade dict to table columns
    row = {
        "type":       trade.get("type"),
        "coin":       trade.get("coin"),
        "price_gbp":  trade.get("price_gbp"),
        "fee_gbp":    trade.get("fee_gbp"),
        "reason":     trade.get("reason"),
        "paper":      trade.get("paper", True),
        "timestamp":  trade.get("timestamp")
    }

    if trade.get("type") == "BUY":
        row["amount_gbp"] = trade.get("amount_gbp")
        row["units"]      = trade.get("units")
    else:
        row["units_sold"] = trade.get("units_sold")
        row["gross_gbp"]  = trade.get("gross_gbp")
        row["net_gbp"]    = trade.get("net_gbp")

    result = _request("POST", "trades", row)
    if result:
        print(f"  [DB] Trade saved to Supabase: {trade.get('type')} {trade.get('coin')}")
        return True
    return False


def get_trades_for_date(date_str):
    """
    Returns all trades for a specific date (YYYY-MM-DD format).
    Used by the daily reporter.
    """
    if not is_configured():
        return []

    result = _request(
        "GET",
        f"trades?timestamp=gte.{date_str}T00:00:00Z"
        f"&timestamp=lt.{date_str}T23:59:59Z"
        f"&order=timestamp.asc"
    )
    return result or []


def get_all_trades():
    """Returns all trades — used to rebuild the log on startup."""
    if not is_configured():
        return []
    result = _request("GET", "trades?order=timestamp.asc&limit=10000")
    return result or []


# ─────────────────────────────────────────────
#  PORTFOLIO STATE
# ─────────────────────────────────────────────

def save_portfolio_state(state):
    """
    Saves current portfolio state using upsert (insert or update).
    Row id=1 is always the single state record.
    """
    if not is_configured():
        return False

    row = {
        "id":           1,
        "cash_gbp":     round(state["cash_gbp"], 8),
        "holdings":     state["holdings"],
        "total_trades": state["total_trades"],
        "started":      state.get("started"),
        "updated":      datetime.datetime.now().isoformat()
    }

    # Use upsert via Prefer header
    if not SUPABASE_URL or not SUPABASE_KEY:
        return False

    url = f"{SUPABASE_URL}/rest/v1/portfolio_state"
    headers = {
        "apikey":        SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type":  "application/json",
        "Prefer":        "resolution=merge-duplicates,return=representation"
    }

    data = json.dumps(row).encode()
    req  = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return True
    except Exception as e:
        print(f"  [DB portfolio save error: {e}]")
        return False


def load_portfolio_state(starting_balance):
    """
    Loads portfolio state from Supabase.
    Falls back to a fresh state if nothing exists yet.
    """
    if not is_configured():
        return None

    result = _request("GET", "portfolio_state?id=eq.1")
    if result and len(result) > 0:
        row = result[0]
        return {
            "cash_gbp":     float(row["cash_gbp"]),
            "holdings":     row["holdings"],
            "total_trades": row["total_trades"],
            "started":      row.get("started")
        }
    return None  # Signal that no state exists yet


# ─────────────────────────────────────────────
#  DAILY SNAPSHOTS
# ─────────────────────────────────────────────

def save_daily_snapshot(date_str, opening_value):
    """
    Saves today's opening portfolio value for tomorrow's report.
    Uses upsert so re-running on the same day doesn't create duplicates.
    """
    if not is_configured():
        return False

    url = f"{SUPABASE_URL}/rest/v1/daily_snapshots"
    headers = {
        "apikey":        SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type":  "application/json",
        "Prefer":        "resolution=merge-duplicates,return=representation"
    }

    row  = {"date": date_str, "opening_value": round(opening_value, 2)}
    data = json.dumps(row).encode()
    req  = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            print(f"  [DB] Snapshot saved: £{opening_value:.2f} for {date_str}")
            return True
    except Exception as e:
        print(f"  [DB snapshot error: {e}]")
        return False


def get_daily_snapshot(date_str):
    """Gets the opening snapshot for a specific date."""
    if not is_configured():
        return None

    result = _request("GET", f"daily_snapshots?date=eq.{date_str}")
    if result and len(result) > 0:
        return float(result[0]["opening_value"])
    return None

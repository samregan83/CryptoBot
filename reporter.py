"""
reporter.py — Daily report module for the Crypto Bot

Runs at 8am every day and:
  1. Logs the previous day's summary to Google Sheets
  2. Sends a formatted email report to your Gmail

Requires these Railway environment variables to be set:
  GMAIL_ADDRESS        — your Gmail address
  GMAIL_APP_PASSWORD   — your Gmail app password (16 chars, no spaces)
  GOOGLE_SHEET_ID      — the ID from your Google Sheet URL
  GOOGLE_CREDS_JSON    — the full contents of your service account JSON key
"""

import os
import json
import smtplib
import datetime
import urllib.request
import urllib.parse
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

# ─────────────────────────────────────────────
#  CONFIGURATION — set these as Railway env vars
# ─────────────────────────────────────────────

GMAIL_ADDRESS      = os.environ.get("GMAIL_ADDRESS", "")
GMAIL_APP_PASSWORD = os.environ.get("GMAIL_APP_PASSWORD", "")
GOOGLE_SHEET_ID    = os.environ.get("GOOGLE_SHEET_ID", "")
GOOGLE_CREDS_JSON  = os.environ.get("GOOGLE_CREDS_JSON", "")

STARTING_BALANCE   = 310.0  # Keep in sync with bot.py


# ─────────────────────────────────────────────
#  GOOGLE SHEETS — via Service Account REST API
# ─────────────────────────────────────────────

def get_google_token():
    """
    Gets a short-lived access token from Google using the service account
    credentials stored in the GOOGLE_CREDS_JSON environment variable.
    Uses RS256 JWT signing — no extra libraries needed.
    """
    try:
        import base64
        import hashlib
        import hmac
        import struct
        import time

        creds = json.loads(GOOGLE_CREDS_JSON)
        private_key_pem = creds["private_key"]
        client_email    = creds["client_email"]
        token_uri       = creds["token_uri"]

        now = int(time.time())
        header  = {"alg": "RS256", "typ": "JWT"}
        payload = {
            "iss":   client_email,
            "scope": "https://www.googleapis.com/auth/spreadsheets",
            "aud":   token_uri,
            "iat":   now,
            "exp":   now + 3600
        }

        def b64(data):
            return base64.urlsafe_b64encode(
                json.dumps(data).encode() if isinstance(data, dict) else data
            ).rstrip(b"=").decode()

        signing_input = f"{b64(header)}.{b64(payload)}".encode()

        # Sign with RSA private key using cryptography library
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding

        private_key = serialization.load_pem_private_key(
            private_key_pem.encode(), password=None
        )
        signature = private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
        jwt = f"{signing_input.decode()}.{b64(signature)}"

        # Exchange JWT for access token
        data = urllib.parse.urlencode({
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion":  jwt
        }).encode()

        req = urllib.request.Request(token_uri, data=data,
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read())["access_token"]

    except Exception as e:
        print(f"  [Google auth error: {e}]")
        return None


def ensure_sheet_headers(token):
    """
    Checks if the sheet has headers. If it's empty, writes the header row.
    """
    try:
        range_  = "Sheet1!A1:H1"
        url     = f"https://sheets.googleapis.com/v4/spreadsheets/{GOOGLE_SHEET_ID}/values/{urllib.parse.quote(range_)}"
        req     = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
            if data.get("values"):
                return  # Headers already exist

        # Write headers
        headers = [["Date", "Opening Value (£)", "Closing Value (£)",
                    "Day Change (£)", "Day Change (%)",
                    "Trades Today", "Running P&L (£)", "Notes"]]
        body    = json.dumps({"values": headers}).encode()
        url     = f"https://sheets.googleapis.com/v4/spreadsheets/{GOOGLE_SHEET_ID}/values/Sheet1!A1:H1?valueInputOption=USER_ENTERED"
        req     = urllib.request.Request(url, data=body, method="PUT",
                                         headers={"Authorization": f"Bearer {token}",
                                                  "Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10)
        print("  [Sheets] Header row written.")

    except Exception as e:
        print(f"  [Sheets header error: {e}]")


def append_to_sheet(token, row_data):
    """Appends one row of data to the Google Sheet."""
    try:
        url  = (f"https://sheets.googleapis.com/v4/spreadsheets/{GOOGLE_SHEET_ID}"
                f"/values/Sheet1!A:H:append?valueInputOption=USER_ENTERED&insertDataOption=INSERT_ROWS")
        body = json.dumps({"values": [row_data]}).encode()
        req  = urllib.request.Request(url, data=body, method="POST",
                                      headers={"Authorization": f"Bearer {token}",
                                               "Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10)
        print("  [Sheets] Row appended successfully.")
        return True
    except Exception as e:
        print(f"  [Sheets append error: {e}]")
        return False


def log_to_sheets(summary):
    """Main function to write yesterday's summary to Google Sheets."""
    if not GOOGLE_SHEET_ID or not GOOGLE_CREDS_JSON:
        print("  [Sheets] Credentials not configured — skipping.")
        return False

    print("  Logging to Google Sheets...")
    token = get_google_token()
    if not token:
        return False

    ensure_sheet_headers(token)

    yesterday = (datetime.date.today() - datetime.timedelta(days=1)).strftime("%d/%m/%Y")
    day_change = summary["close_value"] - summary["open_value"]
    day_pct    = (day_change / summary["open_value"] * 100) if summary["open_value"] else 0
    running_pl = summary["close_value"] - STARTING_BALANCE
    mode_note  = "Paper trading" if summary["paper_trading"] else "Live trading"
    trades_str = str(summary["trades_today"]) if summary["trades_today"] == 0 else f"{summary['trades_today']} trade(s)"

    row = [
        yesterday,
        round(summary["open_value"],  2),
        round(summary["close_value"], 2),
        round(day_change, 2),
        round(day_pct,    2),
        trades_str,
        round(running_pl, 2),
        mode_note
    ]

    return append_to_sheet(token, row)


# ─────────────────────────────────────────────
#  EMAIL — via Gmail SMTP
# ─────────────────────────────────────────────

def build_email_html(summary):
    """Builds a clean HTML email body."""
    yesterday  = (datetime.date.today() - datetime.timedelta(days=1)).strftime("%A, %d %B %Y")
    today_str  = datetime.date.today().strftime("%d %b %Y")
    running_pl = summary["close_value"] - STARTING_BALANCE
    day_change = summary["close_value"] - summary["open_value"]
    day_pct    = (day_change / summary["open_value"] * 100) if summary["open_value"] else 0

    pl_colour    = "#0F6E56" if running_pl    >= 0 else "#993C1D"
    day_colour   = "#0F6E56" if day_change    >= 0 else "#993C1D"
    pl_sign      = "+" if running_pl >= 0 else ""
    day_sign     = "+" if day_change >= 0 else ""

    # Build trades section
    if summary["trades_today"] == 0:
        trades_html = """
        <tr>
          <td colspan="4" style="padding:12px 16px;color:#888;font-style:italic;text-align:center;">
            No trades yesterday — market signals did not meet the cautious threshold
          </td>
        </tr>"""
    else:
        trades_html = ""
        for t in summary["trade_details"]:
            ttype  = t.get("type", "")
            coin   = t.get("coin", "").replace("-GBP", "")
            amt    = f"£{t.get('amount_gbp', t.get('net_gbp', 0)):.2f}"
            price  = f"£{t.get('price_gbp', 0):,.2f}"
            colour = "#0F6E56" if ttype == "BUY" else "#993C1D"
            trades_html += f"""
        <tr style="border-bottom:1px solid #eee;">
          <td style="padding:10px 16px;font-weight:bold;color:{colour};">{ttype}</td>
          <td style="padding:10px 16px;">{coin}</td>
          <td style="padding:10px 16px;">{price}</td>
          <td style="padding:10px 16px;">{amt}</td>
        </tr>"""

    mode_badge = ("⚠️ PAPER TRADING — no real money involved"
                  if summary["paper_trading"]
                  else "🟢 LIVE TRADING")

    html = f"""
<!DOCTYPE html>
<html>
<head><meta charset="UTF-8"></head>
<body style="margin:0;padding:0;background:#f4f4f4;font-family:Arial,sans-serif;">
  <div style="max-width:600px;margin:24px auto;background:#fff;border-radius:12px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,0.08);">

    <!-- Header -->
    <div style="background:#0F6E56;padding:28px 32px;">
      <div style="font-size:28px;margin-bottom:4px;">🤖</div>
      <div style="color:#fff;font-size:22px;font-weight:bold;">Crypto Bot Daily Report</div>
      <div style="color:#9FE1CB;font-size:14px;margin-top:4px;">{yesterday}</div>
      <div style="color:#9FE1CB;font-size:12px;margin-top:8px;padding:4px 10px;background:rgba(0,0,0,0.15);border-radius:20px;display:inline-block;">{mode_badge}</div>
    </div>

    <!-- Portfolio summary -->
    <div style="padding:24px 32px;">
      <div style="font-size:12px;color:#888;text-transform:uppercase;letter-spacing:0.06em;margin-bottom:16px;">Portfolio summary</div>
      <table width="100%" cellpadding="0" cellspacing="0">
        <tr>
          <td style="padding:0 8px 16px 0;" width="50%">
            <div style="background:#f8f8f8;border-radius:8px;padding:16px;">
              <div style="font-size:11px;color:#888;margin-bottom:4px;">Opening value</div>
              <div style="font-size:22px;font-weight:bold;color:#1a1a1a;">£{summary['open_value']:.2f}</div>
            </div>
          </td>
          <td style="padding:0 0 16px 8px;" width="50%">
            <div style="background:#f8f8f8;border-radius:8px;padding:16px;">
              <div style="font-size:11px;color:#888;margin-bottom:4px;">Closing value</div>
              <div style="font-size:22px;font-weight:bold;color:#1a1a1a;">£{summary['close_value']:.2f}</div>
            </div>
          </td>
        </tr>
        <tr>
          <td style="padding:0 8px 0 0;" width="50%">
            <div style="background:#f8f8f8;border-radius:8px;padding:16px;">
              <div style="font-size:11px;color:#888;margin-bottom:4px;">Day change</div>
              <div style="font-size:22px;font-weight:bold;color:{day_colour};">{day_sign}£{abs(day_change):.2f} ({day_sign}{day_pct:.2f}%)</div>
            </div>
          </td>
          <td style="padding:0 0 0 8px;" width="50%">
            <div style="background:#f8f8f8;border-radius:8px;padding:16px;">
              <div style="font-size:11px;color:#888;margin-bottom:4px;">Total P&amp;L since start</div>
              <div style="font-size:22px;font-weight:bold;color:{pl_colour};">{pl_sign}£{abs(running_pl):.2f}</div>
            </div>
          </td>
        </tr>
      </table>
    </div>

    <!-- Trades -->
    <div style="padding:0 32px 24px;">
      <div style="font-size:12px;color:#888;text-transform:uppercase;letter-spacing:0.06em;margin-bottom:12px;">
        Trades yesterday ({summary['trades_today']})
      </div>
      <table width="100%" cellpadding="0" cellspacing="0" style="border:1px solid #eee;border-radius:8px;overflow:hidden;">
        <tr style="background:#f8f8f8;">
          <th style="padding:10px 16px;text-align:left;font-size:12px;color:#888;font-weight:normal;">Type</th>
          <th style="padding:10px 16px;text-align:left;font-size:12px;color:#888;font-weight:normal;">Coin</th>
          <th style="padding:10px 16px;text-align:left;font-size:12px;color:#888;font-weight:normal;">Price</th>
          <th style="padding:10px 16px;text-align:left;font-size:12px;color:#888;font-weight:normal;">Amount</th>
        </tr>
        {trades_html}
      </table>
    </div>

    <!-- Footer -->
    <div style="padding:16px 32px;background:#f8f8f8;border-top:1px solid #eee;">
      <div style="font-size:12px;color:#aaa;text-align:center;">
        Starting balance: £{STARTING_BALANCE:.2f} &nbsp;|&nbsp; Report generated {today_str} at 08:00
        <br>This is an automated report from your Crypto Bot running on Railway.
      </div>
    </div>

  </div>
</body>
</html>"""
    return html


def send_email(summary):
    """Sends the daily report email via Gmail SMTP."""
    if not GMAIL_ADDRESS or not GMAIL_APP_PASSWORD:
        print("  [Email] Gmail credentials not configured — skipping.")
        return False

    print("  Sending email report...")
    yesterday = (datetime.date.today() - datetime.timedelta(days=1)).strftime("%d %b %Y")
    running_pl = summary["close_value"] - STARTING_BALANCE
    sign = "+" if running_pl >= 0 else ""

    subject = f"🤖 Crypto Bot Daily Report — {yesterday} | P&L: {sign}£{running_pl:.2f}"

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"]    = GMAIL_ADDRESS
    msg["To"]      = GMAIL_ADDRESS

    # Plain text fallback
    plain = (
        f"Crypto Bot Daily Report — {yesterday}\n"
        f"{'='*40}\n"
        f"Opening value:  £{summary['open_value']:.2f}\n"
        f"Closing value:  £{summary['close_value']:.2f}\n"
        f"Day change:     £{summary['close_value'] - summary['open_value']:+.2f}\n"
        f"Running P&L:    £{running_pl:+.2f}\n"
        f"Trades today:   {summary['trades_today']}\n"
    )

    msg.attach(MIMEText(plain, "plain"))
    msg.attach(MIMEText(build_email_html(summary), "html"))

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
            server.sendmail(GMAIL_ADDRESS, GMAIL_ADDRESS, msg.as_string())
        print("  [Email] Report sent successfully.")
        return True
    except Exception as e:
        print(f"  [Email error: {e}]")
        return False


# ─────────────────────────────────────────────
#  DAILY SNAPSHOT TRACKING
# ─────────────────────────────────────────────

SNAPSHOT_FILE = "daily_snapshot.json"


def save_opening_snapshot(portfolio_value):
    """Called at midnight to record the day's opening value."""
    snapshot = {
        "date":          datetime.date.today().isoformat(),
        "opening_value": round(portfolio_value, 2)
    }
    with open(SNAPSHOT_FILE, "w") as f:
        json.dump(snapshot, f)


def load_opening_snapshot():
    """Loads yesterday's opening snapshot."""
    if not os.path.exists(SNAPSHOT_FILE):
        return None
    with open(SNAPSHOT_FILE, "r") as f:
        return json.load(f)


# ─────────────────────────────────────────────
#  MAIN REPORT RUNNER
# ─────────────────────────────────────────────

def run_daily_report(state, log, current_portfolio_value, paper_trading=True):
    """
    Called by bot.py at 8am each day.
    Compiles yesterday's summary, logs to Sheets, sends email.
    Reads from Supabase if available — immune to Railway restarts.
    """
    print("\n" + "="*55)
    print("  📊 Running daily report...")
    print("="*55)

    yesterday_str = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()

    # Get yesterday's trades — prefer Supabase (survives restarts)
    try:
        import database
        if database.is_configured():
            yesterday_trades = database.get_trades_for_date(yesterday_str)
            print(f"  [DB] Loaded {len(yesterday_trades)} trades from Supabase for report.")
        else:
            raise ImportError("not configured")
    except Exception:
        # Fall back to local log
        yesterday_trades = [
            t for t in log
            if t.get("timestamp", "").startswith(yesterday_str)
        ]

    # Get opening value — prefer Supabase snapshot
    try:
        import database
        if database.is_configured():
            db_snap = database.get_daily_snapshot(yesterday_str)
            open_value = db_snap if db_snap else STARTING_BALANCE
        else:
            raise ImportError("not configured")
    except Exception:
        snapshot   = load_opening_snapshot()
        open_value = snapshot["opening_value"] if snapshot else STARTING_BALANCE

    close_value  = round(current_portfolio_value, 2)

    summary = {
        "date":          yesterday_str,
        "open_value":    open_value,
        "close_value":   close_value,
        "trades_today":  len(yesterday_trades),
        "trade_details": yesterday_trades,
        "paper_trading": paper_trading
    }

    # Log to Google Sheets
    sheets_ok = log_to_sheets(summary)

    # Send email
    email_ok = send_email(summary)

    # Save today's opening snapshot for tomorrow's report
    save_opening_snapshot(current_portfolio_value)

    print(f"  Report complete. Sheets: {'OK' if sheets_ok else 'FAILED'} | Email: {'OK' if email_ok else 'FAILED'}")
    print("="*55 + "\n")

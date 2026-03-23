"""
server.py — Railway wrapper for the Crypto Bot

Railway needs a web server to keep a process alive.
This file runs the bot in a background thread AND serves
the dashboard as a proper web page — all in one process.
"""

import threading
import json
import os
from flask import Flask, send_file, jsonify
import bot  # imports your bot.py

app = Flask(__name__)

# ── Dashboard routes ──────────────────────────────────────

@app.route("/")
def index():
    return send_file("dashboard.html")

@app.route("/dashboard.html")
def dashboard():
    return send_file("dashboard.html")

@app.route("/dashboard_data.json")
def data():
    if os.path.exists("dashboard_data.json"):
        with open("dashboard_data.json", "r") as f:
            return app.response_class(
                response=f.read(),
                status=200,
                mimetype="application/json"
            )
    return jsonify({"error": "Bot hasn't run yet — check back in 60 seconds"}), 404

@app.route("/health")
def health():
    return jsonify({"status": "ok", "bot": "running"})

# ── Bot thread ────────────────────────────────────────────

def run_bot():
    """Run the trading bot in a background thread."""
    bot.run()

if __name__ == "__main__":
    # Start bot in background thread
    bot_thread = threading.Thread(target=run_bot, daemon=True)
    bot_thread.start()
    print("Bot thread started.")

    # Start Flask web server (Railway needs this to stay alive)
    port = int(os.environ.get("PORT", 8080))
    print(f"Dashboard available on port {port}")
    app.run(host="0.0.0.0", port=port)

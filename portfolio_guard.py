#!/usr/bin/env python3
"""
portfolio_guard.py — Portfolio-Level Kill-Switch + BTC-Crash-Detector
======================================================================
Läuft als eigener Prozess parallel zu den Bots. Überwacht:
  1) Kombinierten Portfolio-Drawdown aller Paper-Bots
  2) BTC 1h Flash-Crash (< -5%)
  3) Gesamten Tagesverlust

Bei Trigger:
  - Stoppt ALLE Paper-Bots via pkill
  - Schreibt Emergency-Log
  - Cool-down-Period (30 Min) bevor Resume möglich

Usage:
  python3 portfolio_guard.py              # normale Überwachung
  python3 portfolio_guard.py --dry-run    # zeigt nur, killt nicht
  python3 portfolio_guard.py --status     # Portfolio-Snapshot und beenden
"""
from __future__ import annotations
import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from datetime import datetime, date, timedelta

import ccxt


BASE = Path(__file__).parent
GUARD_DIR = BASE / "logs" / "guard"
GUARD_DIR.mkdir(parents=True, exist_ok=True)
EMERGENCY_LOG = GUARD_DIR / "emergency.log"
STATE_FILE = GUARD_DIR / "guard_state.json"

# ────────────────────────────────────────────────────────────────────
# Configuration (edit these to tune)

PAPER_BOTS = [
    "bybit-grid-bot",
    "bybit-grid-fib",
    "bybit-grid-trend",
    "bybit-grid-atr",
    "bybit-grid-log",
    "bybit-grid-bb",
    "bybit-grid-rsi",
    "bybit-grid-regime",
    "bybit-grid-paired",
    "bybit-grid-funding",
    "bybit-grid-anticorr",
]

# Threshold: trigger kill-switch
MAX_COMBINED_DRAWDOWN_USD = 800.0     # Wenn kombinierter Unreal+Real-DD > $800
MAX_COMBINED_DRAWDOWN_PCT = 8.0       # Oder > 8% vom Peak
MAX_DAILY_LOSS_USD = 300.0            # Kombiniert in einem Kalendertag

# BTC Flash-Crash
BTC_SYMBOL = "BTC/USDT:USDT"
BTC_CRASH_PCT_1H = -5.0               # BTC -5% in 1h → pausieren
BTC_CRASH_PCT_4H = -10.0              # BTC -10% in 4h → pausieren

# Cool-down after trigger (don't spam restart)
COOLDOWN_MINUTES = 30

# Monitoring
CHECK_INTERVAL = 60                   # Sekunden zwischen Checks


# ────────────────────────────────────────────────────────────────────
# Helpers

def log(msg: str, emergency: bool = False):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"{ts} | {msg}"
    print(line)
    if emergency:
        with open(EMERGENCY_LOG, "a") as f:
            f.write(line + "\n")


def load_bot_state(bot_dir: str) -> dict:
    """Load combined state info for a single bot."""
    import glob
    base = BASE / bot_dir / "data"
    if not base.exists():
        return {"balance": 0, "realized": 0, "today": 0, "trades": 0}

    balance = 0.0
    realized = 0.0
    today = 0.0
    trades = 0
    today_str = date.today().isoformat()

    # Prefer per-asset files
    per = sorted(glob.glob(str(base / "grid_state_*.json")))
    per = [p for p in per if not p.endswith("grid_state.json")]

    files = per if per else [str(base / "grid_state.json")]
    for f in files:
        if not Path(f).exists():
            continue
        try:
            with open(f) as fh:
                d = json.load(fh)
        except (json.JSONDecodeError, OSError):
            continue
        balance += d.get("balance", 0)
        realized += d.get("realized_pnl", 0)
        # today PnL: sum completed_trades timestamped today
        for t in d.get("completed_trades", []):
            ts = t.get("timestamp", "")
            if ts.startswith(today_str):
                today += t.get("pnl", 0) or 0
            trades += 1
    return {"balance": balance, "realized": realized, "today": today, "trades": trades}


def portfolio_snapshot() -> dict:
    """Sum across all paper bots."""
    total = {"balance": 0, "realized": 0, "today": 0, "trades": 0, "bots": {}}
    for b in PAPER_BOTS:
        s = load_bot_state(b)
        total["bots"][b] = s
        total["balance"] += s["balance"]
        total["realized"] += s["realized"]
        total["today"] += s["today"]
        total["trades"] += s["trades"]
    return total


def btc_change_pct(exchange, hours: int) -> float | None:
    """Percent change of BTC over last N hours."""
    try:
        ohlcv = exchange.fetch_ohlcv(BTC_SYMBOL, "1h", limit=hours + 2)
        if len(ohlcv) < hours:
            return None
        start = ohlcv[-hours][1]  # open of N hours ago
        now = ohlcv[-1][4]        # current close
        return (now - start) / start * 100
    except Exception as e:
        log(f"⚠️ BTC price fetch failed: {e}")
        return None


def get_bot_pids() -> dict:
    """Returns {bot_dir: pid} for all running paper bot processes."""
    pids = {}
    try:
        out = subprocess.check_output(["pgrep", "-fl", "python3.*bot.py"],
                                      text=True, stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError:
        return pids
    for line in out.splitlines():
        parts = line.split(None, 1)
        if not parts:
            continue
        pid = parts[0]
        # Get cwd
        try:
            cwd = subprocess.check_output(["lsof", "-p", pid, "-a", "-d", "cwd", "-Fn"],
                                          text=True, stderr=subprocess.DEVNULL)
            for cl in cwd.splitlines():
                if cl.startswith("n"):
                    path = cl[1:]
                    for b in PAPER_BOTS:
                        if path.endswith(b):
                            pids[b] = int(pid)
                            break
        except subprocess.CalledProcessError:
            continue
    return pids


def kill_all_paper_bots(dry_run: bool = False) -> list[str]:
    """Kill all running paper bot processes. Returns list of killed bots."""
    pids = get_bot_pids()
    killed = []
    for bot, pid in pids.items():
        if dry_run:
            log(f"  [DRY-RUN] would kill {bot} (PID {pid})")
            killed.append(bot)
        else:
            try:
                os.kill(pid, signal.SIGTERM)
                time.sleep(0.5)
                # Force if still alive
                try:
                    os.kill(pid, 0)
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                killed.append(bot)
                log(f"  ✅ Killed {bot} (PID {pid})", emergency=True)
            except ProcessLookupError:
                pass
    return killed


# ────────────────────────────────────────────────────────────────────
# Guard State (for peak/cooldown tracking)

def load_state() -> dict:
    if not STATE_FILE.exists():
        return {"peak_balance": 0, "last_trigger": None, "trigger_count": 0}
    try:
        return json.loads(STATE_FILE.read_text())
    except (json.JSONDecodeError, OSError):
        return {"peak_balance": 0, "last_trigger": None, "trigger_count": 0}


def save_state(state: dict):
    STATE_FILE.write_text(json.dumps(state, indent=2))


def in_cooldown(state: dict) -> bool:
    lt = state.get("last_trigger")
    if not lt:
        return False
    try:
        last = datetime.fromisoformat(lt)
    except ValueError:
        return False
    return (datetime.now() - last).total_seconds() < COOLDOWN_MINUTES * 60


# ────────────────────────────────────────────────────────────────────
# Main checks

def check_triggers(snap: dict, state: dict, exchange) -> list[str]:
    """Return list of triggered reasons (empty = all OK)."""
    triggers = []
    combined = snap["balance"]  # current total balance across all bots

    # Update peak
    if combined > state.get("peak_balance", 0):
        state["peak_balance"] = combined

    peak = state.get("peak_balance", 0)
    drawdown_usd = peak - combined
    drawdown_pct = (drawdown_usd / peak * 100) if peak > 0 else 0

    # Trigger 1: Combined drawdown
    if drawdown_usd > MAX_COMBINED_DRAWDOWN_USD:
        triggers.append(f"Combined drawdown ${drawdown_usd:.2f} > ${MAX_COMBINED_DRAWDOWN_USD}")
    if drawdown_pct > MAX_COMBINED_DRAWDOWN_PCT:
        triggers.append(f"Drawdown {drawdown_pct:.1f}% > {MAX_COMBINED_DRAWDOWN_PCT}%")

    # Trigger 2: Today's combined loss
    if snap["today"] < -MAX_DAILY_LOSS_USD:
        triggers.append(f"Today PnL ${snap['today']:.2f} < -${MAX_DAILY_LOSS_USD}")

    # Trigger 3: BTC Flash-Crash
    btc_1h = btc_change_pct(exchange, 1)
    if btc_1h is not None and btc_1h < BTC_CRASH_PCT_1H:
        triggers.append(f"BTC 1h crash {btc_1h:+.2f}% < {BTC_CRASH_PCT_1H}%")
    btc_4h = btc_change_pct(exchange, 4)
    if btc_4h is not None and btc_4h < BTC_CRASH_PCT_4H:
        triggers.append(f"BTC 4h crash {btc_4h:+.2f}% < {BTC_CRASH_PCT_4H}%")

    return triggers


def print_status(snap: dict, state: dict, exchange):
    peak = state.get("peak_balance", 0)
    combined = snap["balance"]
    dd_usd = max(0, peak - combined)
    dd_pct = (dd_usd / peak * 100) if peak > 0 else 0

    btc_1h = btc_change_pct(exchange, 1)
    btc_4h = btc_change_pct(exchange, 4)

    print("\n" + "═" * 80)
    print("  🛡️  PORTFOLIO GUARD — STATUS")
    print("═" * 80)
    print(f"  Total Balance:       ${combined:,.2f}")
    print(f"  Peak Balance:        ${peak:,.2f}")
    print(f"  Current Drawdown:    ${dd_usd:,.2f} ({dd_pct:.2f}%)")
    print(f"  Today PnL:           ${snap['today']:+,.2f}")
    print(f"  Realized (all-time): ${snap['realized']:+,.2f}")
    print(f"  Trades:              {snap['trades']}")
    print()
    print(f"  BTC 1h change:       {btc_1h:+.2f}% " if btc_1h is not None else "  BTC 1h: ?")
    print(f"  BTC 4h change:       {btc_4h:+.2f}% " if btc_4h is not None else "  BTC 4h: ?")
    print()
    print(f"  Thresholds:")
    print(f"    Max DD USD:        ${MAX_COMBINED_DRAWDOWN_USD}")
    print(f"    Max DD %:          {MAX_COMBINED_DRAWDOWN_PCT}%")
    print(f"    Max Daily Loss:    ${MAX_DAILY_LOSS_USD}")
    print(f"    BTC 1h crash:      {BTC_CRASH_PCT_1H}%")
    print(f"    BTC 4h crash:      {BTC_CRASH_PCT_4H}%")
    print()
    # Per-bot summary
    print(f"  {'Bot':<28}{'Balance':>12}{'Today':>10}")
    print("  " + "─" * 52)
    for b, s in snap["bots"].items():
        print(f"  {b:<28}${s['balance']:>10.2f}${s['today']:>+8.2f}")
    print("═" * 80)

    if in_cooldown(state):
        last = datetime.fromisoformat(state["last_trigger"])
        rem = (last + timedelta(minutes=COOLDOWN_MINUTES) - datetime.now()).total_seconds() / 60
        print(f"\n  ⏳ COOLDOWN active: {rem:.1f} min remaining\n")


def trigger_emergency_stop(reasons: list[str], state: dict, dry_run: bool):
    log("🚨 " + "=" * 60, emergency=True)
    log("🚨 EMERGENCY STOP TRIGGERED", emergency=True)
    for r in reasons:
        log(f"🚨   → {r}", emergency=True)
    log("🚨 " + "=" * 60, emergency=True)

    killed = kill_all_paper_bots(dry_run=dry_run)
    log(f"🚨 Stopped {len(killed)} bots: {', '.join(killed) if killed else '(none running)'}",
        emergency=True)

    if not dry_run:
        state["last_trigger"] = datetime.now().isoformat()
        state["trigger_count"] = state.get("trigger_count", 0) + 1
        save_state(state)

    log(f"⏳ Cooldown: {COOLDOWN_MINUTES} min. To resume: restart bots manually.",
        emergency=True)


# ────────────────────────────────────────────────────────────────────
# Main

def main():
    ap = argparse.ArgumentParser(description="Portfolio Guard — Kill-Switch & Crash-Detector")
    ap.add_argument("--status", action="store_true", help="Status anzeigen und beenden")
    ap.add_argument("--dry-run", action="store_true",
                    help="Kein Killen, nur loggen was passieren würde")
    ap.add_argument("--reset-peak", action="store_true",
                    help="Peak-Balance auf aktuellen Wert zurücksetzen")
    args = ap.parse_args()

    exchange = ccxt.bybit({
        "enableRateLimit": True,
        "options": {"defaultType": "swap"},
    })
    exchange.load_markets()

    state = load_state()

    if args.reset_peak:
        snap = portfolio_snapshot()
        state["peak_balance"] = snap["balance"]
        save_state(state)
        log(f"✅ Peak reset to ${snap['balance']:.2f}")
        return

    if args.status:
        snap = portfolio_snapshot()
        print_status(snap, state, exchange)
        return

    log(f"🛡️  Portfolio Guard started {'(DRY-RUN)' if args.dry_run else ''}")
    log(f"   Monitoring {len(PAPER_BOTS)} paper bots every {CHECK_INTERVAL}s")

    try:
        while True:
            snap = portfolio_snapshot()

            if in_cooldown(state):
                log(f"⏳ Cooldown active — skipping checks")
            else:
                reasons = check_triggers(snap, state, exchange)
                save_state(state)  # persist peak

                if reasons:
                    trigger_emergency_stop(reasons, state, args.dry_run)
                else:
                    peak = state.get("peak_balance", 0)
                    dd = max(0, peak - snap["balance"])
                    log(f"✓ OK | Balance ${snap['balance']:.2f} | "
                        f"Today ${snap['today']:+.2f} | DD ${dd:.2f}")

            time.sleep(CHECK_INTERVAL)
    except KeyboardInterrupt:
        log("🛡️  Portfolio Guard stopped.")


if __name__ == "__main__":
    main()

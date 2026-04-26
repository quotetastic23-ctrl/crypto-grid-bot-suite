#!/usr/bin/env python3
"""
grid_common/runner.py — Generic Grid Bot Runner
================================================
Reusable bot runner for all grid-bot variants.
Each variant just defines a custom engine class and calls run_bot().
"""

import sys
import json
import time
import logging
from pathlib import Path
from datetime import datetime
from dataclasses import asdict


def run_bot(engine_class, bot_name: str = "Grid Bot", emoji: str = "📊"):
    """
    Generic bot runner.
    engine_class: subclass of GridEngine
    """
    cwd = Path.cwd()
    cfg_path = cwd / "config.json"
    if not cfg_path.exists():
        print(f"❌ config.json not found in {cwd}")
        sys.exit(1)

    with open(cfg_path, encoding="utf-8") as f:
        cfg = json.load(f)

    scan_interval = cfg.get("scan_interval", 5)
    data_dir = cwd / "data"
    data_dir.mkdir(exist_ok=True)

    log = logging.getLogger(bot_name)
    log.setLevel(logging.DEBUG)
    fh = logging.FileHandler(data_dir / "grid.log")
    fh.setFormatter(logging.Formatter("%(asctime)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
    ch = logging.StreamHandler()
    ch.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(fh)
    log.addHandler(ch)

    def logp(msg=""):
        log.info(msg)

    paper = cfg.get("mode", "paper") != "live"
    symbols = cfg.get("symbols", [])
    balance_per = cfg.get("balance", 1000.0) / max(len(symbols), 1)

    engines = {}
    for sym in symbols:
        sym_cfg = dict(cfg)
        sym_cfg["symbol"] = sym
        sym_cfg["balance"] = balance_per
        engines[sym] = engine_class(sym_cfg)

    # Banner
    logp(f"\n{'='*55}")
    logp(f"  {emoji} {bot_name.upper()} — {len(engines)} ASSETS")
    logp(f"{'='*55}")
    logp(f"  Mode:       {'📝 PAPER' if paper else '🔴 LIVE'}")
    for sym, e in engines.items():
        coin = sym.split("/")[0]
        t = e.get_ticker()
        p = t.get("last", 0) if t else 0
        logp(f"  {coin:>6}:     ${p:,.4f}  (${e.balance:.0f})")
    logp(f"  Leverage:   {cfg.get('leverage', 4)}x")
    logp(f"{'='*55}\n")

    # Setup
    ok = 0
    for sym, e in engines.items():
        coin = sym.split("/")[0]
        logp(f"  🔧 Setting up {coin}...")
        try:
            if e.setup_grid():
                ok += 1
        except Exception as ex:
            logp(f"  ❌ {coin} setup failed: {ex}")

    if ok == 0:
        logp("❌ No grids active, exiting.")
        return
    logp(f"\n  ✅ {ok}/{len(engines)} grids active\n")
    logp(f"🚀 {bot_name} running — scan every {scan_interval}s\n")

    def save_aggregate():
        all_trades = []
        total_realized = 0
        total_balance = 0
        total_fills = 0
        total_today = 0
        for sym, e in engines.items():
            coin = sym.split("/")[0]
            for t in e.completed_trades:
                td = asdict(t)
                td["symbol"] = coin
                all_trades.append(td)
            total_realized += e.realized_pnl
            total_balance += e.balance
            total_fills += e.fills_today
            total_today += e.today_pnl
        agg = {
            "balance": total_balance,
            "realized_pnl": total_realized,
            "today_pnl": total_today,
            "fills_today": total_fills,
            "completed_trades": all_trades,
            "grid_levels": [],
            "open_positions": [],
            "open_shorts": [],
        }
        with open(data_dir / "grid_state.json", "w") as f:
            json.dump(agg, f, indent=2)

    def totals():
        r = u = b = 0
        trades = fills = 0
        for e in engines.values():
            t = e.get_ticker()
            p = t.get("last", 0) if t else 0
            s = e.get_status(p)
            r += s.get("realized_pnl", 0)
            u += s.get("unrealized_pnl", 0)
            b += e.balance
            trades += len(e.completed_trades)
            fills += e.fills_today
        return r, u, b, trades, fills

    tc = 0
    try:
        while True:
            for sym, e in engines.items():
                coin = sym.split("/")[0]
                t = e.get_ticker()
                if not t:
                    continue
                price = t.get("last", 0)
                okr, _ = e.check_risk(price)
                if not okr:
                    continue
                # Allow engine to veto fills via should_trade() hook (optional)
                if hasattr(e, "should_trade") and not e.should_trade(price):
                    continue
                for ev in e.check_fills(price):
                    logp(f"  [{coin}] {ev}")
                if e.needs_rebalance(price):
                    logp(f"  [{coin}] 🔄 Rebalance @ ${price:,.4f}")
                    e.rebalance()

            save_aggregate()
            tc += 1
            if tc % 12 == 0:
                r, u, b, t, f = totals()
                logp(f"  [{datetime.now().strftime('%H:%M:%S')}] "
                     f"Bal: ${b:.2f} | Real: ${r:+.4f} | Unreal: ${u:+.4f} | "
                     f"Trades: {t} | Fills: {f}")
            time.sleep(scan_interval)
    except KeyboardInterrupt:
        for e in engines.values():
            e._save_state()
        logp(f"\n  Stopping {bot_name}...\n")

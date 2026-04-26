#!/usr/bin/env python3
"""
bot.py — Trend-Adaptive Grid Bot
=================================
Asymmetric grid that shifts with EMA trend.
Paper trading mode.
"""

import sys
import json
import time
import logging
from pathlib import Path
from datetime import datetime
from dataclasses import asdict
from trend_engine import TrendGridEngine


CONFIG_FILE = Path("config.json")
if not CONFIG_FILE.exists():
    print("❌ config.json not found!")
    sys.exit(1)

with open(CONFIG_FILE, encoding="utf-8") as f:
    cfg = json.load(f)

SCAN_INTERVAL = cfg.get("scan_interval", 5)

Path("data").mkdir(exist_ok=True)
log = logging.getLogger("trend-grid")
log.setLevel(logging.DEBUG)
_fh = logging.FileHandler("data/grid.log")
_fh.setFormatter(logging.Formatter("%(asctime)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
_ch = logging.StreamHandler()
_ch.setFormatter(logging.Formatter("%(message)s"))
log.addHandler(_fh)
log.addHandler(_ch)


def print(msg="", **kw):
    log.info(msg)


class TrendGridBot:
    def __init__(self):
        self.paper = cfg.get("mode", "paper") != "live"
        symbols = cfg.get("symbols", [])
        balance_per = cfg.get("balance", 1000.0) / len(symbols)

        self.engines = {}
        for sym in symbols:
            sym_cfg = dict(cfg)
            sym_cfg["symbol"] = sym
            sym_cfg["balance"] = balance_per
            self.engines[sym] = TrendGridEngine(sym_cfg)

        self._banner()

    def _banner(self):
        print(f"\n{'='*55}")
        print(f"  📈 TREND-ADAPTIVE GRID BOT — {len(self.engines)} ASSETS")
        print(f"{'='*55}")
        print(f"  Mode:       {'📝 PAPER' if self.paper else '🔴 LIVE'}")
        for sym, e in self.engines.items():
            coin = sym.split("/")[0]
            t = e.get_ticker()
            p = t.get("last", 0) if t else 0
            print(f"  {coin:>6}:     ${p:,.4f}  (${e.balance:.0f})")
        print(f"  Leverage:   {cfg.get('leverage', 4)}x")
        print(f"  EMA:        {cfg['grid']['ema_period']} | Bias max: {cfg['grid']['trend_bias_max']}")
        print(f"{'='*55}\n")

    def start(self):
        ok = 0
        for sym, e in self.engines.items():
            coin = sym.split("/")[0]
            print(f"  🔧 Setting up {coin} trend-grid...")
            if e.setup_grid():
                bias = getattr(e, "_last_bias", 0)
                arrow = "📈" if bias > 0.2 else "📉" if bias < -0.2 else "↔️"
                print(f"     {arrow} Bias: {bias:+.2f} | Range: ${e.grid_lower:.4f}-${e.grid_upper:.4f}")
                ok += 1
        print(f"\n  ✅ {ok}/{len(self.engines)} trend-grids active")
        return ok > 0

    def tick(self):
        for sym, e in self.engines.items():
            coin = sym.split("/")[0]
            t = e.get_ticker()
            if not t:
                continue
            price = t.get("last", 0)
            ok, _ = e.check_risk(price)
            if not ok:
                continue
            for ev in e.check_fills(price):
                print(f"  [{coin}] {ev}")
            if e.needs_rebalance(price):
                print(f"  [{coin}] 🔄 Rebalance @ ${price:,.4f}")
                e.rebalance()
                bias = getattr(e, "_last_bias", 0)
                arrow = "📈" if bias > 0.2 else "📉" if bias < -0.2 else "↔️"
                print(f"  [{coin}] {arrow} New bias: {bias:+.2f}")

    def _save_aggregate(self):
        all_trades = []
        total_realized = 0
        total_balance = 0
        total_fills = 0
        total_today = 0
        for sym, e in self.engines.items():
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
        with open(Path("data") / "grid_state.json", "w") as f:
            json.dump(agg, f, indent=2)

    def _totals(self):
        r = u = b = 0
        trades = fills = 0
        for e in self.engines.values():
            t = e.get_ticker()
            p = t.get("last", 0) if t else 0
            s = e.get_status(p)
            r += s.get("realized_pnl", 0)
            u += s.get("unrealized_pnl", 0)
            b += e.balance
            trades += len(e.completed_trades)
            fills += e.fills_today
        return r, u, b, trades, fills

    def run(self):
        if not self.start():
            return
        print(f"\n🚀 Trend Grid running — scanning every {SCAN_INTERVAL}s\n")
        tc = 0
        try:
            while True:
                self.tick()
                self._save_aggregate()
                tc += 1
                if tc % 12 == 0:
                    r, u, b, t, f = self._totals()
                    print(f"  [{datetime.now().strftime('%H:%M:%S')}] Bal: ${b:.2f} | "
                          f"Real: ${r:+.4f} | Unreal: ${u:+.4f} | Trades: {t} | Fills: {f}")
                time.sleep(SCAN_INTERVAL)
        except KeyboardInterrupt:
            for e in self.engines.values():
                e._save_state()
            print("\n  Stopping trend grid bot...")


if __name__ == "__main__":
    TrendGridBot().run()

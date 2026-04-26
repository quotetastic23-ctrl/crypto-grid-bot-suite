#!/usr/bin/env python3
"""
bot.py — Bybit Grid Trading Bot
=================================
Auto-range grid bot that profits from sideways price movement.
Paper trading mode by default.
"""

import sys
import json
import time
import logging
from pathlib import Path
from datetime import datetime
from dataclasses import asdict
from grid_engine import GridEngine


# Load config
CONFIG_FILE = Path("config.json")
if not CONFIG_FILE.exists():
    print("❌ config.json not found!")
    sys.exit(1)

with open(CONFIG_FILE, encoding="utf-8") as f:
    cfg = json.load(f)

SCAN_INTERVAL = cfg.get("scan_interval", 5)

# Logging — writes to data/grid.log + terminal
Path("data").mkdir(exist_ok=True)
log = logging.getLogger("grid-bot")
log.setLevel(logging.DEBUG)
_fh = logging.FileHandler("data/grid.log")
_fh.setFormatter(logging.Formatter("%(asctime)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
_ch = logging.StreamHandler()
_ch.setFormatter(logging.Formatter("%(message)s"))
log.addHandler(_fh)
log.addHandler(_ch)

def print(msg="", **kw):
    log.info(msg)


class GridBot:
    """Bybit Multi-Symbol Grid Trading Bot"""

    def __init__(self):
        # Guard: refuse to start live without API credentials
        if cfg.get("mode") == "live":
            if not cfg.get("bybit_api_key") or not cfg.get("bybit_api_secret"):
                print("\n  ❌ LIVE MODE requires bybit_api_key + bybit_api_secret in config.json")
                sys.exit(1)
        self.paper = cfg.get("mode", "paper") != "live"
        symbols = cfg.get("symbols", [cfg.get("symbol", "SOL/USDT:USDT")])
        balance_per = cfg.get("balance", 500.0) / len(symbols)

        # Create one engine per symbol
        # allocation_factor ensures _sync_balance() doesn't over-leverage in multi-symbol setups
        alloc = 1.0 / len(symbols)
        self.engines = {}
        for sym in symbols:
            sym_cfg = dict(cfg)
            sym_cfg["symbol"] = sym
            sym_cfg["balance"] = balance_per
            sym_cfg["_allocation_factor"] = alloc
            engine = GridEngine(sym_cfg)
            self.engines[sym] = engine

        self._print_banner()

    def _print_banner(self):
        print(f"\n{'='*55}")
        print(f"  BYBIT GRID BOT — {len(self.engines)} ASSETS")
        print(f"{'='*55}")
        print(f"  Mode:       {'📝 PAPER' if self.paper else '🔴 LIVE'}")
        for sym, engine in self.engines.items():
            coin = sym.split("/")[0]
            ticker = engine.get_ticker()
            price = ticker.get("last", 0) if ticker else 0
            print(f"  {coin:>6}:     ${price:,.4f}  (${engine.balance:.0f})")
        print(f"  Leverage:   {cfg.get('leverage', 3)}x")
        print(f"  Grids:      {cfg['grid']['num_grids']} per asset")
        print(f"  Scan:       Every {SCAN_INTERVAL}s")
        print(f"{'='*55}\n")

    def start(self):
        """Initialize all grids"""
        ok_count = 0
        for sym, engine in self.engines.items():
            coin = sym.split("/")[0]
            print(f"  🔧 Setting up {coin} grid...")
            if engine.setup_grid():
                ok_count += 1
            else:
                print(f"  ❌ Failed to setup {coin} grid")
        print(f"\n  ✅ {ok_count}/{len(self.engines)} grids active")
        return ok_count > 0

    def tick(self):
        """Single bot tick — check all symbols"""
        for sym, engine in self.engines.items():
            coin = sym.split("/")[0]
            ticker = engine.get_ticker()
            if not ticker:
                continue

            current_price = ticker.get("last", 0)

            # Risk check
            ok, reason = engine.check_risk(current_price)
            if not ok:
                continue

            # Periodic exchange reconciliation (clears zombie positions)
            engine.maybe_reconcile()

            # Check for fills
            events = engine.check_fills(current_price)
            for event in events:
                print(f"  [{coin}] {event}")

            # Check rebalance
            if engine.needs_rebalance(current_price):
                print(f"  [{coin}] 🔄 Rebalancing around ${current_price:,.4f}")
                engine.rebalance()

    def _get_totals(self):
        total_realized = 0
        total_unrealized = 0
        total_balance = 0
        total_trades = 0
        total_fills = 0
        for sym, engine in self.engines.items():
            ticker = engine.get_ticker()
            price = ticker.get("last", 0) if ticker else 0
            status = engine.get_status(price)
            total_realized += status.get("realized_pnl", 0)
            total_unrealized += status.get("unrealized_pnl", 0)
            total_balance += engine.balance
            total_trades += len(engine.completed_trades)
            total_fills += engine.fills_today
        return total_realized, total_unrealized, total_balance, total_trades, total_fills

    def _save_aggregate(self):
        """Write combined grid_state.json for main dashboard"""
        all_trades = []
        all_positions = []
        total_realized = 0
        total_balance = 0
        total_fills = 0
        total_today = 0
        for sym, engine in self.engines.items():
            coin = sym.split("/")[0]
            for t in engine.completed_trades:
                td = asdict(t)
                td["symbol"] = coin
                all_trades.append(td)
            total_realized += engine.realized_pnl
            total_balance += engine.balance
            total_fills += engine.fills_today
            total_today += engine.today_pnl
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

    def run(self):
        """Main bot loop"""
        if not self.start():
            return

        print(f"\n🚀 Grid bot running {len(self.engines)} assets — scanning every {SCAN_INTERVAL}s\n")

        tick_count = 0
        try:
            while True:
                self.tick()
                self._save_aggregate()
                tick_count += 1

                # Print compact status every 12 ticks (~1 min)
                if tick_count % 12 == 0:
                    realized, unrealized, balance, trades, fills = self._get_totals()
                    print(f"  [{datetime.now().strftime('%H:%M:%S')}] "
                          f"Bal: ${balance:.2f} | "
                          f"Real: ${realized:+.4f} | "
                          f"Unreal: ${unrealized:+.4f} | "
                          f"Trades: {trades} | Fills: {fills}")

                # Print per-asset summary every 60 ticks (~5 min)
                if tick_count % 60 == 0:
                    print(f"\n  {'─'*55}")
                    print(f"  {'Asset':<8} {'Price':>10} {'Realized':>10} {'Trades':>7} {'Risk':>6}")
                    print(f"  {'─'*55}")
                    for sym, engine in self.engines.items():
                        coin = sym.split("/")[0]
                        ticker = engine.get_ticker()
                        price = ticker.get("last", 0) if ticker else 0
                        status = engine.get_status(price)
                        risk = status.get("range_break_risk", 0)
                        risk_e = "🟢" if risk < 30 else "🟠" if risk < 60 else "🔴"
                        print(f"  {coin:<8} ${price:>9,.2f} ${status.get('realized_pnl',0):>+9.4f} {len(engine.completed_trades):>6} {risk_e} {risk:.0f}%")
                    realized, unrealized, balance, trades, fills = self._get_totals()
                    print(f"  {'─'*55}")
                    print(f"  {'TOTAL':<8} {'':>10} ${realized:>+9.4f} {trades:>6}")
                    print(f"  Balance: ${balance:.2f} | Combined: ${realized + unrealized:+.4f}\n")

                time.sleep(SCAN_INTERVAL)

        except KeyboardInterrupt:
            for engine in self.engines.values():
                engine._save_state()
            print("\n\n  Stopping grid bot...\n")
            realized, unrealized, balance, trades, fills = self._get_totals()
            print(f"  Final Balance: ${balance:.2f}")
            print(f"  Realized: ${realized:+.4f} | Unrealized: ${unrealized:+.4f}")
            print(f"  Trades: {trades}")


def print_status():
    """Print grid status"""
    engine = GridEngine(cfg)
    ticker = engine.get_ticker()
    price = ticker.get("last", 0) if ticker else 0
    engine.print_grid(price)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "status":
        print_status()
    else:
        bot = GridBot()
        bot.run()

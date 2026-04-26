#!/usr/bin/env python3
"""
Paired Grid Bot — Ratio Mean-Reversion
========================================
Trades the RATIO of correlated pairs. When ratio deviates by z-score > threshold:
  - LONG underperformer (low side)
  - SHORT outperformer (high side)
When ratio reverts to mean → close both = profit.

Fully market-neutral (delta ~0).
"""
import sys
import json
import time
import random
import logging
from pathlib import Path
from datetime import datetime
import ccxt
import pandas as pd


CFG = json.loads(Path("config.json").read_text())
DATA = Path("data"); DATA.mkdir(exist_ok=True)
STATE_FILE = DATA / "grid_state.json"

log = logging.getLogger("paired")
log.setLevel(logging.DEBUG)
fh = logging.FileHandler(DATA / "grid.log")
fh.setFormatter(logging.Formatter("%(asctime)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
ch = logging.StreamHandler()
ch.setFormatter(logging.Formatter("%(message)s"))
log.addHandler(fh); log.addHandler(ch)


def p(m=""): log.info(m)


class PairEngine:
    def __init__(self, sym_a: str, sym_b: str, balance: float, cfg: dict):
        self.a = sym_a
        self.b = sym_b
        self.balance = balance
        self.start_balance = balance
        self.leverage = cfg.get("leverage", 3)
        self.g = cfg.get("grid", {})
        self.lookback = self.g.get("ratio_lookback_bars", 120)
        self.tf = self.g.get("range_period", "5m")
        self.z_threshold = self.g.get("z_threshold", 0.5)
        self.z_ladder = self.g.get("z_ladder", [0.5, 1.0, 1.5, 2.0])
        self.close_z = self.g.get("close_z", 0.2)
        self.max_open = self.g.get("max_open_per_pair", 4)
        self.order_size_pct = self.g.get("order_size_pct", 0.02)
        self.fee = cfg.get("fees", {}).get("taker_fee_pct", 0.055) / 100
        self.slip = cfg.get("fees", {}).get("slippage_pct", 0.03) / 100

        self.ex = ccxt.bybit({"enableRateLimit": True, "options": {"defaultType": "swap"}})
        self.ex.load_markets()

        self.open_trades = []  # list of trade dicts (laddered)
        self.completed_trades = []
        self.realized_pnl = 0.0
        self.today_pnl = 0.0
        self.fills_today = 0

    def _ratios(self):
        try:
            da = pd.DataFrame(self.ex.fetch_ohlcv(self.a, self.tf, limit=self.lookback),
                              columns=["t", "o", "h", "l", "c", "v"])
            db = pd.DataFrame(self.ex.fetch_ohlcv(self.b, self.tf, limit=self.lookback),
                              columns=["t", "o", "h", "l", "c", "v"])
            if da.empty or db.empty:
                return None
            m = pd.merge(da[["t", "c"]], db[["t", "c"]], on="t", suffixes=("_a", "_b"))
            m["ratio"] = m["c_a"] / m["c_b"]
            return m
        except Exception as e:
            p(f"  ⚠️ ratio fetch err: {e}")
            return None

    def tick(self):
        m = self._ratios()
        if m is None or len(m) < 20:
            return
        ratio_now = m["ratio"].iloc[-1]
        ratio_mean = m["ratio"].mean()
        ratio_std = m["ratio"].std()
        if ratio_std == 0:
            return
        z = (ratio_now - ratio_mean) / ratio_std
        price_a = float(m["c_a"].iloc[-1])
        price_b = float(m["c_b"].iloc[-1])
        pair_id = f"{self.a.split('/')[0]}/{self.b.split('/')[0]}"

        # ── 1. Laddered ENTRIES: open one trade per z-ladder step not yet held ──
        current_side = "short_a_long_b" if z > 0 else "long_a_short_b"
        if abs(z) >= self.z_threshold and len(self.open_trades) < self.max_open:
            # Count existing entries at each ladder step (same side)
            held_steps = [tr.get("ladder_z", 0) for tr in self.open_trades
                          if tr["direction"] == current_side]
            # Find next ladder level abs(z) crosses that we haven't taken yet
            for step in self.z_ladder:
                if abs(z) >= step and not any(abs(hs) >= step - 0.05 and abs(hs) < step + 0.5
                                               for hs in held_steps):
                    size_usd = self.balance * self.order_size_pct * self.leverage
                    size_a = size_usd / price_a
                    size_b = size_usd / price_b
                    trade = {
                        "direction": current_side,
                        "ladder_z": z,
                        "entry_ratio": ratio_now,
                        "entry_price_a": price_a * (1 + (self.slip if "long_a" in current_side else -self.slip)),
                        "entry_price_b": price_b * (1 + (self.slip if "long_b" in current_side else -self.slip)),
                        "size_a": size_a,
                        "size_b": size_b,
                        "time": datetime.now().isoformat(),
                        "entry_mean": ratio_mean,
                        "entry_std": ratio_std,
                    }
                    self.open_trades.append(trade)
                    self.fills_today += 1
                    p(f"  [{pair_id}] 📥 OPEN {current_side} | z={z:+.2f} (step {step}) | "
                      f"ratio={ratio_now:.5f} | {len(self.open_trades)}/{self.max_open}")
                    break  # only one new entry per tick

        # ── 2. PARTIAL CLOSE: close any trades where |z| reverted to close_z ──
        still_open = []
        for tr in self.open_trades:
            # z target: trade should close when ratio has reverted to close_z in opposite direction
            entry_z_sign = 1 if tr["direction"] == "short_a_long_b" else -1
            current_z_for_trade = (ratio_now - tr["entry_mean"]) / max(tr["entry_std"], 1e-9)
            reverted = (entry_z_sign > 0 and current_z_for_trade <= self.close_z) or \
                       (entry_z_sign < 0 and current_z_for_trade >= -self.close_z)
            if not reverted:
                still_open.append(tr)
                continue
            # Realistic fill prob
            if random.random() > 0.85:
                still_open.append(tr)
                continue
            exit_a = price_a * (1 - self.slip if "long_a" in tr["direction"] else 1 + self.slip)
            exit_b = price_b * (1 - self.slip if "long_b" in tr["direction"] else 1 + self.slip)
            if tr["direction"] == "long_a_short_b":
                pnl_a = (exit_a - tr["entry_price_a"]) * tr["size_a"]
                pnl_b = (tr["entry_price_b"] - exit_b) * tr["size_b"]
            else:
                pnl_a = (tr["entry_price_a"] - exit_a) * tr["size_a"]
                pnl_b = (exit_b - tr["entry_price_b"]) * tr["size_b"]
            fees = (tr["entry_price_a"] * tr["size_a"] + exit_a * tr["size_a"]
                    + tr["entry_price_b"] * tr["size_b"] + exit_b * tr["size_b"]) * self.fee
            pnl = (pnl_a + pnl_b) * self.leverage - fees
            self.realized_pnl += pnl
            self.today_pnl += pnl
            self.balance += pnl
            self.fills_today += 1
            self.completed_trades.append({
                "buy_price": tr["entry_price_a"],
                "sell_price": exit_a,
                "size": tr["size_a"],
                "pnl": pnl,
                "timestamp": datetime.now().isoformat(),
                "symbol": pair_id,
            })
            p(f"  [{pair_id}] ✅ CLOSE | PnL ${pnl:+.4f} | "
              f"z {tr['ladder_z']:+.2f}→{current_z_for_trade:+.2f}")
        self.open_trades = still_open


def save_state(engines):
    all_trades = []
    bal = 0
    real = 0
    today = 0
    fills = 0
    for e in engines:
        for t in e.completed_trades:
            all_trades.append(t)
        bal += e.balance
        real += e.realized_pnl
        today += e.today_pnl
        fills += e.fills_today
    with open(STATE_FILE, "w") as f:
        json.dump({"balance": bal, "realized_pnl": real, "today_pnl": today,
                   "fills_today": fills, "completed_trades": all_trades,
                   "grid_levels": [], "open_positions": [], "open_shorts": []}, f, indent=2)


def main():
    pairs = CFG.get("pairs", [])
    bal_per = CFG.get("balance", 1000) / max(len(pairs), 1)
    engines = [PairEngine(a, b, bal_per, CFG) for a, b in pairs]

    p(f"\n{'='*55}")
    p(f"  🔗 PAIRED GRID — {len(engines)} PAIRS")
    p(f"{'='*55}")
    for e in engines:
        p(f"  {e.a.split('/')[0]}/{e.b.split('/')[0]}  (${e.balance:.0f})")
    p(f"  z-threshold: {CFG['grid']['z_threshold']}")
    p(f"{'='*55}\n")
    p(f"🚀 Paired Grid running — scan every {CFG['scan_interval']}s\n")

    tc = 0
    try:
        while True:
            for e in engines:
                e.tick()
            save_state(engines)
            tc += 1
            if tc % 12 == 0:
                total = sum(e.realized_pnl for e in engines)
                bal = sum(e.balance for e in engines)
                trades = sum(len(e.completed_trades) for e in engines)
                p(f"  [{datetime.now().strftime('%H:%M:%S')}] Bal: ${bal:.2f} | "
                  f"Real: ${total:+.4f} | Trades: {trades}")
            time.sleep(CFG["scan_interval"])
    except KeyboardInterrupt:
        save_state(engines)
        p("\n  Stopping paired grid bot...")


if __name__ == "__main__":
    main()

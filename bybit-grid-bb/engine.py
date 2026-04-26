#!/usr/bin/env python3
"""Bollinger Band Grid: range = BB upper/lower. Buys only in lower 30%, sells in upper 30%."""
import sys
from pathlib import Path
from datetime import datetime

sys.path.insert(0, str(Path(__file__).parent.parent / "bybit-grid-bot"))
from grid_engine import GridEngine, GridLevel  # noqa


class BBGridEngine(GridEngine):
    def __init__(self, config: dict):
        super().__init__(config)
        g = config.get("grid", {})
        self.bb_period = g.get("bb_period", 20)
        self.bb_std = g.get("bb_std", 2.0)

    def _calc_bb(self):
        df = self._get_candles(self.range_period, max(self.bb_period * 3, 50))
        if df.empty or len(df) < self.bb_period:
            return None, None, None
        sma = df["close"].rolling(self.bb_period).mean().iloc[-1]
        std = df["close"].rolling(self.bb_period).std().iloc[-1]
        return float(sma), float(sma + self.bb_std * std), float(sma - self.bb_std * std)

    def setup_grid(self) -> bool:
        ticker = self.exchange.fetch_ticker(self.symbol)
        if not ticker:
            return False
        current_price = ticker["last"]
        self.initial_price = current_price

        sma, bb_up, bb_lo = self._calc_bb()
        if sma is None or bb_up <= bb_lo:
            return super().setup_grid()

        self.grid_lower = round(bb_lo, 6)
        self.grid_upper = round(bb_up, 6)
        self.grid_spacing = (self.grid_upper - self.grid_lower) / self.num_grids
        self.order_size = (self.balance * self.order_size_pct * self.leverage) / current_price

        # Only place levels in lower 40% (buys) and upper 40% (sells) — middle 20% skipped
        zone_buy_top = self.grid_lower + (self.grid_upper - self.grid_lower) * 0.4
        zone_sell_bot = self.grid_lower + (self.grid_upper - self.grid_lower) * 0.6

        self.grid_levels = []
        for i in range(self.num_grids + 1):
            p = round(self.grid_lower + i * self.grid_spacing, 6)
            if p < current_price and p <= zone_buy_top:
                self.grid_levels.append(GridLevel(price=p, side="buy", status="pending"))
            elif p > current_price and p >= zone_sell_bot:
                self.grid_levels.append(GridLevel(price=p, side="sell", status="pending"))

        self.last_rebalance = datetime.now()
        self._save_state()
        return True

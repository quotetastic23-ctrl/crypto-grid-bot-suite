#!/usr/bin/env python3
"""Funding-Aware Grid: skews buy/sell ratio based on funding rate.
  Positive funding (longs pay) → more sells (short bias)
  Negative funding (shorts pay) → more buys (long bias)
"""
import sys
import time
from pathlib import Path
from datetime import datetime

sys.path.insert(0, str(Path(__file__).parent.parent / "bybit-grid-bot"))
from grid_engine import GridEngine, GridLevel  # noqa


class FundingGridEngine(GridEngine):
    def __init__(self, config: dict):
        super().__init__(config)
        g = config.get("grid", {})
        self.funding_bias_strength = g.get("funding_bias_strength", 0.5)
        self._funding_cache = {"rate": 0.0, "ts": 0}

    def _funding_rate(self) -> float:
        now = time.time()
        if now - self._funding_cache["ts"] < 300:
            return self._funding_cache["rate"]
        try:
            fr = self.exchange.fetch_funding_rate(self.symbol)
            rate = float(fr.get("fundingRate", 0) or 0)
        except Exception:
            rate = 0.0
        self._funding_cache = {"rate": rate, "ts": now}
        return rate

    def setup_grid(self) -> bool:
        ticker = self.exchange.fetch_ticker(self.symbol)
        if not ticker:
            return False
        current_price = ticker["last"]
        self.initial_price = current_price

        if self.auto_range:
            self.grid_lower, self.grid_upper = self.detect_range()
        if self.grid_lower == 0 or self.grid_upper == 0:
            self.grid_lower = current_price * 0.97
            self.grid_upper = current_price * 1.03

        # Bias from funding rate (typical range ±0.01% to ±0.1% per 8h)
        fr = self._funding_rate()
        # normalize: funding of 0.01% → bias 1.0 (strong)
        bias = max(-1.0, min(1.0, fr / 0.0001)) * self.funding_bias_strength

        self.grid_spacing = (self.grid_upper - self.grid_lower) / self.num_grids
        self.order_size = (self.balance * self.order_size_pct * self.leverage) / current_price

        n = self.num_grids
        # Positive bias (positive funding) → more sells above (short bias)
        n_sells = int(round(n * (0.5 + bias * 0.3)))
        n_buys = n - n_sells
        n_sells = max(2, min(n - 2, n_sells))
        n_buys = n - n_sells

        half_range = (self.grid_upper - self.grid_lower) / 2
        up_sp = half_range / max(n_sells, 1)
        lo_sp = half_range / max(n_buys, 1)

        self.grid_levels = []
        for i in range(1, n_sells + 1):
            p = round(current_price + i * up_sp, 6)
            self.grid_levels.append(GridLevel(price=p, side="sell", status="pending"))
        for i in range(1, n_buys + 1):
            p = round(current_price - i * lo_sp, 6)
            self.grid_levels.append(GridLevel(price=p, side="buy", status="pending"))

        self._last_funding = fr
        self._last_bias = bias
        self.last_rebalance = datetime.now()
        self._save_state()
        return True

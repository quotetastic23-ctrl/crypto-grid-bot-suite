#!/usr/bin/env python3
"""Logarithmic Grid: levels spaced in log-space = constant % profit per level."""
import sys
import math
from pathlib import Path
from datetime import datetime

sys.path.insert(0, str(Path(__file__).parent.parent / "bybit-grid-bot"))
from grid_engine import GridEngine, GridLevel  # noqa


class LogGridEngine(GridEngine):
    def setup_grid(self) -> bool:
        ticker = self.exchange.fetch_ticker(self.symbol)
        if not ticker:
            return False
        current_price = ticker["last"]
        self.initial_price = current_price

        if self.auto_range:
            self.grid_lower, self.grid_upper = self.detect_range()
        if self.grid_lower <= 0 or self.grid_upper <= 0:
            self.grid_lower = current_price * 0.92
            self.grid_upper = current_price * 1.08

        # Log-spaced levels
        log_lower = math.log(self.grid_lower)
        log_upper = math.log(self.grid_upper)
        step = (log_upper - log_lower) / self.num_grids

        prices = []
        for i in range(self.num_grids + 1):
            prices.append(math.exp(log_lower + i * step))

        # avg spacing (geometric mean-based)
        spacings = [prices[i + 1] - prices[i] for i in range(len(prices) - 1)]
        self.grid_spacing = sum(spacings) / len(spacings) if spacings else 0
        self.order_size = (self.balance * self.order_size_pct * self.leverage) / current_price

        self.grid_levels = []
        for p in prices:
            pr = round(p, 10)
            if pr < current_price:
                side = "buy"
            elif pr > current_price:
                side = "sell"
            else:
                continue
            self.grid_levels.append(GridLevel(price=pr, side=side, status="pending"))

        self.last_rebalance = datetime.now()
        self._save_state()
        return True

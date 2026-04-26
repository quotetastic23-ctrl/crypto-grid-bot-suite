#!/usr/bin/env python3
"""
fib_engine.py — Fibonacci Grid Engine
======================================
Overrides GridEngine.setup_grid() to use Fibonacci retracement ratios
instead of linear spacing. Denser levels near range boundaries =
more fills when price tests support/resistance.
"""

import sys
from pathlib import Path
from datetime import datetime

# Import base engine from sibling grid bot
PARENT = Path(__file__).parent.parent / "bybit-grid-bot"
sys.path.insert(0, str(PARENT))
from grid_engine import GridEngine, GridLevel  # noqa: E402


class FibGridEngine(GridEngine):
    """
    Fibonacci-spaced grid.
    Level positions follow: 0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0
    (mirrored in both directions from midpoint).
    """

    def __init__(self, config: dict):
        super().__init__(config)
        self.fib_levels = config.get("grid", {}).get(
            "fib_levels", [0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0]
        )

    def setup_grid(self) -> bool:
        """Create fib-spaced grid around current price"""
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

        mid = (self.grid_upper + self.grid_lower) / 2
        half_range = (self.grid_upper - self.grid_lower) / 2

        # Build fib-spaced price levels (mirrored up/down from midpoint)
        prices = set()
        for ratio in self.fib_levels:
            offset = half_range * ratio
            prices.add(round(mid - offset, 4))
            prices.add(round(mid + offset, 4))

        # Average spacing (for paired-sell placement after buy fill)
        sorted_prices = sorted(prices)
        spacings = [sorted_prices[i + 1] - sorted_prices[i]
                    for i in range(len(sorted_prices) - 1)]
        self.grid_spacing = sum(spacings) / len(spacings) if spacings else half_range / 4

        # Order size
        self.order_size = (self.balance * self.order_size_pct * self.leverage) / current_price

        # Build grid levels
        self.grid_levels = []
        for price in sorted_prices:
            if price < current_price:
                side = "buy"
            elif price > current_price:
                side = "sell"
            else:
                continue
            self.grid_levels.append(GridLevel(price=price, side=side, status="pending"))

        self.last_rebalance = datetime.now()
        self._save_state()
        return True

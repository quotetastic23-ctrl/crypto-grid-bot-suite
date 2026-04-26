#!/usr/bin/env python3
"""
trend_engine.py — Trend-Adaptive Grid Engine
=============================================
Overrides GridEngine.setup_grid() to create an ASYMMETRIC grid
biased by EMA slope:

- Uptrend   → center shifted up, more sell levels above price (take profits)
- Downtrend → center shifted down, more buy levels below price (buy dips)
- Sideways  → symmetric (classic grid)

Also widens range_multiplier during high-volatility regimes.
"""

import sys
from pathlib import Path
from datetime import datetime

PARENT = Path(__file__).parent.parent / "bybit-grid-bot"
sys.path.insert(0, str(PARENT))
from grid_engine import GridEngine, GridLevel  # noqa: E402


class TrendGridEngine(GridEngine):
    """
    Adaptive grid that biases level distribution based on EMA slope.
    """

    def __init__(self, config: dict):
        super().__init__(config)
        g = config.get("grid", {})
        self.ema_period = g.get("ema_period", 20)
        self.trend_bias_max = g.get("trend_bias_max", 0.7)  # max asymmetry (0.5=symmetric, 0.7=70/30)
        self.trend_threshold_pct = g.get("trend_threshold_pct", 0.3)  # EMA slope % to trigger bias

    def _calc_trend_bias(self) -> float:
        """
        Returns bias ∈ [-1, +1]:
          +1 = strong uptrend (shift grid up, sell-heavy)
          -1 = strong downtrend (shift grid down, buy-heavy)
           0 = sideways
        """
        df = self._get_candles(self.range_period, max(self.ema_period * 3, 50))
        if df.empty or len(df) < self.ema_period:
            return 0.0

        ema = df["close"].ewm(span=self.ema_period, adjust=False).mean()
        # slope as percent change over last ema_period bars
        slope_pct = (ema.iloc[-1] - ema.iloc[-self.ema_period]) / ema.iloc[-self.ema_period] * 100

        # normalize: at threshold → bias = 1; linear clamp
        bias = slope_pct / self.trend_threshold_pct
        return max(-1.0, min(1.0, bias))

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

        half_range = (self.grid_upper - self.grid_lower) / 2

        # Trend bias
        bias = self._calc_trend_bias()

        # Shift center in trend direction (up to 30% of half_range)
        center_shift = bias * half_range * 0.3
        center = current_price + center_shift

        # Asymmetric range: upside expands with positive bias, downside shrinks
        # bias_ratio ∈ [1-max, max] for upper portion
        upper_ratio = 0.5 + bias * (self.trend_bias_max - 0.5)
        lower_ratio = 1.0 - upper_ratio

        full_range = half_range * 2
        self.grid_upper = round(center + full_range * upper_ratio, 4)
        self.grid_lower = round(center - full_range * lower_ratio, 4)

        # Asymmetric level distribution: more levels on trend side
        n = self.num_grids
        n_upper = max(2, int(round(n * upper_ratio)))
        n_lower = max(2, n - n_upper)

        upper_spacing = (self.grid_upper - center) / n_upper
        lower_spacing = (center - self.grid_lower) / n_lower
        self.grid_spacing = (upper_spacing + lower_spacing) / 2

        self.order_size = (self.balance * self.order_size_pct * self.leverage) / current_price

        # Build grid
        self.grid_levels = []
        for i in range(1, n_upper + 1):
            p = round(center + i * upper_spacing, 4)
            side = "sell" if p > current_price else "buy"
            self.grid_levels.append(GridLevel(price=p, side=side, status="pending"))
        for i in range(1, n_lower + 1):
            p = round(center - i * lower_spacing, 4)
            side = "buy" if p < current_price else "sell"
            self.grid_levels.append(GridLevel(price=p, side=side, status="pending"))

        # Store bias for diagnostics
        self._last_bias = bias

        self.last_rebalance = datetime.now()
        self._save_state()
        return True

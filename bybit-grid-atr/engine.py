#!/usr/bin/env python3
"""ATR-Scaled Grid: spacing dynamically adjusts to volatility."""
import sys
from pathlib import Path
from datetime import datetime

sys.path.insert(0, str(Path(__file__).parent.parent / "bybit-grid-bot"))
from grid_engine import GridEngine, GridLevel  # noqa


class ATRGridEngine(GridEngine):
    def __init__(self, config: dict):
        super().__init__(config)
        g = config.get("grid", {})
        self.atr_period = g.get("atr_period", 14)
        self.atr_spacing_mult = g.get("atr_spacing_mult", 0.5)

    def _calc_atr(self) -> float:
        df = self._get_candles(self.range_period, max(self.atr_period * 3, 30))
        if df.empty or len(df) < self.atr_period + 1:
            return 0.0
        import pandas as pd
        high, low = df["high"], df["low"]
        close = df["close"].shift(1)
        tr = pd.concat([high - low, (high - close).abs(), (low - close).abs()], axis=1).max(axis=1)
        return float(tr.rolling(self.atr_period).mean().iloc[-1])

    def setup_grid(self) -> bool:
        ticker = self.exchange.fetch_ticker(self.symbol)
        if not ticker:
            return False
        current_price = ticker["last"]
        self.initial_price = current_price

        atr = self._calc_atr()
        if atr <= 0:
            # fallback to parent behavior
            return super().setup_grid()

        spacing = atr * self.atr_spacing_mult
        half_levels = self.num_grids // 2
        self.grid_spacing = spacing
        self.grid_lower = round(current_price - spacing * half_levels, 6)
        self.grid_upper = round(current_price + spacing * half_levels, 6)
        self.order_size = (self.balance * self.order_size_pct * self.leverage) / current_price

        self.grid_levels = []
        for i in range(1, half_levels + 1):
            self.grid_levels.append(GridLevel(price=round(current_price - i * spacing, 6),
                                              side="buy", status="pending"))
            self.grid_levels.append(GridLevel(price=round(current_price + i * spacing, 6),
                                              side="sell", status="pending"))
        self.last_rebalance = datetime.now()
        self._save_state()
        return True

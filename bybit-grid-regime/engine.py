#!/usr/bin/env python3
"""Regime-Switch Grid: ADX decides:
  ADX < 20 → classic symmetric grid
  ADX 20-40 → trend-adaptive (sell-heavy uptrend / buy-heavy downtrend)
  ADX > 40 → PAUSE fills (strong trend, don't fight it)
"""
import sys
import time
from pathlib import Path
from datetime import datetime

sys.path.insert(0, str(Path(__file__).parent.parent / "bybit-grid-bot"))
from grid_engine import GridEngine, GridLevel  # noqa


class RegimeGridEngine(GridEngine):
    def __init__(self, config: dict):
        super().__init__(config)
        g = config.get("grid", {})
        self.adx_period = g.get("adx_period", 14)
        self.adx_range_max = g.get("adx_range_max", 20)
        self.adx_strong = g.get("adx_strong_trend", 40)
        self._regime_cache = {"adx": 0, "di_plus": 0, "di_minus": 0, "ts": 0}

    def _calc_adx(self):
        now = time.time()
        if now - self._regime_cache["ts"] < 120:
            c = self._regime_cache
            return c["adx"], c["di_plus"], c["di_minus"]
        df = self._get_candles(self.range_period, self.adx_period * 5)
        if df.empty or len(df) < self.adx_period * 2:
            return 0, 0, 0
        import pandas as pd
        high, low, close = df["high"], df["low"], df["close"]
        plus_dm = (high.diff()).where((high.diff() > low.diff().abs()) & (high.diff() > 0), 0)
        minus_dm = (-low.diff()).where(((-low.diff()) > high.diff()) & (low.diff() < 0), 0)
        tr = pd.concat([high - low, (high - close.shift(1)).abs(),
                        (low - close.shift(1)).abs()], axis=1).max(axis=1)
        atr = tr.rolling(self.adx_period).mean()
        plus_di = 100 * plus_dm.rolling(self.adx_period).mean() / atr
        minus_di = 100 * minus_dm.rolling(self.adx_period).mean() / atr
        dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, 1)
        adx = dx.rolling(self.adx_period).mean().iloc[-1]
        if adx != adx:
            adx = 0
        adx = float(adx)
        pdi = float(plus_di.iloc[-1]) if plus_di.iloc[-1] == plus_di.iloc[-1] else 0
        mdi = float(minus_di.iloc[-1]) if minus_di.iloc[-1] == minus_di.iloc[-1] else 0
        self._regime_cache = {"adx": adx, "di_plus": pdi, "di_minus": mdi, "ts": now}
        return adx, pdi, mdi

    def should_trade(self, current_price: float) -> bool:
        """Hook called by runner before check_fills; False = pause."""
        adx, _, _ = self._calc_adx()
        return adx < self.adx_strong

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

        adx, pdi, mdi = self._calc_adx()
        bias = 0.0  # symmetric
        if adx >= self.adx_range_max:
            # mild-to-mid trend: asymmetric (like trend grid)
            if pdi > mdi:
                bias = min(0.3, (adx - self.adx_range_max) / 40)  # uptrend
            else:
                bias = -min(0.3, (adx - self.adx_range_max) / 40)

        half_range = (self.grid_upper - self.grid_lower) / 2
        center = current_price + bias * half_range * 0.2
        full_range = half_range * 2
        upper_ratio = 0.5 + bias * 0.3
        lower_ratio = 1 - upper_ratio
        self.grid_upper = round(center + full_range * upper_ratio, 6)
        self.grid_lower = round(center - full_range * lower_ratio, 6)

        n = self.num_grids
        n_up = max(2, int(round(n * upper_ratio)))
        n_lo = max(2, n - n_up)
        up_sp = (self.grid_upper - center) / n_up
        lo_sp = (center - self.grid_lower) / n_lo
        self.grid_spacing = (up_sp + lo_sp) / 2
        self.order_size = (self.balance * self.order_size_pct * self.leverage) / current_price

        self.grid_levels = []
        for i in range(1, n_up + 1):
            p = round(center + i * up_sp, 6)
            self.grid_levels.append(GridLevel(
                price=p, side="sell" if p > current_price else "buy", status="pending"))
        for i in range(1, n_lo + 1):
            p = round(center - i * lo_sp, 6)
            self.grid_levels.append(GridLevel(
                price=p, side="buy" if p < current_price else "sell", status="pending"))

        self._last_adx = adx
        self._last_bias = bias
        self.last_rebalance = datetime.now()
        self._save_state()
        return True

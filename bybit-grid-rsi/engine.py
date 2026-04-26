#!/usr/bin/env python3
"""RSI-Gated Grid: classic grid but buy only if RSI<rsi_buy_max, sell only if RSI>rsi_sell_min."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "bybit-grid-bot"))
from grid_engine import GridEngine  # noqa


class RSIGridEngine(GridEngine):
    def __init__(self, config: dict):
        super().__init__(config)
        g = config.get("grid", {})
        self.rsi_period = g.get("rsi_period", 14)
        self.rsi_buy_max = g.get("rsi_buy_max", 60)
        self.rsi_sell_min = g.get("rsi_sell_min", 40)
        self._rsi_cache = {"value": 50.0, "ts": 0}

    def _calc_rsi(self) -> float:
        # Cache RSI for 60s to avoid excessive API calls
        now = time.time()
        if now - self._rsi_cache["ts"] < 60:
            return self._rsi_cache["value"]
        df = self._get_candles(self.range_period, self.rsi_period * 3)
        if df.empty or len(df) < self.rsi_period + 1:
            return 50.0
        delta = df["close"].diff()
        up = delta.clip(lower=0).rolling(self.rsi_period).mean()
        dn = -delta.clip(upper=0).rolling(self.rsi_period).mean()
        rs = up.iloc[-1] / dn.iloc[-1] if dn.iloc[-1] > 0 else 100
        rsi = 100 - (100 / (1 + rs))
        rsi = float(rsi) if rsi == rsi else 50.0  # nan check
        self._rsi_cache = {"value": rsi, "ts": now}
        return rsi

    def check_fills(self, current_price):
        """Override: skip fills if RSI is in forbidden zone."""
        rsi = self._calc_rsi()
        # Temporarily mask forbidden-side levels
        masked = []
        for l in self.grid_levels:
            if l.status != "pending":
                continue
            if l.side == "buy" and rsi > self.rsi_buy_max:
                l._gate = True
                masked.append(l)
            elif l.side == "sell" and rsi < self.rsi_sell_min:
                l._gate = True
                masked.append(l)
            else:
                l._gate = False
        # Set gated levels to 'gated' temporarily
        for l in masked:
            l.status = "gated"
        try:
            events = super().check_fills(current_price)
        finally:
            for l in masked:
                if l.status == "gated":
                    l.status = "pending"
        return events

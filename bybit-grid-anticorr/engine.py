#!/usr/bin/env python3
"""Anti-Correlation Grid: pauses alt-grid fills when BTC is in strong up/down trend
(capital rotates between BTC and alts, so alt-grids get whipsawed in those phases).

Only trades ALTS when BTC is ranging. If BTC trends hard → skip fills.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "bybit-grid-bot"))
from grid_engine import GridEngine  # noqa


class AntiCorrGridEngine(GridEngine):
    def __init__(self, config: dict):
        super().__init__(config)
        g = config.get("grid", {})
        self.btc_symbol = config.get("btc_dominance_proxy", "BTC/USDT:USDT")
        self.btc_lookback = g.get("btc_trend_lookback", 6)
        self.btc_threshold = g.get("btc_trend_threshold_pct", 2.0)
        self.btc_extreme = g.get("btc_extreme_threshold_pct", 4.0)
        self._btc_cache = {"pct": 0.0, "ts": 0}

    def _btc_trend_pct(self) -> float:
        now = time.time()
        if now - self._btc_cache["ts"] < 120:
            return self._btc_cache["pct"]
        try:
            data = self.exchange.fetch_ohlcv(self.btc_symbol, "1h", limit=self.btc_lookback + 2)
            if len(data) < self.btc_lookback:
                return 0.0
            first_close = data[-self.btc_lookback][4]
            last_close = data[-1][4]
            pct = (last_close - first_close) / first_close * 100
        except Exception:
            pct = 0.0
        self._btc_cache = {"pct": pct, "ts": now}
        return pct

    def should_trade(self, current_price: float) -> bool:
        """Two-tier filter:
          - |BTC trend| < threshold (2%)        → trade normally (most of the time)
          - threshold ≤ |BTC trend| < extreme   → trade (whipsaw zone, expected)
          - |BTC trend| ≥ extreme (4%)          → pause (real flush/pump, alts dump hard)
        Old logic was too tight (0.5% over 24h) and paused 90% of the time.
        """
        pct = self._btc_trend_pct()
        return abs(pct) < self.btc_extreme

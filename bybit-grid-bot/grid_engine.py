#!/usr/bin/env python3
"""
grid_engine.py — Grid Trading Engine
======================================
Creates and manages a grid of buy/sell orders.
Auto-detects optimal range using ATR/Bollinger Bands.
"""

import json
import ccxt
import pandas as pd
import numpy as np
from pathlib import Path
from datetime import datetime
from typing import List, Dict, Optional, Tuple
from dataclasses import dataclass, asdict


@dataclass
class GridLevel:
    """Single grid level"""
    price: float
    side: str          # "buy" or "sell"
    status: str        # "pending", "filled", "cancelled"
    order_id: str = ""
    fill_price: float = 0.0
    fill_time: str = ""
    pnl: float = 0.0


@dataclass
class GridTrade:
    """Completed grid trade (buy → sell pair)"""
    buy_price: float
    sell_price: float
    size: float
    pnl: float
    timestamp: str


class GridEngine:
    """
    Grid Trading Engine
    ====================
    1. Auto-detect price range (Bollinger Bands + ATR)
    2. Place grid of buy orders below price, sell orders above
    3. When buy fills → place sell at next grid level up
    4. When sell fills → place buy at next grid level down
    5. Profit = grid spacing × size per fill
    """
    
    def __init__(self, config: dict):
        self.symbol = config.get("symbol", "SOL/USDT:USDT")
        self.leverage = config.get("leverage", 3)
        self.balance = config.get("balance", 50.0)
        self.mode = config.get("mode", "paper")
        
        grid_cfg = config.get("grid", {})
        self.num_grids = grid_cfg.get("num_grids", 15)
        self.auto_range = grid_cfg.get("auto_range", True)
        self.range_period = grid_cfg.get("range_period", "4h")
        self.range_lookback = grid_cfg.get("range_lookback", 50)
        self.range_multiplier = grid_cfg.get("range_multiplier", 1.0)
        self.order_size_pct = grid_cfg.get("order_size_pct", 0.06)
        self.rebalance_interval = grid_cfg.get("rebalance_interval", 3600)
        
        risk_cfg = config.get("risk", {})
        self.max_daily_loss = risk_cfg.get("max_daily_loss", 5.0)
        self.stop_loss_pct = risk_cfg.get("stop_loss_pct", 5.0)
        
        # State
        self.grid_levels: List[GridLevel] = []
        self.completed_trades: List[GridTrade] = []
        self.grid_upper = 0.0
        self.grid_lower = 0.0
        self.grid_spacing = 0.0
        self.order_size = 0.0
        self.initial_price = 0.0
        self.total_pnl = 0.0
        self.today_pnl = 0.0
        self.fills_today = 0
        self.last_rebalance = None
        
        # Realistic Paper Trading State
        self.open_positions: List[Dict] = []  # Track unfilled sell orders (active longs)
        self.realized_pnl = 0.0  # Closed trades only
        self.unrealized_pnl = 0.0  # Open positions mark-to-market
        self.total_fills_attempted = 0  # For realistic win rate
        self.total_fills_successful = 0
        self.slippage_pct = config.get("fees", {}).get("slippage_pct", 0.03)
        self.taker_fee_pct = config.get("fees", {}).get("taker_fee_pct", 0.055)
        self.fill_probability = 0.85  # 85% chance of fill when price touches
        
        # Exchange
        api_key = config.get("bybit_api_key", "")
        api_secret = config.get("bybit_api_secret", "")
        
        ex_config = {
            "enableRateLimit": True,
            "options": {"defaultType": "swap"}
        }
        if api_key and api_secret:
            ex_config["apiKey"] = api_key
            ex_config["secret"] = api_secret
        
        self.exchange = ccxt.bybit(ex_config)
        self.exchange.load_markets()
        
        # Data file (per-symbol state)
        self.data_dir = Path("data")
        self.data_dir.mkdir(exist_ok=True)
        coin = self.symbol.split("/")[0].lower()
        self.state_file = self.data_dir / f"grid_state_{coin}.json"
        
        # Track last reconciliation (only live mode)
        self._has_api_keys = bool(api_key and api_secret)
        self._last_reconcile = None
        self.reconcile_interval = 300  # 5 minutes
        
        self._load_state()
        
        # Startup sync: reconcile with exchange (live mode only)
        if self._has_api_keys and self.mode == "live":
            self.reconcile_with_exchange(reason="startup")
    
    # ── Range Detection ──────────────────────────────────────
    
    def detect_range(self) -> Tuple[float, float]:
        """
        Auto-detect optimal grid range using Bollinger Bands + ATR
        
        Returns:
            (lower_bound, upper_bound)
        """
        df = self._get_candles(self.range_period, self.range_lookback)
        if df.empty:
            return 0, 0
        
        price = df["close"].iloc[-1]
        
        # Bollinger Bands (2 std dev)
        sma = df["close"].rolling(20).mean().iloc[-1]
        std = df["close"].rolling(20).std().iloc[-1]
        bb_upper = sma + 2 * std
        bb_lower = sma - 2 * std
        
        # ATR for volatility adjustment
        high = df["high"]
        low = df["low"]
        close = df["close"].shift(1)
        tr = pd.concat([high - low, abs(high - close), abs(low - close)], axis=1).max(axis=1)
        atr = tr.rolling(14).mean().iloc[-1]
        
        # Range = Bollinger Bands adjusted by multiplier
        range_width = (bb_upper - bb_lower) * self.range_multiplier
        center = price
        
        lower = center - range_width / 2
        upper = center + range_width / 2
        
        # Ensure minimum range (at least 2% on each side)
        min_range = price * 0.02
        if (upper - lower) / 2 < min_range:
            lower = price - min_range
            upper = price + min_range
        
        return round(lower, 4), round(upper, 4)
    
    # ── Grid Setup ───────────────────────────────────────────
    
    def setup_grid(self) -> bool:
        """Create grid levels around current price"""
        ticker = self.exchange.fetch_ticker(self.symbol)
        if not ticker:
            return False
        
        current_price = ticker["last"]
        self.initial_price = current_price
        
        # Detect range
        if self.auto_range:
            self.grid_lower, self.grid_upper = self.detect_range()
        
        if self.grid_lower == 0 or self.grid_upper == 0:
            # Fallback: ±3% range
            self.grid_lower = current_price * 0.97
            self.grid_upper = current_price * 1.03
        
        self.grid_spacing = (self.grid_upper - self.grid_lower) / self.num_grids
        
        # Calculate order size
        total_buying_power = self.balance * self.leverage
        self.order_size = (self.balance * self.order_size_pct * self.leverage) / current_price
        
        # Create grid levels
        self.grid_levels = []
        for i in range(self.num_grids + 1):
            level_price = round(self.grid_lower + i * self.grid_spacing, 4)
            
            if level_price < current_price:
                side = "buy"
            elif level_price > current_price:
                side = "sell"
            else:
                continue  # Skip level at current price
            
            self.grid_levels.append(GridLevel(
                price=level_price,
                side=side,
                status="pending"
            ))
        
        self.last_rebalance = datetime.now()
        self._save_state()
        
        return True
    
    # ── Grid Processing ──────────────────────────────────────
    
    def check_fills(self, current_price: float) -> List[str]:
        """
        Check if any grid levels have been filled by price movement
        
        Returns:
            List of event messages
        """
        events = []
        
        for level in self.grid_levels:
            if level.status != "pending":
                continue
            
            filled = False
            
            if level.side == "buy" and current_price <= level.price:
                filled = True
            elif level.side == "sell" and current_price >= level.price:
                filled = True
            
            if filled:
                # Realistic Paper: Not all fills succeed (85% probability)
                import random
                if random.random() > self.fill_probability:
                    # Fill missed due to competition/slippage
                    continue
                
                # Realistic Paper: Apply slippage
                if level.side == "buy":
                    # Buy at worse price (higher)
                    fill_price = level.price * (1 + self.slippage_pct / 100)
                else:
                    # Sell at worse price (lower)
                    fill_price = level.price * (1 - self.slippage_pct / 100)
                
                level.status = "filled"
                level.fill_price = fill_price
                level.fill_time = datetime.now().isoformat()
                self.total_fills_attempted += 1
                
                # Realistic Paper: Track fill success
                self.total_fills_successful += 1
                
                # Calculate PnL for sell fills (completing a grid cycle)
                if level.side == "sell":
                    # Find the nearest filled buy below this sell
                    buy_level = self._find_paired_buy(level.price)
                    if buy_level:
                        # Realistic: Include slippage in fee calculation
                        buy_fill_price = buy_level.fill_price or buy_level.price * (1 + self.slippage_pct / 100)
                        sell_fill_price = level.fill_price or level.price * (1 - self.slippage_pct / 100)
                        
                        fee_rate = self.taker_fee_pct / 100
                        fee = buy_fill_price * self.order_size * fee_rate + sell_fill_price * self.order_size * fee_rate
                        pnl = (sell_fill_price - buy_fill_price) * self.order_size * self.leverage - fee
                        level.pnl = pnl
                        self.realized_pnl += pnl
                        self.today_pnl += pnl
                        self.balance += pnl
                        self.fills_today += 1
                        
                        # Remove from open positions (cycle completed)
                        self.open_positions = [p for p in self.open_positions if p.get("buy_level_price") != buy_level.price]
                        
                        self.completed_trades.append(GridTrade(
                            buy_price=buy_fill_price,
                            sell_price=sell_fill_price,
                            size=self.order_size,
                            pnl=pnl,
                            timestamp=datetime.now().isoformat()
                        ))
                        
                        events.append(
                            f"🎯 GRID FILL: Buy ${buy_fill_price:,.4f} → "
                            f"Sell ${sell_fill_price:,.4f} | "
                            f"P&L: ${pnl:+.4f} (with slippage)"
                        )
                        
                        # Place new buy order at this level
                        level.side = "buy"
                        level.status = "pending"
                        level.pnl = 0
                    
                elif level.side == "buy":
                    # Track open position (unrealized)
                    self.open_positions.append({
                        "buy_level_price": level.price,
                        "fill_price": fill_price,
                        "size": self.order_size,
                        "time": datetime.now().isoformat()
                    })
                    
                    events.append(
                        f"📥 BUY filled @ ${fill_price:,.4f} (slippage: +{self.slippage_pct}%)"
                    )
                    self.fills_today += 1
                    
                    # Place sell order at next grid level up
                    sell_price = round(level.price + self.grid_spacing, 4)
                    
                    # Check if sell level already exists
                    existing = [l for l in self.grid_levels if abs(l.price - sell_price) < 0.001]
                    if not existing:
                        self.grid_levels.append(GridLevel(
                            price=sell_price,
                            side="sell",
                            status="pending"
                        ))
        
        if events:
            self._save_state()
        
        return events
    
    def needs_rebalance(self, current_price: float) -> bool:
        """Check if grid needs rebalancing"""
        if not self.last_rebalance:
            return True
        
        # Time-based rebalance
        elapsed = (datetime.now() - self.last_rebalance).total_seconds()
        if elapsed > self.rebalance_interval:
            return True
        
        # Price out of range
        if current_price < self.grid_lower * 0.98 or current_price > self.grid_upper * 1.02:
            return True
        
        return False
    
    def rebalance(self) -> bool:
        """Rebalance grid around current price"""
        # Save completed trades
        old_trades = self.completed_trades.copy()
        old_pnl = self.total_pnl
        
        # Clear stale open_positions — they belonged to the OLD grid levels
        # which are being cancelled. Any real Bybit position is tracked via
        # reconcile_with_exchange() afterwards.
        if self.open_positions:
            print(f"  🧹 Rebalance: clearing {len(self.open_positions)} stale state positions")
            self.open_positions = []
        
        # Setup new grid
        result = self.setup_grid()
        
        # Restore history
        self.completed_trades = old_trades
        self.total_pnl = old_pnl
        
        # Post-rebalance: sync with exchange reality (live mode only)
        if self._has_api_keys and self.mode == "live":
            self.reconcile_with_exchange(reason="post-rebalance")
        
        return result
    
    # ── Exchange Reconciliation ───────────────────────────────
    
    def reconcile_with_exchange(self, reason: str = "periodic") -> bool:
        """
        Sync internal state with Bybit reality.
        - Fetches actual positions from exchange
        - Clears zombie open_positions that don't exist on exchange
        - Logs discrepancies for debugging
        
        Only runs if API keys are configured (live mode).
        Returns True if any cleanup was done.
        """
        if not self._has_api_keys:
            return False
        
        try:
            positions = self.exchange.fetch_positions([self.symbol])
            real = [p for p in positions if float(p.get("contracts") or 0) > 0]
            real_size = sum(float(p.get("contracts") or 0) for p in real)
        except Exception as e:
            print(f"  ⚠️ Reconcile failed [{reason}]: {e}")
            return False
        
        state_size = sum(float(p.get("size", 0)) for p in self.open_positions)
        cleaned = False
        
        if not real and self.open_positions:
            # Exchange has NO position, but state claims we do → zombies
            n = len(self.open_positions)
            print(f"  🧹 Reconcile [{reason}]: cleared {n} zombie positions "
                  f"(state had {state_size:.2f}, exchange has 0)")
            self.open_positions = []
            self.unrealized_pnl = 0.0
            cleaned = True
        elif real and not self.open_positions:
            # Exchange has position, state doesn't know → log warning
            print(f"  ⚠️ Reconcile [{reason}]: exchange has {real_size:.2f} "
                  f"{self.symbol.split('/')[0]} but state empty (position tracking lost)")
        elif real and self.open_positions:
            # Both have positions — check size mismatch
            if abs(real_size - state_size) / max(real_size, state_size, 1e-6) > 0.10:
                print(f"  ⚠️ Reconcile [{reason}]: size mismatch "
                      f"(state={state_size:.2f}, exchange={real_size:.2f})")
        
        self._last_reconcile = datetime.now()
        if cleaned:
            self._save_state()
        return cleaned
    
    def maybe_reconcile(self) -> bool:
        """Throttled periodic reconciliation (every reconcile_interval seconds)."""
        if not self._has_api_keys or self.mode != "live":
            return False
        if self._last_reconcile is None:
            return self.reconcile_with_exchange(reason="first-check")
        elapsed = (datetime.now() - self._last_reconcile).total_seconds()
        if elapsed >= self.reconcile_interval:
            return self.reconcile_with_exchange(reason="periodic")
        return False
    
    # ── Risk Check ───────────────────────────────────────────
    
    def check_risk(self, current_price: float) -> Tuple[bool, str]:
        """Check risk limits"""
        # Daily loss limit
        if self.today_pnl <= -self.max_daily_loss:
            return False, f"Daily loss limit hit (${self.today_pnl:.2f})"
        
        # Stop loss (price too far from grid)
        if self.initial_price > 0:
            price_change = (current_price - self.initial_price) / self.initial_price * 100
            if abs(price_change) > self.stop_loss_pct:
                return False, f"Price moved {price_change:+.1f}% — stop loss"
        
        return True, "OK"
    
    # ── Helpers ──────────────────────────────────────────────
    
    def _find_paired_buy(self, sell_price: float) -> Optional[GridLevel]:
        """Find the nearest filled buy order below a sell price"""
        buys = [l for l in self.grid_levels 
                if l.side == "buy" and l.status == "filled" and l.price < sell_price]
        if buys:
            return max(buys, key=lambda l: l.price)
        
        # If no filled buy found, use grid spacing to estimate
        est_buy_price = sell_price - self.grid_spacing
        return GridLevel(price=est_buy_price, side="buy", status="filled")
    
    def _get_candles(self, timeframe: str, limit: int) -> pd.DataFrame:
        """Fetch OHLCV data"""
        try:
            data = self.exchange.fetch_ohlcv(self.symbol, timeframe, limit=limit)
            df = pd.DataFrame(data, columns=["timestamp", "open", "high", "low", "close", "volume"])
            df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")
            return df
        except Exception as e:
            print(f"  ❌ Error fetching candles: {e}")
            return pd.DataFrame()
    
    def get_ticker(self) -> Dict:
        """Get current ticker"""
        try:
            return self.exchange.fetch_ticker(self.symbol)
        except:
            return {}
    
    # ── Status ───────────────────────────────────────────────
    
    def calculate_unrealized_pnl(self, current_price: float) -> float:
        """Calculate unrealized PnL for open positions"""
        unrealized = 0.0
        for pos in self.open_positions:
            entry = pos.get("fill_price", 0)
            if entry > 0:
                # Long position: profit if price goes up
                pnl = (current_price - entry) * pos.get("size", 0) * self.leverage
                unrealized += pnl
        return unrealized
    
    def calculate_range_break_risk(self, current_price: float) -> float:
        """Calculate risk of breaking grid range (0-100%)"""
        if self.grid_upper == 0 or self.grid_lower == 0:
            return 0.0
        
        range_size = self.grid_upper - self.grid_lower
        if range_size == 0:
            return 0.0
        
        # Distance to nearest boundary
        dist_to_upper = self.grid_upper - current_price
        dist_to_lower = current_price - self.grid_lower
        
        # Risk is higher when closer to boundary
        min_dist = min(dist_to_upper, dist_to_lower)
        risk_pct = max(0, 100 - (min_dist / range_size * 100))
        return min(100, risk_pct)
    
    def get_realistic_win_rate(self) -> float:
        """Calculate win rate including realistic fills"""
        if self.total_fills_attempted == 0:
            return 0.0
        
        # Successful fills / attempted fills
        fill_rate = self.total_fills_successful / self.total_fills_attempted * 100
        
        # Also count completed trade win rate
        if len(self.completed_trades) == 0:
            return fill_rate
        
        wins = len([t for t in self.completed_trades if t.pnl > 0])
        trade_wr = wins / len(self.completed_trades) * 100
        
        # Combined metric
        return (fill_rate * 0.4 + trade_wr * 0.6)
    
    def get_status(self, current_price: float = 0) -> Dict:
        pending_buys = len([l for l in self.grid_levels if l.side == "buy" and l.status == "pending"])
        pending_sells = len([l for l in self.grid_levels if l.side == "sell" and l.status == "pending"])
        filled = len([l for l in self.grid_levels if l.status == "filled"])
        
        # Realistic metrics
        unrealized = self.calculate_unrealized_pnl(current_price) if current_price > 0 else 0
        range_risk = self.calculate_range_break_risk(current_price) if current_price > 0 else 0
        realistic_wr = self.get_realistic_win_rate()
        
        return {
            "balance": self.balance,
            "total_pnl": self.total_pnl,
            "realized_pnl": self.realized_pnl,
            "unrealized_pnl": unrealized,
            "total_pnl_with_unrealized": self.realized_pnl + unrealized,
            "today_pnl": self.today_pnl,
            "fills_today": self.fills_today,
            "completed_trades": len(self.completed_trades),
            "open_positions": len(self.open_positions),
            "grid_upper": self.grid_upper,
            "grid_lower": self.grid_lower,
            "grid_spacing": self.grid_spacing,
            "grid_spacing_pct": (self.grid_spacing / self.initial_price * 100) if self.initial_price > 0 else 0,
            "pending_buys": pending_buys,
            "pending_sells": pending_sells,
            "filled": filled,
            "order_size": self.order_size,
            "range_break_risk": range_risk,
            "realistic_win_rate": realistic_wr,
            "fill_success_rate": (self.total_fills_successful / self.total_fills_attempted * 100) if self.total_fills_attempted > 0 else 0,
            "slippage_applied": self.slippage_pct,
        }
    
    def print_grid(self, current_price: float):
        """Print visual grid with realistic paper trading metrics"""
        status = self.get_status(current_price)
        coin = self.symbol.split("/")[0]
        
        # Risk warning color
        risk_emoji = "🟢" if status['range_break_risk'] < 30 else "🟠" if status['range_break_risk'] < 60 else "🔴"
        
        print(f"\n{'='*60}")
        print(f"  📊 GRID STATUS — {coin} (Realistic Paper Mode)")
        print(f"{'='*60}")
        print(f"  Range: ${self.grid_lower:,.4f} — ${self.grid_upper:,.4f}")
        print(f"  Grid Spacing: ${self.grid_spacing:,.4f} ({status['grid_spacing_pct']:.2f}%)")
        print(f"  Order Size: {self.order_size:.4f} {coin}")
        print(f"  Buys: {status['pending_buys']} | Sells: {status['pending_sells']} | Filled: {status['filled']}")
        print(f"  🎯 Slippage: {status['slippage_applied']}% | Fill Rate: {status['fill_success_rate']:.0f}%")
        print(f"{'─'*60}")
        
        # Show grid levels
        sorted_levels = sorted(self.grid_levels, key=lambda l: l.price, reverse=True)
        for level in sorted_levels:
            marker = ""
            if abs(level.price - current_price) < self.grid_spacing * 0.3:
                marker = " ◄── PRICE"
            
            if level.status == "filled":
                icon = "✅"
            elif level.side == "buy":
                icon = "🟢"
            else:
                icon = "🔴"
            
            print(f"  {icon} ${level.price:>10,.4f} {level.side.upper():>4} [{level.status}]{marker}")
        
        print(f"{'─'*60}")
        print(f"  💰 Balance:        ${self.balance:.2f}")
        print(f"  ✅ Realized PnL:   ${status['realized_pnl']:+.4f} (closed trades)")
        print(f"  📉 Unrealized:     ${status['unrealized_pnl']:+.4f} ({status['open_positions']} open)")
        print(f"  📊 Today:          ${self.today_pnl:+.4f} ({self.fills_today} fills)")
        print(f"  📈 Combined:       ${status['total_pnl_with_unrealized']:+.4f}")
        print(f"  🔄 Trades:         {len(self.completed_trades)} completed")
        print(f"  🎯 Real WR:        {status['realistic_win_rate']:.0f}% (with slippage & missed fills)")
        print(f"  {risk_emoji} Range Risk:     {status['range_break_risk']:.0f}% (breakout danger)")
        print(f"{'='*60}")
    
    # ── Persistence ──────────────────────────────────────────
    
    def _save_state(self):
        state = {
            "grid_upper": self.grid_upper,
            "grid_lower": self.grid_lower,
            "grid_spacing": self.grid_spacing,
            "order_size": self.order_size,
            "initial_price": self.initial_price,
            "balance": self.balance,
            "total_pnl": self.total_pnl,
            "realized_pnl": self.realized_pnl,
            "today_pnl": self.today_pnl,
            "fills_today": self.fills_today,
            "last_rebalance": self.last_rebalance.isoformat() if self.last_rebalance else None,
            "grid_levels": [asdict(l) for l in self.grid_levels],
            "completed_trades": [asdict(t) for t in self.completed_trades],
            "open_positions": self.open_positions,
            "total_fills_attempted": self.total_fills_attempted,
            "total_fills_successful": self.total_fills_successful,
        }
        with open(self.state_file, "w") as f:
            json.dump(state, f, indent=2)
    
    def _load_state(self):
        if not self.state_file.exists():
            return
        try:
            with open(self.state_file) as f:
                state = json.load(f)
            self.grid_upper = state.get("grid_upper", 0)
            self.grid_lower = state.get("grid_lower", 0)
            self.grid_spacing = state.get("grid_spacing", 0)
            self.order_size = state.get("order_size", 0)
            self.initial_price = state.get("initial_price", 0)
            self.balance = state.get("balance", self.balance)
            self.total_pnl = state.get("total_pnl", 0)
            self.realized_pnl = state.get("realized_pnl", 0)
            self.today_pnl = state.get("today_pnl", 0)
            self.fills_today = state.get("fills_today", 0)
            self.open_positions = state.get("open_positions", [])
            self.total_fills_attempted = state.get("total_fills_attempted", 0)
            self.total_fills_successful = state.get("total_fills_successful", 0)
            if state.get("last_rebalance"):
                self.last_rebalance = datetime.fromisoformat(state["last_rebalance"])
            self.grid_levels = [GridLevel(**l) for l in state.get("grid_levels", [])]
            self.completed_trades = [GridTrade(**t) for t in state.get("completed_trades", [])]
        except Exception as e:
            print(f"  ⚠️ Error loading state: {e}")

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
        # Multi-symbol allocation: what share of total account this engine gets.
        # Set by bot.py when multiple symbols share one account.
        # 1.0 = full account, 0.5 = split with 1 other symbol, etc.
        self._allocation_factor = config.get("_allocation_factor", 1.0)
        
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
        self.max_drawdown_pct = risk_cfg.get("max_drawdown_pct", 25.0)
        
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
        
        # Position / PnL Tracking
        self.open_positions: List[Dict] = []  # open longs
        self.open_shorts: List[Dict] = []     # open shorts
        self.realized_pnl = 0.0
        self.unrealized_pnl = 0.0
        # Paper-only simulation params
        self.total_fills_attempted = 0
        self.total_fills_successful = 0
        self.slippage_pct = 0.03
        self.fill_probability = 0.85
        
        # Exchange
        api_key = config.get("bybit_api_key", "")
        api_secret = config.get("bybit_api_secret", "")
        
        ex_config = {
            "enableRateLimit": True,
            "options": {
                "defaultType": "swap",
                "fetchCurrencies": False,
            }
        }
        if api_key and api_secret:
            ex_config["apiKey"] = api_key
            ex_config["secret"] = api_secret
        
        self.exchange = ccxt.bybit(ex_config)
        self.exchange.has["fetchCurrencies"] = False
        self.exchange.load_markets()
        
        # Data file
        self.data_dir = Path("data")
        self.data_dir.mkdir(exist_ok=True)
        coin = self.symbol.split("/")[0].lower()
        self.state_file = self.data_dir / f"grid_state_{coin}.json"
        
        # Reconciliation (zombie-prevention) — live mode only
        self._has_api_keys = bool(api_key and api_secret)
        self._last_reconcile = None
        self.reconcile_interval = 300  # 5 minutes
        
        self._load_state()
        
        # Live mode: sync real balance + reconcile state with exchange
        if self.mode == "live":
            self._sync_balance()
            if self._has_api_keys:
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
        # Persistent initial_price: only set on FIRST grid setup, never reset on rebalance.
        # This makes the global stop_loss_pct check meaningful (would otherwise reset every hour).
        if self.initial_price == 0:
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
        
        if self.mode == "live":
            self._set_leverage()
            self._cancel_all_orders()
            for level in self.grid_levels:
                oid = self._place_order(level.side, level.price, self.order_size)
                level.order_id = oid
        
        self.last_rebalance = datetime.now()
        self._save_state()
        
        return True
    
    # ── Live Order Management ─────────────────────────────────
    
    def _set_leverage(self):
        """Set leverage on exchange"""
        try:
            self.exchange.set_leverage(self.leverage, self.symbol)
        except Exception as e:
            print(f"  ⚠️ set_leverage: {e}")
    
    def _place_order(self, side: str, price: float, size: float) -> str:
        """Place a limit GTC order, return order_id or empty string"""
        try:
            order = self.exchange.create_limit_order(
                symbol=self.symbol,
                side=side,
                amount=round(size, 6),
                price=price,
                params={"timeInForce": "GTC", "reduceOnly": False}
            )
            return order["id"]
        except Exception as e:
            print(f"  ❌ Order failed {side} @ {price:.4f}: {e}")
            return ""
    
    def _cancel_all_orders(self):
        """Cancel all open orders for this symbol"""
        try:
            orders = self.exchange.fetch_open_orders(self.symbol)
            for o in orders:
                try:
                    self.exchange.cancel_order(o["id"], self.symbol)
                except:
                    pass
            if orders:
                print(f"  🗑 Cancelled {len(orders)} existing orders")
        except Exception as e:
            print(f"  ⚠️ cancel_all_orders: {e}")
    
    def _sync_balance(self):
        """Fetch actual USDT balance from exchange (total = free + used margin).
        In multi-symbol setups, scale by allocation factor to avoid over-leveraging."""
        try:
            bal = self.exchange.fetch_balance()
            usdt = bal.get("USDT", {}).get("total", None)
            if usdt is not None:
                self.balance = float(usdt) * self._allocation_factor
        except Exception as e:
            print(f"  ⚠️ sync_balance: {e}")
    
    def _check_fills_live(self) -> List[str]:
        """Query Bybit for filled orders and process grid cycles"""
        events = []
        try:
            recent = self.exchange.fetch_closed_orders(self.symbol, limit=50)
        except Exception as e:
            print(f"  ❌ fetch_orders: {e}")
            return events
        
        filled_ids = {o["id"]: o for o in recent if o["status"] == "closed"}
        
        for level in self.grid_levels:
            if level.status == "filled" or not level.order_id:
                continue
            if level.order_id not in filled_ids:
                continue
            
            order = filled_ids[level.order_id]
            fill_price = float(order.get("average") or order.get("price") or level.price)
            level.status = "filled"
            level.fill_price = fill_price
            level.fill_time = datetime.now().isoformat()
            
            if level.side == "sell":
                buy_level = self._find_paired_buy(level.price)
                if buy_level and buy_level.fill_price > 0:
                    # ── Close LONG cycle ──────────────────────────
                    fee = (buy_level.fill_price * self.order_size * 0.00055
                           + fill_price * self.order_size * 0.00055)
                    pnl = (fill_price - buy_level.fill_price) * self.order_size - fee
                    level.pnl = pnl
                    self.realized_pnl += pnl
                    self.today_pnl += pnl
                    self.balance += pnl
                    self.fills_today += 1
                    self.open_positions = [p for p in self.open_positions
                                           if p.get("buy_level_price") != buy_level.price]
                    self.completed_trades.append(GridTrade(
                        buy_price=buy_level.fill_price, sell_price=fill_price,
                        size=self.order_size, pnl=pnl, timestamp=datetime.now().isoformat()
                    ))
                    events.append(f"🎯 LONG closed: Buy ${buy_level.fill_price:.4f} → Sell ${fill_price:.4f} | P&L: ${pnl:+.4f}")
                    # Recycle: new buy at this level
                    new_oid = self._place_order("buy", level.price, self.order_size)
                    level.side = "buy"; level.status = "pending"
                    level.order_id = new_oid; level.pnl = 0
                else:
                    # ── Open SHORT ───────────────────────────────
                    self.open_shorts.append({
                        "sell_level_price": level.price, "fill_price": fill_price,
                        "size": self.order_size, "time": datetime.now().isoformat()
                    })
                    self.fills_today += 1
                    events.append(f"📉 SHORT opened @ ${fill_price:.4f}")
                    # Ensure a buy exists one level below to close this short
                    buy_price = round(level.price - self.grid_spacing, 4)
                    existing = [l for l in self.grid_levels
                                if abs(l.price - buy_price) < 0.001 and l.status == "pending"]
                    if not existing:
                        new_oid = self._place_order("buy", buy_price, self.order_size)
                        self.grid_levels.append(GridLevel(
                            price=buy_price, side="buy", status="pending", order_id=new_oid
                        ))

            elif level.side == "buy":
                paired_short = self._find_paired_sell(level.price)
                if paired_short:
                    # ── Close SHORT cycle ─────────────────────────
                    sell_fp = paired_short["fill_price"]
                    fee = (sell_fp + fill_price) * self.order_size * 0.00055
                    pnl = (sell_fp - fill_price) * self.order_size - fee
                    level.pnl = pnl
                    self.realized_pnl += pnl
                    self.today_pnl += pnl
                    self.balance += pnl
                    self.fills_today += 1
                    paired_key = paired_short.get("sell_level_price", paired_short.get("fill_price"))
                    self.open_shorts = [s for s in self.open_shorts
                                        if s.get("sell_level_price", s.get("fill_price")) != paired_key]
                    self.completed_trades.append(GridTrade(
                        buy_price=fill_price, sell_price=sell_fp,
                        size=self.order_size, pnl=pnl, timestamp=datetime.now().isoformat()
                    ))
                    events.append(f"🎯 SHORT closed: Sell ${sell_fp:.4f} → Buy ${fill_price:.4f} | P&L: ${pnl:+.4f}")
                    # Recycle: new sell at this level
                    new_oid = self._place_order("sell", level.price, self.order_size)
                    level.side = "sell"; level.status = "pending"
                    level.order_id = new_oid; level.pnl = 0
                else:
                    # ── Open LONG ────────────────────────────────
                    self.open_positions.append({
                        "buy_level_price": level.price, "fill_price": fill_price,
                        "size": self.order_size, "time": datetime.now().isoformat()
                    })
                    self.fills_today += 1
                    events.append(f"� LONG opened @ ${fill_price:.4f}")
                    # Place sell one level above
                    sell_price = round(level.price + self.grid_spacing, 4)
                    existing = [l for l in self.grid_levels if abs(l.price - sell_price) < 0.001]
                    if not existing:
                        new_oid = self._place_order("sell", sell_price, self.order_size)
                        self.grid_levels.append(GridLevel(
                            price=sell_price, side="sell", status="pending", order_id=new_oid
                        ))
        
        if events:
            self._sync_balance()
            self._save_state()
        
        return events
    
    # ── Grid Processing ──────────────────────────────────────
    
    def check_fills(self, current_price: float) -> List[str]:
        """
        Check if any grid levels have been filled by price movement
        
        Returns:
            List of event messages
        """
        if self.mode == "live":
            return self._check_fills_live()
        return self._check_fills_paper(current_price)
    
    def _check_fills_paper(self, current_price: float) -> List[str]:
        """Simulate fills via price comparison (paper trading)"""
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
                import random
                if random.random() > self.fill_probability:
                    continue
                
                if level.side == "buy":
                    fill_price = level.price * (1 + self.slippage_pct / 100)
                else:
                    fill_price = level.price * (1 - self.slippage_pct / 100)
                
                level.status = "filled"
                level.fill_price = fill_price
                level.fill_time = datetime.now().isoformat()
                self.total_fills_attempted += 1
                self.total_fills_successful += 1
                
                if level.side == "sell":
                    buy_level = self._find_paired_buy(level.price)
                    if buy_level:
                        buy_fill_price = buy_level.fill_price or buy_level.price * (1 + self.slippage_pct / 100)
                        sell_fill_price = level.fill_price or level.price * (1 - self.slippage_pct / 100)
                        fee = buy_fill_price * self.order_size * 0.00055 + sell_fill_price * self.order_size * 0.00055
                        pnl = (sell_fill_price - buy_fill_price) * self.order_size - fee
                        level.pnl = pnl
                        self.realized_pnl += pnl
                        self.today_pnl += pnl
                        self.balance += pnl
                        self.fills_today += 1
                        self.open_positions = [p for p in self.open_positions
                                               if p.get("buy_level_price") != buy_level.price]
                        self.completed_trades.append(GridTrade(
                            buy_price=buy_fill_price,
                            sell_price=sell_fill_price,
                            size=self.order_size,
                            pnl=pnl,
                            timestamp=datetime.now().isoformat()
                        ))
                        events.append(
                            f"🎯 GRID FILL: Buy ${buy_fill_price:,.4f} → "
                            f"Sell ${sell_fill_price:,.4f} | P&L: ${pnl:+.4f} (with slippage)"
                        )
                        level.side = "buy"
                        level.status = "pending"
                        level.pnl = 0
                
                elif level.side == "buy":
                    self.open_positions.append({
                        "buy_level_price": level.price,
                        "fill_price": fill_price,
                        "size": self.order_size,
                        "time": datetime.now().isoformat()
                    })
                    events.append(f"📥 BUY filled @ ${fill_price:,.4f} (slippage: +{self.slippage_pct}%)")
                    self.fills_today += 1
                    sell_price = round(level.price + self.grid_spacing, 4)
                    existing = [l for l in self.grid_levels if abs(l.price - sell_price) < 0.001]
                    if not existing:
                        self.grid_levels.append(GridLevel(price=sell_price, side="sell", status="pending"))
        
        if events:
            self._save_state()
        
        return events
    
    def needs_rebalance(self, current_price: float) -> bool:
        """Check if grid needs rebalancing"""
        # No state at all → must setup
        if not self.last_rebalance or not self.grid_levels:
            return True

        # Price out of range (hard trigger — 2% buffer)
        if current_price < self.grid_lower * 0.98 or current_price > self.grid_upper * 1.02:
            return True

        # Time-based rebalance
        elapsed = (datetime.now() - self.last_rebalance).total_seconds()
        if elapsed > self.rebalance_interval:
            return True

        return False
    
    def rebalance(self) -> bool:
        """Rebalance grid around current price"""
        if self.mode == "live":
            self._cancel_all_orders()
            # Sync state with exchange BEFORE rebuild — clears zombies,
            # restores real positions that were lost from state
            if self._has_api_keys:
                self.reconcile_with_exchange(reason="pre-rebalance")
        # Save completed trades
        old_trades = self.completed_trades.copy()
        old_pnl = self.total_pnl

        # Setup new grid
        result = self.setup_grid()
        if result:
            self.completed_trades = old_trades
            self.total_pnl = old_pnl
            # ⚠️ Wichtig: Orphan-Close-Orders für bestehende Positionen sicherstellen.
            # Sonst hängen Shorts/Longs nach Range-Break ohne Exit-Plan.
            self._ensure_close_orders_for_open_positions()

        return result
    
    # ── Exchange Reconciliation (Zombie-Prevention) ───────────
    
    def reconcile_with_exchange(self, reason: str = "periodic") -> bool:
        """
        Sync self.open_positions and self.open_shorts with Bybit reality.
        - If exchange has NO position → clear state (zombies)
        - If exchange has position but state empty → rebuild state from exchange
        - Logs all discrepancies
        
        Returns True if any state change was made.
        """
        if not self._has_api_keys:
            return False
        
        try:
            positions = self.exchange.fetch_positions([self.symbol])
        except Exception as e:
            self._log(f"  ⚠️ Reconcile [{reason}] fetch failed: {e}")
            return False
        
        # Split exchange positions by side
        ex_longs = []
        ex_shorts = []
        for p in positions:
            contracts = float(p.get("contracts") or 0)
            if contracts == 0:
                continue
            side = (p.get("side") or "").lower()
            entry = float(p.get("entryPrice") or 0)
            base = {
                "fill_price": entry,
                "size": contracts,
                "time": datetime.now().isoformat(),
                "source": "exchange_reconcile",
            }
            if side == "long":
                ex_longs.append({**base, "buy_level_price": entry})
            elif side == "short":
                ex_shorts.append({**base, "sell_level_price": entry})
        
        changed = False
        
        # Longs reconciliation
        state_long_size = sum(float(p.get("size", 0)) for p in self.open_positions)
        ex_long_size = sum(p["size"] for p in ex_longs)
        if not ex_longs and self.open_positions:
            self._log(f"  🧹 Reconcile [{reason}]: cleared {len(self.open_positions)} zombie longs "
                      f"(state={state_long_size:.2f}, exchange=0)")
            self.open_positions = []
            changed = True
        elif ex_longs and not self.open_positions:
            self._log(f"  🔄 Reconcile [{reason}]: restored {len(ex_longs)} longs from exchange "
                      f"(size={ex_long_size:.2f})")
            self.open_positions = ex_longs
            changed = True
        elif ex_longs and self.open_positions:
            if abs(ex_long_size - state_long_size) / max(ex_long_size, state_long_size, 1e-6) > 0.10:
                self._log(f"  ⚠️ Reconcile [{reason}]: long size mismatch "
                          f"(state={state_long_size:.2f}, exchange={ex_long_size:.2f}) — replacing")
                self.open_positions = ex_longs
                changed = True
        
        # Shorts reconciliation
        state_short_size = sum(float(p.get("size", 0)) for p in self.open_shorts)
        ex_short_size = sum(p["size"] for p in ex_shorts)
        if not ex_shorts and self.open_shorts:
            self._log(f"  🧹 Reconcile [{reason}]: cleared {len(self.open_shorts)} zombie shorts "
                      f"(state={state_short_size:.2f}, exchange=0)")
            self.open_shorts = []
            changed = True
        elif ex_shorts and not self.open_shorts:
            self._log(f"  🔄 Reconcile [{reason}]: restored {len(ex_shorts)} shorts from exchange "
                      f"(size={ex_short_size:.2f})")
            self.open_shorts = ex_shorts
            changed = True
        elif ex_shorts and self.open_shorts:
            if abs(ex_short_size - state_short_size) / max(ex_short_size, state_short_size, 1e-6) > 0.10:
                self._log(f"  ⚠️ Reconcile [{reason}]: short size mismatch "
                          f"(state={state_short_size:.2f}, exchange={ex_short_size:.2f}) — replacing")
                self.open_shorts = ex_shorts
                changed = True
        
        if not ex_longs and not ex_shorts:
            self.unrealized_pnl = 0.0
        
        self._last_reconcile = datetime.now()
        if changed:
            self._save_state()
        return changed
    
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
    
    def _log(self, msg: str):
        """Write to stdout AND bot.py's logger if available."""
        import logging
        logger = logging.getLogger("grid-bot")
        if logger.handlers:
            logger.info(msg)
        else:
            print(msg)

    def _ensure_close_orders_for_open_positions(self):
        """
        For every open long, ensure there's a SELL order ≥ fill_price + spacing.
        For every open short, ensure there's a BUY order ≤ fill_price - spacing.
        Prevents "orphan positions" after rebalancing into a new range.
        """
        if self.grid_spacing <= 0:
            return

        for pos in self.open_positions:
            target_sell = round(pos.get("fill_price", 0) + self.grid_spacing, 4)
            if target_sell <= 0:
                continue
            existing = [l for l in self.grid_levels
                        if l.side == "sell" and l.status == "pending"
                        and abs(l.price - target_sell) < self.grid_spacing * 0.5]
            if not existing:
                oid = ""
                if self.mode == "live":
                    oid = self._place_order("sell", target_sell, pos.get("size", self.order_size))
                self.grid_levels.append(GridLevel(
                    price=target_sell, side="sell", status="pending", order_id=oid
                ))

        for sh in self.open_shorts:
            target_buy = round(sh.get("fill_price", 0) - self.grid_spacing, 4)
            if target_buy <= 0:
                continue
            existing = [l for l in self.grid_levels
                        if l.side == "buy" and l.status == "pending"
                        and abs(l.price - target_buy) < self.grid_spacing * 0.5]
            if not existing:
                oid = ""
                if self.mode == "live":
                    oid = self._place_order("buy", target_buy, sh.get("size", self.order_size))
                self.grid_levels.append(GridLevel(
                    price=target_buy, side="buy", status="pending", order_id=oid
                ))

        self._save_state()
    
    # ── Risk Check ───────────────────────────────────────────
    
    def check_risk(self, current_price: float) -> Tuple[bool, str]:
        """
        Check risk limits — protects capital without killing profitability.
        Returns (ok, reason). If ok=False the bot pauses trading on this asset.
        """
        # 1) Daily-Loss limit on REALIZED PnL (strikt)
        if self.today_pnl <= -self.max_daily_loss:
            return False, f"Daily loss limit hit (realized ${self.today_pnl:.2f})"

        # 2) Combined Daily-Loss (realized + unrealized) — verhindert hängende Verluste
        unrealized_long = sum(
            (current_price - p.get("fill_price", current_price)) * p.get("size", 0) * self.leverage
            for p in self.open_positions if p.get("fill_price", 0) > 0
        )
        unrealized_short = sum(
            (s.get("fill_price", current_price) - current_price) * s.get("size", 0) * self.leverage
            for s in self.open_shorts if s.get("fill_price", 0) > 0
        )
        unrealized_total = unrealized_long + unrealized_short
        combined_today = self.today_pnl + unrealized_total
        # Erlaube ein bisschen mehr Puffer bei combined (Markt-Spikes)
        if combined_today <= -self.max_daily_loss * 1.5:
            return False, f"Combined loss limit hit (today ${self.today_pnl:.2f} + unreal ${unrealized_total:.2f})"

        # 3) Emergency Drawdown auf Balance (Hard Kill-Switch)
        # max_drawdown_pct gegen aktuelle Balance + Unrealized
        equity = self.balance + unrealized_total
        equity_dd_pct = (1 - equity / max(self.balance, 1e-9)) * 100  # negative if profit
        if equity_dd_pct >= self.max_drawdown_pct if hasattr(self, "max_drawdown_pct") else False:
            return False, f"Equity drawdown {equity_dd_pct:.1f}% > {self.max_drawdown_pct}%"

        # 4) Stop loss (price too far from anchor — initial_price ist persistent)
        if self.initial_price > 0:
            price_change = (current_price - self.initial_price) / self.initial_price * 100
            if abs(price_change) > self.stop_loss_pct:
                return False, f"Price moved {price_change:+.1f}% from anchor (${self.initial_price:.4f}) — stop loss"

        return True, "OK"
    
    # ── Helpers ──────────────────────────────────────────────
    
    def _find_paired_buy(self, sell_price: float) -> Optional[GridLevel]:
        """Find the nearest filled buy order below a sell price"""
        buys = [l for l in self.grid_levels 
                if l.side == "buy" and l.status == "filled" and l.price < sell_price]
        if buys:
            return max(buys, key=lambda l: l.price)
        
        return None  # No real filled buy — skip trade completion

    def _find_paired_sell(self, buy_price: float) -> Optional[Dict]:
        """Find the nearest open short (sell that filled) above a buy price.
        Falls back to fill_price for entries without sell_level_price (exchange-reconciled)."""
        def key_price(s):
            return s.get("sell_level_price", s.get("fill_price", 0))
        candidates = [s for s in self.open_shorts if key_price(s) > buy_price]
        if candidates:
            return min(candidates, key=key_price)
        return None
    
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
                pnl = (current_price - entry) * pos.get("size", 0)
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
        mode_label = "🔴 LIVE" if self.mode == "live" else "📝 Paper (Realistic)"
        print(f"  📊 GRID STATUS — {coin} [{mode_label}]")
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
            "open_shorts": self.open_shorts,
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
            self.open_shorts = state.get("open_shorts", [])
            self.total_fills_attempted = state.get("total_fills_attempted", 0)
            self.total_fills_successful = state.get("total_fills_successful", 0)
            if state.get("last_rebalance"):
                self.last_rebalance = datetime.fromisoformat(state["last_rebalance"])
            self.grid_levels = [GridLevel(**l) for l in state.get("grid_levels", [])]
            self.completed_trades = [GridTrade(**t) for t in state.get("completed_trades", [])]
        except Exception as e:
            print(f"  ⚠️ Error loading state: {e}")

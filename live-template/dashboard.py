#!/usr/bin/env python3
"""
dashboard.py — Live Terminal Dashboard for Multi-Asset Grid Bot
================================================================
Displays all configured symbols side-by-side with per-asset stats,
grid levels, and combined portfolio totals.

Usage:
  python3 dashboard.py
"""

import json
import time
import ccxt
from pathlib import Path
from datetime import datetime

from rich.live import Live
from rich.layout import Layout
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich.console import Console
from rich import box as rbox


CONFIG_FILE = Path("config.json")
REFRESH_SEC = 3


# ── Helpers ──────────────────────────────────────────────────

def load_config() -> dict:
    with open(CONFIG_FILE, encoding="utf-8") as f:
        return json.load(f)


def state_file_for(symbol: str) -> Path:
    coin = symbol.split("/")[0].lower()
    return Path(f"data/grid_state_{coin}.json")


def load_state(state_file: Path) -> dict:
    if not state_file.exists():
        return {}
    try:
        with open(state_file, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def fetch_price(exchange, symbol: str) -> float:
    try:
        return exchange.fetch_ticker(symbol).get("last", 0)
    except Exception:
        return 0.0


def pnl_color(val: float) -> str:
    return "green" if val >= 0 else "red"


def compute_unrealized(state: dict, price: float, leverage: int) -> float:
    longs = sum(
        (price - p.get("fill_price", price)) * p.get("size", 0) * leverage
        for p in state.get("open_positions", []) if p.get("fill_price", 0) > 0
    )
    shorts = sum(
        (p.get("fill_price", price) - price) * p.get("size", 0) * leverage
        for p in state.get("open_shorts", []) if p.get("fill_price", 0) > 0
    )
    return longs + shorts


# ── Per-Asset Panel ───────────────────────────────────────────

def build_asset_column(symbol: str, state: dict, price: float,
                       leverage: int, allocation_factor: float) -> Layout:
    """Build a vertical column showing stats + grid + positions for one asset."""
    coin = symbol.split("/")[0]

    grid_levels      = state.get("grid_levels", [])
    grid_upper       = state.get("grid_upper", 0.0)
    grid_lower       = state.get("grid_lower", 0.0)
    grid_spacing     = state.get("grid_spacing", 0.0)
    order_size       = state.get("order_size", 0.0)
    balance          = state.get("balance", 0.0)
    realized_pnl     = state.get("realized_pnl", 0.0)
    today_pnl        = state.get("today_pnl", 0.0)
    fills_today      = state.get("fills_today", 0)
    open_positions   = state.get("open_positions", [])
    open_shorts      = state.get("open_shorts", [])
    completed_trades = state.get("completed_trades", [])

    unrealized = compute_unrealized(state, price, leverage)
    wins     = len([t for t in completed_trades if t.get("pnl", 0) > 0])
    n_trades = len(completed_trades)
    win_rate = (wins / n_trades * 100) if n_trades else 0.0

    range_size = grid_upper - grid_lower
    if range_size > 0 and price > 0:
        min_dist    = min(grid_upper - price, price - grid_lower)
        range_risk  = max(0.0, min(100.0, 100 - min_dist / range_size * 100))
    else:
        range_risk  = 0.0
    risk_color = "green" if range_risk < 30 else "yellow" if range_risk < 60 else "red"

    # ── Column layout: header(3) + stats(12) + grid(flex) + positions(8)
    col = Layout()
    col.split_column(
        Layout(name="asset_header", size=3),
        Layout(name="asset_stats",  size=11),
        Layout(name="asset_grid",   ratio=2),
        Layout(name="asset_pos",    ratio=1, minimum_size=6),
    )

    # ── Header (coin + price) ─────────────────────────────────
    h = Text(justify="center")
    h.append(f"{coin}  ", style="bold cyan")
    h.append(f"${price:,.6f}" if price < 1 else f"${price:,.4f}", style="bold white")
    col["asset_header"].update(Panel(h, box=rbox.HEAVY, border_style="cyan"))

    # ── Stats ─────────────────────────────────────────────────
    st = Table(show_header=False, box=None, padding=(0, 1), expand=True)
    st.add_column("K", style="dim", width=11)
    st.add_column("V", style="bold")

    combined = realized_pnl + unrealized
    st.add_row("💰 Alloc",      f"${balance:.2f}  [dim]({allocation_factor:.0%})[/]")
    st.add_row("✅ Realized",   f"[{pnl_color(realized_pnl)}]${realized_pnl:+.4f}[/]")
    st.add_row("📉 Unreal",     f"[{pnl_color(unrealized)}]${unrealized:+.4f}[/]  "
                                f"({len(open_positions)}L/{len(open_shorts)}S)")
    st.add_row("📈 Combined",   f"[{pnl_color(combined)}]${combined:+.4f}[/]")
    st.add_row("📊 Today",      f"[{pnl_color(today_pnl)}]${today_pnl:+.4f}[/] ({fills_today}f)")
    st.add_row("🏆 WR",         f"{win_rate:.0f}% ({wins}/{n_trades})")
    risk_val = Text(f"{range_risk:.0f}%", style=risk_color)
    st.add_row("⚠  Risk",       risk_val)
    sp_pct = (grid_spacing / price * 100) if price else 0
    st.add_row("📐 Spacing",    f"${grid_spacing:.4f} ({sp_pct:.2f}%)")
    st.add_row("📦 Size",       f"{order_size:.4f}")

    col["asset_stats"].update(Panel(st, title="Stats", border_style="blue"))

    # ── Grid levels ───────────────────────────────────────────
    gl = Table(show_header=False, box=None, padding=(0, 1), expand=True)
    gl.add_column("ic", width=2)
    gl.add_column("price", style="bold")
    gl.add_column("side",  width=4)
    gl.add_column("mark",  style="bold cyan")

    for level in sorted(grid_levels, key=lambda l: l.get("price", 0), reverse=True):
        lp     = level.get("price", 0)
        side   = level.get("side", "")
        status = level.get("status", "")
        near   = price > 0 and grid_spacing > 0 and abs(lp - price) < grid_spacing * 0.45
        mark   = "◄" if near else ""

        if status == "filled":
            ic = "✅"; ps = "dim"
        elif side == "buy":
            ic = "[green]▲[/]"; ps = "green"
        else:
            ic = "[red]▼[/]";   ps = "red"

        price_str = f"${lp:,.6f}" if lp < 1 else f"${lp:,.4f}"
        gl.add_row(ic, f"[{ps}]{price_str}[/]", side.upper()[:3], mark)

    col["asset_grid"].update(Panel(gl, title=f"Grid ({grid_lower:.4f}—{grid_upper:.4f})",
                                   border_style="blue"))

    # ── Open positions ────────────────────────────────────────
    pt = Table(show_header=True, box=rbox.SIMPLE, padding=(0, 1), expand=True)
    pt.add_column("Dir",       width=5)
    pt.add_column("Entry",     width=10)
    pt.add_column("Size",      width=7)
    pt.add_column("PnL",       width=9)

    all_pos = [("LONG", p) for p in open_positions] + [("SHORT", p) for p in open_shorts]
    for direction, pos in sorted(all_pos, key=lambda x: x[1].get("fill_price", 0), reverse=True)[:5]:
        entry = pos.get("fill_price", 0)
        sz    = pos.get("size", 0)
        if direction == "LONG":
            pos_pnl = (price - entry) * sz * leverage if entry > 0 and price > 0 else 0
            dir_str = "[green]LONG[/]"
        else:
            pos_pnl = (entry - price) * sz * leverage if entry > 0 and price > 0 else 0
            dir_str = "[red]SHORT[/]"
        entry_str = f"${entry:,.6f}" if entry < 1 else f"${entry:,.4f}"
        pt.add_row(dir_str, entry_str, f"{sz:.3f}",
                   f"[{pnl_color(pos_pnl)}]${pos_pnl:+.3f}[/]")
    if not open_positions and not open_shorts:
        pt.add_row("—", "—", "—", "—")

    col["asset_pos"].update(Panel(pt,
        title=f"Positions ({len(open_positions)}L/{len(open_shorts)}S)",
        border_style="blue"))

    return col


# ── Main Dashboard ────────────────────────────────────────────

def build_dashboard(cfg: dict, asset_data: list) -> Layout:
    """
    asset_data: list of dicts with keys: symbol, state, price, alloc
    """
    mode     = cfg.get("mode", "paper")
    leverage = cfg.get("leverage", 3)

    # ── Portfolio aggregates ──────────────────────────────────
    total_balance   = sum(a["state"].get("balance", 0) for a in asset_data)
    total_realized  = sum(a["state"].get("realized_pnl", 0) for a in asset_data)
    total_today     = sum(a["state"].get("today_pnl", 0) for a in asset_data)
    total_unreal    = sum(compute_unrealized(a["state"], a["price"], leverage) for a in asset_data)
    total_fills     = sum(a["state"].get("fills_today", 0) for a in asset_data)
    total_trades    = sum(len(a["state"].get("completed_trades", [])) for a in asset_data)
    total_longs     = sum(len(a["state"].get("open_positions", [])) for a in asset_data)
    total_shorts    = sum(len(a["state"].get("open_shorts", [])) for a in asset_data)

    # ── Combined recent trades (all assets, time-sorted) ──────
    all_trades = []
    for a in asset_data:
        coin = a["symbol"].split("/")[0]
        for t in a["state"].get("completed_trades", []):
            all_trades.append((coin, t))
    all_trades.sort(key=lambda x: x[1].get("timestamp", ""), reverse=True)

    # ── Layout ────────────────────────────────────────────────
    layout = Layout()
    layout.split_column(
        Layout(name="header",  size=3),
        Layout(name="totals",  size=5),
        Layout(name="assets",  ratio=1),
        Layout(name="trades",  size=8),
        Layout(name="footer",  size=3),
    )

    # Dynamic asset columns (N symbols = N columns)
    asset_layouts = [Layout(name=f"asset_{i}") for i in range(len(asset_data))]
    layout["assets"].split_row(*asset_layouts)

    # ── HEADER ────────────────────────────────────────────────
    h = Text(justify="center")
    h.append("⚡ MULTI-ASSET GRID BOT  ", style="bold white")
    syms = " + ".join(a["symbol"].split("/")[0] for a in asset_data)
    h.append(syms, style="bold cyan")
    h.append("  │  ", style="dim")
    if mode == "live":
        h.append("🔴 LIVE", style="bold red")
    else:
        h.append("📝 PAPER", style="bold yellow")
    h.append("  │  ", style="dim")
    h.append(f"{leverage}x lev", style="bold")
    h.append("  │  ", style="dim")
    h.append(datetime.now().strftime("%H:%M:%S"), style="dim")
    layout["header"].update(Panel(h, box=rbox.DOUBLE, border_style="bright_blue"))

    # ── PORTFOLIO TOTALS ──────────────────────────────────────
    total_combined = total_realized + total_unreal
    tt = Table(show_header=False, box=None, padding=(0, 2), expand=True)
    tt.add_column("K1", style="dim", width=12)
    tt.add_column("V1", style="bold", width=18)
    tt.add_column("K2", style="dim", width=12)
    tt.add_column("V2", style="bold", width=18)
    tt.add_column("K3", style="dim", width=12)
    tt.add_column("V3", style="bold")

    tt.add_row(
        "💰 Balance",   f"${total_balance:.2f}",
        "✅ Realized",  f"[{pnl_color(total_realized)}]${total_realized:+.2f}[/]",
        "📉 Unreal",    f"[{pnl_color(total_unreal)}]${total_unreal:+.2f}[/]",
    )
    tt.add_row(
        "📈 Combined",  f"[{pnl_color(total_combined)}]${total_combined:+.2f}[/]",
        "📊 Today",     f"[{pnl_color(total_today)}]${total_today:+.2f}[/] ({total_fills}f)",
        "🔢 Trades",    f"{total_trades}  [dim]({total_longs}L/{total_shorts}S open)[/]",
    )
    layout["totals"].update(Panel(tt, title="[bold white]📊 Portfolio Total[/]",
                                  border_style="magenta"))

    # ── PER-ASSET COLUMNS ─────────────────────────────────────
    for i, a in enumerate(asset_data):
        col = build_asset_column(a["symbol"], a["state"], a["price"],
                                  leverage, a["alloc"])
        asset_layouts[i].update(col)

    # ── COMBINED RECENT TRADES ────────────────────────────────
    tbl = Table(show_header=True, box=rbox.SIMPLE_HEAVY, padding=(0, 1), expand=True)
    tbl.add_column("Coin",  style="bold cyan", width=6)
    tbl.add_column("Buy",   style="green", width=12)
    tbl.add_column("Sell",  style="red",   width=12)
    tbl.add_column("Size",  style="dim",   width=9)
    tbl.add_column("P&L",   width=11)
    tbl.add_column("Time",  style="dim",   width=9)

    for coin, t in all_trades[:15]:
        pnl = t.get("pnl", 0)
        ts  = t.get("timestamp", "")
        ts  = ts[11:19] if len(ts) >= 19 else "—"
        bp = t.get("buy_price", 0)
        sp = t.get("sell_price", 0)
        bp_s = f"${bp:,.6f}" if bp < 1 else f"${bp:,.4f}"
        sp_s = f"${sp:,.6f}" if sp < 1 else f"${sp:,.4f}"
        tbl.add_row(
            coin, bp_s, sp_s,
            f"{t.get('size', 0):.3f}",
            f"[{pnl_color(pnl)}]${pnl:+.4f}[/]",
            ts,
        )
    if not all_trades:
        tbl.add_row("—", "—", "—", "—", "—", "—")

    layout["trades"].update(Panel(tbl,
        title=f"[bold white]Recent Trades (combined, showing last 15 of {total_trades})[/]",
        border_style="blue"))

    # ── FOOTER ────────────────────────────────────────────────
    last_rebalances = [a["state"].get("last_rebalance") for a in asset_data
                       if a["state"].get("last_rebalance")]
    last_rb = max(last_rebalances)[:16].replace("T", " ") if last_rebalances else "—"
    ft = Text(justify="center")
    ft.append(f"Last rebalance: {last_rb}", style="dim")
    ft.append("  │  ", style="dim")
    ft.append(f"Refresh: {REFRESH_SEC}s", style="dim")
    ft.append("  │  ", style="dim")
    ft.append("Ctrl+C to exit", style="dim italic")
    layout["footer"].update(Panel(ft, box=rbox.SIMPLE, border_style="dim"))

    return layout


# ── Main ──────────────────────────────────────────────────────

def main():
    console = Console()

    console.print("[bold cyan]⚡ Multi-Asset Grid Bot Dashboard[/] starting...")
    console.print("[dim]  → loading config...[/]")

    try:
        cfg = load_config()
    except Exception as e:
        console.print(f"[bold red]❌ Konnte config.json nicht laden:[/] {e}")
        return

    symbols = cfg.get("symbols") or [cfg.get("symbol", "SOL/USDT:USDT")]
    alloc_factor = 1.0 / len(symbols)

    console.print(f"[dim]  → {len(symbols)} symbols: {', '.join(s.split('/')[0] for s in symbols)}[/]")
    console.print(f"[dim]  → connecting to Bybit (public API)...[/]")

    try:
        exchange = ccxt.bybit({
            "enableRateLimit": True,
            "options": {"defaultType": "swap", "fetchCurrencies": False},
        })
        exchange.has["fetchCurrencies"] = False
    except Exception as e:
        console.print(f"[bold red]❌ Bybit-Verbindung fehlgeschlagen:[/] {e}")
        return

    # ── Terminal-Size Check ────────────────────────────────────
    h, w = console.size.height, console.size.width
    min_w = max(100, 55 * len(symbols))
    if h < 35 or w < min_w:
        console.print(f"[bold yellow]⚠️  Terminal {w}×{h} — empfohlen mind. {min_w}×35[/]")
        console.print("[dim]   Dashboard läuft trotzdem, Layout kann eng sein.[/]\n")

    console.print("[bold green]✅ Dashboard starts now...[/]\n")
    time.sleep(0.5)

    with Live(console=console, refresh_per_second=1, screen=True, transient=False) as live:
        while True:
            try:
                # Load state + price for each symbol
                asset_data = []
                for sym in symbols:
                    sf = state_file_for(sym)
                    state = load_state(sf)
                    price = fetch_price(exchange, sym)
                    asset_data.append({
                        "symbol": sym,
                        "state":  state,
                        "price":  price,
                        "alloc":  alloc_factor,
                    })
                live.update(build_dashboard(cfg, asset_data))
            except KeyboardInterrupt:
                break
            except Exception as e:
                live.update(Panel(f"[red]Dashboard error:[/] {e}\n[dim]retry in {REFRESH_SEC}s...[/]"))
            time.sleep(REFRESH_SEC)


if __name__ == "__main__":
    main()

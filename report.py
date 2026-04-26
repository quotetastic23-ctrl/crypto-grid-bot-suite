#!/usr/bin/env python3
"""
report.py — Performance-Report für alle Paper Grid Bots
========================================================
Nutzung:
  python3 report.py                 # Gesamt-Übersicht
  python3 report.py --today         # Nur heutige Performance
  python3 report.py --since 6       # Seit 06:00 heute
  python3 report.py --assets         # Breakdown pro Asset
  python3 report.py --live          # Inkl. Live-Bot
  python3 report.py --save          # Report zusätzlich als Markdown speichern
"""
from __future__ import annotations
import argparse
import json
import sys
import glob
from pathlib import Path
from datetime import datetime, date, timedelta
from collections import defaultdict

from rich.console import Console
from rich.table import Table
from rich import box as rbox

console = Console()

BASE = Path(__file__).parent

BOTS = [
    ("📊", "Classic Grid",   "bybit-grid-bot"),
    ("🎲", "Fib Grid",       "bybit-grid-fib"),
    ("📈", "Trend Grid",     "bybit-grid-trend"),
    ("🌊", "ATR Grid",       "bybit-grid-atr"),
    ("📐", "Log Grid",       "bybit-grid-log"),
    ("🎯", "BB Grid",        "bybit-grid-bb"),
    ("📊", "RSI Grid",       "bybit-grid-rsi"),
    ("🎚️", "Regime Grid",    "bybit-grid-regime"),
    ("🔗", "Paired Grid",    "bybit-grid-paired"),
    ("💸", "Funding Grid",   "bybit-grid-funding"),
    ("🔀", "AntiCorr Grid",  "bybit-grid-anticorr"),
]
LIVE = ("🔴", "Live WIF+DOGE", "bybit-grid-bot-live-WIF-DOGE")

START_BALANCE = 1000.0


# ────────────────────────────────────────────────────────────────────────────
# Data loading

def load_trades(bot_dir: str, multi_asset: bool = False) -> tuple[list[dict], dict]:
    """
    Return (trades, meta). Trades is a list of completed trade dicts with
    keys: pnl, timestamp, symbol.
    meta contains: balance, realized_pnl, fills_today, num_assets.
    """
    base = BASE / bot_dir / "data"
    if not base.exists():
        return [], {}

    trades: list[dict] = []
    balance = 0.0
    realized = 0.0
    fills = 0
    assets = set()

    # 1) Per-asset files (grid_state_<coin>.json) take precedence if present
    per_asset = sorted(glob.glob(str(base / "grid_state_*.json")))
    per_asset = [p for p in per_asset if not p.endswith("grid_state.json")]

    if per_asset:
        for f in per_asset:
            coin = Path(f).stem.replace("grid_state_", "").upper()
            assets.add(coin)
            with open(f) as fh:
                d = json.load(fh)
            for t in d.get("completed_trades", []):
                t = dict(t)
                t.setdefault("symbol", coin)
                trades.append(t)
            balance += d.get("balance", 0)
            realized += d.get("realized_pnl", 0)
            fills += d.get("fills_today", 0)
    else:
        # 2) Aggregate file (runner.py writes this)
        agg = base / "grid_state.json"
        if agg.exists():
            with open(agg) as fh:
                d = json.load(fh)
            for t in d.get("completed_trades", []):
                trades.append(dict(t))
                s = t.get("symbol", "")
                if s:
                    assets.add(s.split("/")[0])
            balance = d.get("balance", 0)
            realized = d.get("realized_pnl", 0)
            fills = d.get("fills_today", 0)

    return trades, {
        "balance": balance,
        "realized": realized,
        "fills": fills,
        "num_assets": len(assets),
        "assets": sorted(assets),
    }


def filter_trades(trades: list[dict], cutoff: datetime | None) -> list[dict]:
    if cutoff is None:
        return trades
    out = []
    for t in trades:
        ts = t.get("timestamp", "")
        if not ts:
            continue
        try:
            if datetime.fromisoformat(ts) >= cutoff:
                out.append(t)
        except ValueError:
            continue
    return out


# ────────────────────────────────────────────────────────────────────────────
# Stats

def compute_stats(trades: list[dict]) -> dict:
    if not trades:
        return {
            "count": 0, "pnl": 0.0, "wins": 0, "losses": 0, "wr": 0.0,
            "avg_win": 0.0, "avg_loss": 0.0, "best": 0.0, "worst": 0.0,
            "profit_factor": 0.0,
            "max_dd": 0.0, "max_dd_pct": 0.0, "current_dd": 0.0,
            "worst_day": 0.0, "best_day": 0.0,
            "sharpe_like": 0.0, "days_active": 0,
        }
    pnls = [float(t.get("pnl", 0) or 0) for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gross_w = sum(wins)
    gross_l = abs(sum(losses))
    pf = gross_w / gross_l if gross_l > 0 else float("inf") if gross_w > 0 else 0.0
    
    # ── Drawdown & Equity-Curve ────────────────────────────
    ts_pnl = []
    for t in trades:
        ts = t.get("timestamp", "")
        if not ts:
            continue
        try:
            ts_pnl.append((datetime.fromisoformat(ts), float(t.get("pnl", 0) or 0)))
        except ValueError:
            continue
    ts_pnl.sort(key=lambda x: x[0])
    
    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    max_dd_pct = 0.0
    curve = []
    for ts, pnl in ts_pnl:
        equity += pnl
        if equity > peak:
            peak = equity
        dd = peak - equity
        if dd > max_dd:
            max_dd = dd
            max_dd_pct = (dd / peak * 100) if peak > 0 else 0.0
        curve.append((ts, equity))
    current_dd = peak - equity if ts_pnl else 0.0
    
    # ── Daily PnL stats ─────────────────────────────────────
    daily = defaultdict(float)
    for ts, pnl in ts_pnl:
        daily[ts.date()] += pnl
    daily_pnls = list(daily.values())
    worst_day = min(daily_pnls) if daily_pnls else 0.0
    best_day = max(daily_pnls) if daily_pnls else 0.0
    
    # Sharpe-like: mean_daily / std_daily (no risk-free rate, trading days)
    if len(daily_pnls) > 1:
        mean_d = sum(daily_pnls) / len(daily_pnls)
        var = sum((p - mean_d) ** 2 for p in daily_pnls) / len(daily_pnls)
        std_d = var ** 0.5
        sharpe_like = mean_d / std_d if std_d > 0 else 0.0
    else:
        sharpe_like = 0.0
    
    return {
        "count": len(pnls),
        "pnl": sum(pnls),
        "wins": len(wins),
        "losses": len(losses),
        "wr": len(wins) / len(pnls) * 100 if pnls else 0.0,
        "avg_win": sum(wins) / len(wins) if wins else 0.0,
        "avg_loss": sum(losses) / len(losses) if losses else 0.0,
        "best": max(pnls) if pnls else 0.0,
        "worst": min(pnls) if pnls else 0.0,
        "profit_factor": pf,
        "max_dd": max_dd,
        "max_dd_pct": max_dd_pct,
        "current_dd": current_dd,
        "worst_day": worst_day,
        "best_day": best_day,
        "sharpe_like": sharpe_like,
        "days_active": len(daily_pnls),
    }


def per_asset_breakdown(trades: list[dict]) -> list[tuple[str, dict]]:
    by = defaultdict(list)
    for t in trades:
        sym = (t.get("symbol") or "?").split("/")[0].upper()
        by[sym].append(t)
    rows = [(sym, compute_stats(ts)) for sym, ts in by.items()]
    rows.sort(key=lambda r: -r[1]["pnl"])
    return rows


# ────────────────────────────────────────────────────────────────────────────
# Rendering

def _pnl_markup(v: float, suffix: str = "") -> str:
    """Rich-markup formatted PnL string."""
    if v > 0:
        return f"[green]${v:+.2f}{suffix}[/]"
    if v < 0:
        return f"[red]${v:+.2f}{suffix}[/]"
    return f"${v:+.2f}{suffix}"


def _pct_markup(v: float) -> str:
    if v > 0:
        return f"[green]{v:+.2f}%[/]"
    if v < 0:
        return f"[red]{v:+.2f}%[/]"
    return f"{v:+.2f}%"


def print_header(title: str, cutoff_info: str):
    console.print()
    console.rule(f"[bold cyan]{title}[/]", style="cyan")
    if cutoff_info:
        console.print(f"[dim]  {cutoff_info}[/]")


def print_ranking(rows: list[dict], show_total_ref: float = START_BALANCE):
    """rows: list of {emoji, name, stats, balance, realized}."""
    rows_sorted = sorted(rows, key=lambda r: -r["stats"]["pnl"])

    tbl = Table(box=rbox.SIMPLE_HEAVY, padding=(0, 1), show_lines=False,
                header_style="bold white")
    tbl.add_column("Rang",   justify="center", width=4)
    tbl.add_column("Bot",    style="bold",    min_width=20)
    tbl.add_column("PnL",    justify="right")
    tbl.add_column("ROI",    justify="right")
    tbl.add_column("Trades", justify="right")
    tbl.add_column("WR",     justify="right")
    tbl.add_column("Avg W",  justify="right")
    tbl.add_column("Avg L",  justify="right")
    tbl.add_column("PF",     justify="right")

    for i, r in enumerate(rows_sorted, 1):
        s = r["stats"]
        medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(i, str(i))
        roi = r["stats"]["pnl"] / show_total_ref * 100 if show_total_ref else 0
        pf_str = f"{s['profit_factor']:.2f}" if s['profit_factor'] != float("inf") else "∞"
        tbl.add_row(
            medal,
            f"{r['emoji']} {r['name']}",
            _pnl_markup(s['pnl']),
            _pct_markup(roi),
            str(s['count']),
            f"{s['wr']:.0f}%",
            f"{s['avg_win']:+.3f}",
            f"{s['avg_loss']:+.3f}",
            pf_str,
        )
    console.print(tbl)


def print_risk(rows: list[dict]):
    """Risk metrics: Max Drawdown, Current DD, Worst Day, Sharpe-like."""
    rows_sorted = sorted(rows, key=lambda r: -r["stats"]["pnl"])
    console.print()
    console.rule("[bold yellow]⚠️  RISK METRICS[/]", style="yellow")

    tbl = Table(box=rbox.SIMPLE_HEAVY, padding=(0, 1), header_style="bold white")
    tbl.add_column("Bot",       style="bold",    min_width=20)
    tbl.add_column("Max DD",    justify="right")
    tbl.add_column("Max DD%",   justify="right")
    tbl.add_column("Curr DD",   justify="right")
    tbl.add_column("Worst Day", justify="right")
    tbl.add_column("Best Day",  justify="right")
    tbl.add_column("Sharpe",    justify="right")
    tbl.add_column("Days",      justify="right")

    for r in rows_sorted:
        s = r["stats"]
        dd_pct_str = f"{s['max_dd_pct']:.1f}%" if s['max_dd_pct'] > 0 else "—"
        curr_dd_str = f"${s['current_dd']:.2f}" if s['current_dd'] > 0.005 else "—"
        tbl.add_row(
            f"{r['emoji']} {r['name']}",
            _pnl_markup(-s['max_dd']),
            dd_pct_str,
            curr_dd_str,
            _pnl_markup(s['worst_day']),
            _pnl_markup(s['best_day']),
            f"{s['sharpe_like']:.2f}",
            str(s['days_active']),
        )
    console.print(tbl)


def print_assets(rows: list[dict]):
    console.print()
    console.rule("[bold cyan]📊 PER-ASSET BREAKDOWN[/]", style="cyan")
    for r in sorted(rows, key=lambda x: -x["stats"]["pnl"]):
        if not r["asset_rows"]:
            continue
        console.print(f"\n  [bold]{r['emoji']} {r['name']}[/]  [dim](Assets: {r['num_assets']})[/]")
        tbl = Table(box=rbox.SIMPLE, padding=(0, 1), header_style="bold")
        tbl.add_column("Asset",  style="bold cyan")
        tbl.add_column("PnL",    justify="right")
        tbl.add_column("Trades", justify="right")
        tbl.add_column("WR",     justify="right")
        tbl.add_column("Avg W",  justify="right")
        tbl.add_column("Avg L",  justify="right")
        for sym, st in r["asset_rows"]:
            tbl.add_row(sym, _pnl_markup(st['pnl']), str(st['count']),
                        f"{st['wr']:.0f}%",
                        f"{st['avg_win']:+.3f}",
                        f"{st['avg_loss']:+.3f}")
        console.print(tbl)


def print_summary(rows: list[dict], num_paper_bots: int):
    total_pnl = sum(r["stats"]["pnl"] for r in rows)
    total_trades = sum(r["stats"]["count"] for r in rows)
    total_wins = sum(r["stats"]["wins"] for r in rows)
    avg_wr = total_wins / total_trades * 100 if total_trades else 0
    total_start = START_BALANCE * num_paper_bots
    roi = total_pnl / total_start * 100 if total_start else 0
    console.print()
    console.rule(style="cyan")
    console.print(
        f"  [bold]📊 TOTAL:[/] {_pnl_markup(total_pnl)} über [bold]{total_trades}[/] Trades  "
        f"|  WR [bold]{avg_wr:.1f}%[/]  |  ROI {_pct_markup(roi)} auf "
        f"[bold]${total_start:,.0f}[/]"
    )
    console.rule(style="cyan")


def build_markdown(rows: list[dict], cutoff_info: str, num_paper_bots: int) -> str:
    rows_sorted = sorted(rows, key=lambda r: -r["stats"]["pnl"])
    total_pnl = sum(r["stats"]["pnl"] for r in rows)
    total_trades = sum(r["stats"]["count"] for r in rows)
    total_wins = sum(r["stats"]["wins"] for r in rows)
    avg_wr = total_wins / total_trades * 100 if total_trades else 0
    total_start = START_BALANCE * num_paper_bots
    roi = total_pnl / total_start * 100 if total_start else 0

    md = [f"# 📊 Grid Bot Performance Report\n",
          f"*{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}*\n"]
    if cutoff_info:
        md.append(f"*{cutoff_info}*\n")

    md.append("\n## 🏆 Ranking\n")
    md.append("| Rang | Bot | PnL | ROI | Trades | WR | Avg Win | Avg Loss | PF |")
    md.append("|---|---|---|---|---|---|---|---|---|")
    for i, r in enumerate(rows_sorted, 1):
        s = r["stats"]
        medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(i, str(i))
        roi_r = s["pnl"] / START_BALANCE * 100
        pf_str = f"{s['profit_factor']:.2f}" if s['profit_factor'] != float("inf") else "∞"
        md.append(f"| {medal} | {r['emoji']} {r['name']} | ${s['pnl']:+.2f} | "
                  f"{roi_r:+.2f}% | {s['count']} | {s['wr']:.0f}% | "
                  f"${s['avg_win']:+.3f} | ${s['avg_loss']:+.3f} | {pf_str} |")

    md.append(f"\n## 📊 Total\n")
    md.append(f"- **Gesamt PnL:** ${total_pnl:+.2f}")
    md.append(f"- **Trades:** {total_trades}")
    md.append(f"- **Avg Win Rate:** {avg_wr:.1f}%")
    md.append(f"- **Kombinierter ROI:** {roi:+.2f}% (auf ${total_start:,.0f})")

    md.append("\n## 📊 Per-Asset Breakdown\n")
    for r in rows_sorted:
        if not r["asset_rows"]:
            continue
        md.append(f"\n### {r['emoji']} {r['name']}")
        md.append("| Asset | PnL | Trades | WR |")
        md.append("|---|---|---|---|")
        for sym, st in r["asset_rows"]:
            md.append(f"| {sym} | ${st['pnl']:+.2f} | {st['count']} | {st['wr']:.0f}% |")

    return "\n".join(md) + "\n"


# ────────────────────────────────────────────────────────────────────────────
# Main

def parse_cutoff(args) -> tuple[datetime | None, str]:
    if args.today:
        d = datetime.combine(date.today(), datetime.min.time())
        return d, f"Zeitraum: Heute ({d.date()})"
    if args.since is not None:
        d = datetime.combine(date.today(), datetime.min.time()) + timedelta(hours=args.since)
        return d, f"Zeitraum: Seit heute {args.since:02d}:00"
    if args.hours is not None:
        d = datetime.now() - timedelta(hours=args.hours)
        return d, f"Zeitraum: Letzte {args.hours}h"
    return None, ""


def main():
    ap = argparse.ArgumentParser(description="Grid Bot Performance Report")
    ap.add_argument("--today", action="store_true", help="Nur heute (ab 00:00)")
    ap.add_argument("--since", type=int, metavar="H",
                    help="Seit Stunde H heute (z.B. --since 6)")
    ap.add_argument("--hours", type=int, metavar="H",
                    help="Letzte H Stunden")
    ap.add_argument("--assets", action="store_true", help="Per-Asset Breakdown anzeigen")
    ap.add_argument("--risk", action="store_true", help="Risk/Drawdown-Metriken anzeigen")
    ap.add_argument("--live", action="store_true", help="Live-Bot inkl.")
    ap.add_argument("--save", action="store_true", help="Als Markdown-Datei speichern")
    args = ap.parse_args()

    cutoff, cutoff_info = parse_cutoff(args)

    bots = list(BOTS)
    if args.live:
        bots.append(LIVE)

    rows = []
    for emoji, name, bot_dir in bots:
        all_trades, meta = load_trades(bot_dir)
        filtered = filter_trades(all_trades, cutoff)
        stats = compute_stats(filtered)
        rows.append({
            "emoji": emoji, "name": name, "dir": bot_dir,
            "stats": stats, "balance": meta.get("balance", 0),
            "realized": meta.get("realized", 0),
            "num_assets": meta.get("num_assets", 0),
            "asset_rows": per_asset_breakdown(filtered),
        })

    print_header("🤖 GRID BOT PERFORMANCE REPORT",
                 cutoff_info or "Zeitraum: All-Time (seit letztem State-Reset)")
    print_ranking(rows)
    print_summary(rows, num_paper_bots=len([r for r in rows if r["name"] != "Live WIF+DOGE"]))

    if args.risk:
        print_risk(rows)
    if args.assets:
        print_assets(rows)

    if args.save:
        md = build_markdown(rows, cutoff_info, num_paper_bots=len(rows))
        fname = f"report_{datetime.now().strftime('%Y%m%d_%H%M')}.md"
        Path(fname).write_text(md, encoding="utf-8")
        print(f"\n💾 Markdown gespeichert → {fname}")

    print()


if __name__ == "__main__":
    main()

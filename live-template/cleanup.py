#!/usr/bin/env python3
"""
Multi-Asset Cleanup: Storniert alle offenen Orders für alle Coins.
Benutzung: python3 cleanup.py
"""
import json
import sys
import ccxt

cfg = json.load(open("config.json", encoding="utf-8"))
# Include all ever-used symbols to clean up legacy orders
LEGACY = ["WIF/USDT:USDT", "SUI/USDT:USDT", "AVAX/USDT:USDT", "XRP/USDT:USDT", "SOL/USDT:USDT", "ADA/USDT:USDT", "DOGE/USDT:USDT", "LINK/USDT:USDT"]
symbols = list(dict.fromkeys(cfg.get("symbols", []) + LEGACY))
api_key = cfg.get("bybit_api_key", "")
api_secret = cfg.get("bybit_api_secret", "")

if not api_key or not api_secret:
    print("❌ API Key/Secret fehlt")
    sys.exit(1)

ex = ccxt.bybit({
    "apiKey": api_key,
    "secret": api_secret,
    "enableRateLimit": True,
    "options": {"defaultType": "swap", "fetchCurrencies": False},
})
ex.has["fetchCurrencies"] = False
ex.load_markets()

print(f"\n{'═'*55}")
print(f"  BYBIT MULTI-ASSET CLEANUP")
print(f"{'═'*55}\n")

total_orders = 0
total_positions = []
all_open = {}

for sym in symbols:
    try:
        orders = ex.fetch_open_orders(sym)
        all_open[sym] = orders
        total_orders += len(orders)
        print(f"  {sym:<25} {len(orders):>3} offene Orders")
    except Exception as e:
        print(f"  {sym}: ❌ {e}")

# Positionen (pro Symbol separat — Bybit erlaubt keine Arrays)
for sym in symbols:
    try:
        positions = ex.fetch_positions([sym])
        for p in positions:
            if p.get("contracts") and float(p["contracts"]) > 0:
                total_positions.append(p)
    except Exception as e:
        print(f"  ⚠️ {sym} positions: {e}")

print(f"\n  Gesamt: {total_orders} Orders | {len(total_positions)} offene Positionen")

if total_positions:
    print(f"\n📊 Offene Positionen:")
    for p in total_positions:
        print(f"   - {p.get('symbol')}: {p.get('side','?').upper()} {p.get('contracts',0)} @ ${p.get('entryPrice',0):.4f}  |  uPnL: ${p.get('unrealizedPnl',0):+.4f}")

if total_orders == 0:
    print("\n✅ Keine Orders zu stornieren.\n")
    sys.exit(0)

print(f"\n{'─'*55}")
ans = input(f"  🛑 ALLE {total_orders} Orders stornieren? [y/N]: ").strip().lower()
if ans != "y":
    print("  Abgebrochen.")
    sys.exit(0)

print()
for sym, orders in all_open.items():
    if not orders:
        continue
    try:
        ex.cancel_all_orders(sym)
        print(f"  ✅ {sym}: {len(orders)} Orders storniert")
    except Exception as e:
        print(f"  ⚠️ {sym} bulk cancel failed: {e}")
        for o in orders:
            try:
                ex.cancel_order(o["id"], sym)
            except Exception as err:
                print(f"     ❌ {o['id'][:8]}: {err}")

if total_positions:
    print(f"\n⚠️  {len(total_positions)} POSITION(en) noch offen — manuell in Bybit schließen bei Bedarf!")
print(f"{'═'*55}\n")

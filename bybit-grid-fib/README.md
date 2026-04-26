# 🎲 Fibonacci Grid Bot

## Idee in einem Satz
Grid-Trading mit **non-uniformen Abständen** — Levels folgen Fibonacci-Ratios statt gleichmäßiger Verteilung.

## Wie funktioniert's?

Ein klassisches Grid hat **gleiche Abstände** zwischen allen Buy/Sell-Levels:
```
|----|----|----|----|----|----|   ← langweilig, linear
```

Das **Fib Grid** platziert Levels nach den Ratios `[0.236, 0.382, 0.5, 0.618, 0.786]`:
```
||--|---|-----|---|--||   ← dichter an den Rändern, lockerer in der Mitte
```

## Warum das besser ist

1. **Dichte Cluster an Support/Resistance** → wenn Preis die Range testet, triggern mehrere Levels fast gleichzeitig = **mehr Fills**
2. **Mitte bleibt ruhig** → keine Over-Trading bei kleinem Noise
3. **Fibonacci-Ratios** sind psychologische Wendepunkte (Trader beobachten sie) → höhere Trefferquote an diesen Zonen

## Config

| Parameter | Wert |
|---|---|
| Kapital | $1000 (5× $200) |
| Leverage | 4x |
| Assets | SOL, AVAX, LINK, LTC, ATOM |
| Levels | 12 Fib-Preise pro Asset |
| Rebalance | alle 4h |

## Wann spielt er stark?
- **Seitwärts-Märkte mit klaren Rändern** (Range-Trading)
- **Volatile Coins** die Support/Resistance mehrfach testen
- **Mean Reversion** Setups

## Wann schwächelt er?
- Starke Trends (Preis fliegt aus der Range)
- Sehr ruhige Phasen ohne Range-Tests

## Performance bisher
+$28 / 1 Tag (+2.8% ROI) — solide, aber langsamer als klassisches Multi-Grid.

# 📈 Trend-Adaptive Grid Bot

## Idee in einem Satz
Asymmetrisches Grid das sich **mit dem Trend verschiebt** — mehr Buy-Levels im Downtrend, mehr Sell-Levels im Uptrend.

## Wie funktioniert's?

Ein klassisches Grid ist **symmetrisch** — gleich viele Buys wie Sells, zentriert um den Preis:
```
SELL  SELL  SELL
────  PRICE  ────
 BUY   BUY   BUY
```

Das **Trend Grid** misst die **EMA(20) Slope** und berechnet einen **Bias ∈ [-1, +1]**:

### Uptrend (Bias +0.5 bis +1.0)
Center shiftet nach oben, Grid wird **sell-heavy**:
```
SELL SELL SELL SELL SELL  ← Gewinne mitnehmen
────────  PRICE
         BUY  BUY
```

### Downtrend (Bias -0.5 bis -1.0)
Center shiftet nach unten, Grid wird **buy-heavy**:
```
        SELL SELL
PRICE  ────────
 BUY  BUY  BUY  BUY  BUY  ← Dips einsammeln
```

### Sideways (Bias ≈ 0)
Klassisch symmetrisch.

## Warum das besser ist

1. **Passt sich automatisch an Marktregime an** (EMA-basiert)
2. **Kauft Dips im Downtrend** statt stur in der Mitte zu stehen (wo kein Preis mehr ist)
3. **Nimmt Gewinne im Uptrend mit** bevor der Pullback kommt
4. **70/30-Bias-Cap** verhindert, dass Grid komplett einseitig wird

## Config

| Parameter | Wert |
|---|---|
| Kapital | $1000 (5× $200) |
| Leverage | 4x |
| Assets | SUI, ARB, OP, APT, INJ |
| Levels | 14 (asymmetrisch verteilt) |
| EMA | 20 Perioden (1h Timeframe) |
| Rebalance | alle 2h (schneller wegen Trend-Drift) |
| Max Bias | 70/30 |

## Wann spielt er stark?
- **Klare Trends** (auch schwache) — fängt Dips oder nimmt Gewinne mit
- **Volatile Altcoins mit Momentum** (L1/L2-Ökosystem-Tokens)
- **Range-Breaks** die sich dann neu einpendeln

## Wann schwächelt er?
- Chop-Märkte mit ständigen Fakeouts (EMA flippt hin und her)
- Extrem starke Trends die auch 70/30 nicht einfangen

## Performance bisher
+$38 / 1 Tag (+3.8% ROI) — **aktuell bester der neuen Varianten**, da 4 von 5 Assets im Downtrend waren und der Bot die Dips eingesammelt hat.

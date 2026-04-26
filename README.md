# 🤖 Crypto Grid Bot Suite

> **11 grid trading strategies for Bybit perpetual futures — compare them all in paper mode, then deploy your winner live.**

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![Sponsor](https://img.shields.io/badge/❤️-Sponsor-ea4aaa)](https://github.com/sponsors/quotetastic23-ctrl)

Stop guessing which grid strategy works for your coin. Run **all 11 strategies in parallel paper-mode**, see which wins on real market data, **then go live with your champion**.

---

## ✨ Features

🤖 **11 Grid Strategies**
- Classic, Trend, Fibonacci, ATR, Log, Bollinger Bands
- RSI, Regime-switching, Funding-aware, Paired (stat-arb), Anti-Correlation

🛡️ **Production Hardened**
- Live ↔ Exchange reconciliation (recovers from disconnects)
- Portfolio-level kill-switch (drawdown / BTC-crash detection)
- Multi-asset engine (run 5 coins per bot)

📊 **Compare Everything**
- `report.py --risk` ranks all 11 bots by PnL, ROI, Sharpe, drawdown
- Per-asset breakdown
- Live dashboard with rich-terminal UI

🧪 **Paper Mode Default**
- Test for weeks before risking a cent
- Realistic fill simulation with slippage and fees

---

## 🚀 Quick Start

```bash
# Clone
git clone https://github.com/quotetastic23-ctrl/crypto-grid-bot-suite.git
cd crypto-grid-bot-suite

# Install
pip install -r requirements.txt

# Run all 11 paper bots
bash start-all.sh

# After a few hours, compare results
python3 report.py --risk
```

---

## 📊 Strategy Comparison (Sample 24h)

```
  Rang   Bot                       PnL      ROI   Trades    WR    Sharpe
  🥇    📈 Trend Grid          $+92.30  +9.23%      216   100%      2.5
  🥈    📊 Classic Grid        $+69.47  +6.95%      130   100%      1.9
  🥉    📐 Log Grid            $+61.06  +6.11%      128   100%      2.0
   4    📊 RSI Grid            $+51.65  +5.17%      118   100%      2.3
   ...
```

*(Your mileage will vary based on market conditions and configuration.)*

---

## 🏗️ Architecture

```
crypto-grid-bot-suite/
├── grid_common/              # Shared engine modules
├── bybit-grid-bot/           # Classic grid (baseline)
├── bybit-grid-trend/         # EMA-tilt strategy
├── bybit-grid-funding/       # 🌟 Funding-aware (UNIQUE)
├── bybit-grid-paired/        # Statistical arbitrage
├── ... (8 more strategies)
├── live-template/            # Production live-mode template
├── report.py                 # Performance analyzer
├── portfolio_guard.py        # Kill-switch
└── dashboard.py              # Live monitoring UI
```

Each strategy lives in its own folder with isolated state — run them in parallel without interference.

---

## 📚 Documentation

- [`SETUP.md`](SETUP.md) — Detailed install & API key setup
- [`docs/STRATEGIES.md`](docs/STRATEGIES.md) — How each of the 11 strategies works
- [`docs/RECONCILIATION.md`](docs/RECONCILIATION.md) — How state-sync prevents desyncs
- [`docs/RISK.md`](docs/RISK.md) — Risk management & kill-switches
- [`docs/GOING_LIVE.md`](docs/GOING_LIVE.md) — Pre-flight checklist

---

## 🆚 Comparison

| | This Suite | FreqTrade | 3Commas | Bybit Native |
|---|---|---|---|---|
| 11 strategies parallel | ✅ | ❌ | ❌ | ❌ |
| Funding-rate skew | ✅ | ❌ | ⚠️ filter only | ❌ |
| State reconciliation | ✅ | ❌ | ✅ | ✅ |
| Self-hosted (your keys) | ✅ | ✅ | ❌ | ❌ |
| Open source | ✅ | ✅ | ❌ | ❌ |
| Comparison tooling | ✅ | ⚠️ basic | ❌ | ❌ |

---

## ⚠️ Disclaimer

This software is **for educational and research purposes**. Cryptocurrency trading carries substantial risk of total loss.

- **Not financial advice.** Nothing here constitutes investment guidance.
- **Past paper-mode results do not predict live performance.** Slippage, fees, and exchange behavior differ.
- **You alone are responsible** for your trading decisions, API key security, and tax compliance.
- **No warranty.** This software is provided "as is" — see [LICENSE](LICENSE).

By using this software, you confirm that algorithmic crypto trading is legal in your jurisdiction and that you accept all associated risks.

---

## ❤️ Support This Project

If this saves you time or helps you learn, consider [becoming a sponsor](https://github.com/sponsors/quotetastic23-ctrl). Sponsors get:

- 🌟 Early access to new strategies
- 💬 Priority on GitHub Issues
- 🏆 Logo/name in `SPONSORS.md`

Or just give the repo a ⭐ — it really helps!

---

## 🤝 Contributing

PRs welcome! See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines.

Especially looking for:
- New strategy implementations
- Bug fixes (we have automated tests)
- Documentation improvements
- Backtest framework contributions

---

## 📜 License

MIT — see [LICENSE](LICENSE).

---

## 🔗 Related Projects

- [`ccxt`](https://github.com/ccxt/ccxt) — exchange API library used here
- [`rich`](https://github.com/Textualize/rich) — terminal UI framework
- [`pandas`](https://github.com/pandas-dev/pandas) — data analysis

---

*Built with curiosity and a lot of paper-mode runs. Happy gridding! 📈*

# Contributing

First off — thank you for considering contributing! This project benefits hugely from community input.

## Quick Guide

### 🐛 Found a bug?
1. Check existing [Issues](../../issues) first
2. If new, open an issue with:
   - Python version
   - OS
   - Minimal reproduction steps
   - Expected vs. actual behavior
   - Relevant log output

### 💡 Want to add a strategy?
1. Open a Discussion first to align on approach
2. Fork → create branch `feature/strategy-name`
3. Follow the existing strategy structure (see `bybit-grid-bot/` as reference)
4. Add a brief description to `docs/STRATEGIES.md`
5. Submit PR

### 📝 Improving docs?
Just go for it — PRs welcome without prior discussion.

## Code Style

- **Python 3.11+**, type hints encouraged
- Follow PEP 8 (we use `ruff` for linting)
- Keep changes minimal and focused
- Add tests for non-trivial changes

## Pull Request Checklist

- [ ] Code runs in paper mode without errors
- [ ] No API keys committed (check twice!)
- [ ] No personal data in `data/` folders
- [ ] Updated relevant docs
- [ ] Followed existing code conventions

## Questions?

Open a [Discussion](../../discussions) — happy to chat!

## ⚠️ Security

If you find a security vulnerability (e.g., API key handling issue), please **DO NOT** open a public issue. Email [your-email@example.com  # TODO: replace with real email] instead.

#!/usr/bin/env python3
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))
from grid_common.runner import run_bot
from engine import AntiCorrGridEngine

if __name__ == "__main__":
    run_bot(AntiCorrGridEngine, bot_name="Anti-Correlation Grid", emoji="🔀")

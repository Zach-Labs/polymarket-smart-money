#!/usr/bin/env python
"""Pull one snapshot of the profit leaderboard + everyone's open positions.

    python snapshot.py
"""
from smartmoney.pipeline import run_snapshot

if __name__ == "__main__":
    run_snapshot()

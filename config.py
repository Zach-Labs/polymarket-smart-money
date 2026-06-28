"""Central configuration for the Polymarket smart-money tracker.

Everything tunable lives here so you can adjust behavior without touching logic.
"""
from __future__ import annotations

import os

# --- API hosts (verified live 2026-06) ---------------------------------------
LEADERBOARD_HOST = "https://lb-api.polymarket.com"
DATA_HOST = "https://data-api.polymarket.com"
GAMMA_HOST = "https://gamma-api.polymarket.com"

# --- Who we track ------------------------------------------------------------
# We rank by PROFIT. The leaderboard API hard-caps at 50 results per timeframe
# (limit>50 and offset are ignored), so to track ~100 traders we union the top
# 50 across several timeframes and dedupe. 7d+30d+all -> ~115 unique elite
# traders: the best both "right now" and "all-time".
# Valid windows: "1d", "7d", "30d", "all".
LEADERBOARD_WINDOWS = ["7d", "30d", "all"]
LEADERBOARD_TYPE = "profit"          # "profit" or "volume"
TOP_N = 50                            # per-window cap (50 is the API max)

# --- Refresh cadences (used by the dashboard's background scheduler) ----------
# Two tiers: the leaderboard changes slowly, positions change fast.
LEADERBOARD_REFRESH_SECONDS = 12 * 3600   # re-check who the top traders are
POSITIONS_REFRESH_SECONDS = 60            # re-pull everyone's positions
# Keep at most this many snapshots (older ones are pruned).
MAX_SNAPSHOTS = 1500

# --- Position fetching -------------------------------------------------------
SIZE_THRESHOLD = 1.0                  # drop dust positions below this USDC size
REQUEST_DELAY_SECONDS = 0.25          # pause between per-wallet position calls
REQUEST_TIMEOUT_SECONDS = 20
MAX_RETRIES = 3

# --- Market metadata (Gamma) -------------------------------------------------
# We cache per-market metadata (restricted/geo flag, category) so we only fetch
# each market once (or after it goes stale). Only markets that reach the
# consensus threshold get fetched, to keep snapshots fast.
MARKET_META_TTL_SECONDS = 24 * 3600
GAMMA_DELAY_SECONDS = 0.05
GAMMA_TIMEOUT_SECONDS = 8
META_MIN_HOLDERS = 3                  # only enrich markets with >= this many holders
# Cap how many markets we enrich per snapshot so a run stays fast. Metadata is
# cached 24h, so the backlog fills in over several snapshots (highest-holder
# markets first). Steady state then re-fetches only a few.
MAX_META_PER_SNAPSHOT = 60

# --- Consensus tuning --------------------------------------------------------
MIN_HOLDERS_DEFAULT = 3               # default "min traders" for the board
# A holder counts as "strong" (real conviction) if this much of their book is
# in the position. The genuine-consensus filter counts strong holders only.
CONVICTION_STRONG = 0.05             # 5% of book
# A market is "whale-dominated" if a single holder is >= this share of the
# total money on it (signal is really one person, not a crowd).
WHALE_DOMINANCE = 0.60
# Weight each trader's vote by their profit rank when scoring (smarter = more).
RANK_WEIGHTING = True

# --- Storage -----------------------------------------------------------------
DB_PATH = os.path.join(os.path.dirname(__file__), "smartmoney.db")

# --- Dashboard ---------------------------------------------------------------
SERVER_HOST = "127.0.0.1"
SERVER_PORT = 8765

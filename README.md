# Polymarket Smart-Money Consensus Tracker

Tracks the **~115 most profitable traders** on Polymarket (top 50 by 7-day,
30-day, and all-time profit, deduped), pulls their **open positions** (public
on-chain data — no login needed), and surfaces the **consensus positions** the
smart money is piling into — with quality signals so you can tell a real crowd
from one whale.

## Quick start

```bash
./run.sh            # sets up venv + launches dashboard at http://127.0.0.1:8765
# or manually:
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python serve.py
```

The dashboard runs a **background scheduler** automatically: it re-checks the
leaderboard every 12h and re-pulls everyone's positions every ~minute, so it
stays fresh on its own. There's also a manual **Refresh now** button.

## What you get

- **Consensus board** — every market multiple top traders hold at once, ranked
  by a composite **signal score**.
- **Quality flags** so the headline numbers don't fool you:
  - `✓ genuine` — 3+ traders with real conviction, not dominated by one whale
  - `🐋 whale` — a single trader is most of the money (weak signal)
  - `⚔ contested` — smart money is on **both** sides (no consensus)
  - `🌐 geo-restricted` — Polymarket flags it restricted (likely not US-tradeable)
  - `+N just entered` / `−N exited` — momentum since the last snapshot
- **Filters:** genuine-only, hide whale-dominated, region (US-open / restricted),
  category (sports/politics/geopolitics/crypto/…), free-text search, min traders.
- **Trader pages** (`/trader/{wallet}`) and **market pages** (`/market/{id}`).
- **JSON API** (`/api/consensus`, `/api/status`) and **CSV export** (`/export.csv`).

## Metrics, briefly

- **Price = implied odds.** A Yes share at 30¢ ≈ 30% chance.
- **Conviction** = share of a trader's whole book in one bet; "strong" ≥ 5%.
- **Unrealized P&L** = paper gain/loss while a market is live (mark-to-market).
- **Signal score** rewards many strong holders + fresh entries, penalizes
  whale-dominated markets.

## On US availability

Polymarket's public API has **no per-market "US available" flag**. We surface
its `restricted` flag (geo-restriction marker) as a badge/filter, but the only
ground truth is whether a market lets **you** trade when you open it on your own
logged-in account. US persons have historically been blocked from the main site;
Polymarket is pursuing a regulated US product — verify your own account.

## Config

All tunables live in `config.py`: leaderboard windows, refresh cadences,
conviction/whale thresholds, retention, dust threshold, server port.

## Layout

```
config.py                  endpoints + settings + thresholds
smartmoney/api.py          Polymarket read client (leaderboard, positions, gamma)
smartmoney/categorize.py   market category inference
smartmoney/store.py        SQLite schema + persistence + market-meta cache
smartmoney/pipeline.py     one snapshot: fetch positions -> store -> enrich
smartmoney/consensus.py    consensus + quality + momentum analytics
smartmoney/server.py       FastAPI dashboard, scheduler, API, exports
smartmoney/templates/      dashboard / trader / market pages
snapshot.py / serve.py     CLI entry points
run.sh                     one-command launcher
```

## Betting (not built yet)

Reading is fully public and safe. Placing orders is a deliberately separate,
future module (Polymarket `py-clob-client`, requires wallet key + USDC on
Polygon). Designed to bolt on behind a dry-run-by-default interface.
```

"""Consensus analytics over a stored snapshot.

A 'consensus position' = a specific market outcome (asset/token) that several
tracked traders hold at once. We surface several ways to rank it because
'consensus' means different things:

  - headcount        : how many tracked traders are in it
  - strong_holders   : how many have REAL conviction (>= CONVICTION_STRONG of book)
  - total_value      : combined USDC currently on it (whales weigh more)
  - whale_share      : how much of that money is one trader (signal quality)
  - new_entrants     : holders who entered since the previous snapshot (timing)
  - signal_score     : composite that rewards genuine, broad, fresh conviction
"""
from __future__ import annotations

import sqlite3
from statistics import median
from typing import Any, Dict, List, Optional

import config
from smartmoney import store


def _wallet_book_totals(conn: sqlite3.Connection, snapshot_id: int) -> Dict[str, float]:
    """Total current value each wallet holds in this snapshot (for conviction %)."""
    rows = conn.execute(
        """SELECT wallet, SUM(current_value) AS total
           FROM positions WHERE snapshot_id=? GROUP BY wallet""",
        (snapshot_id,),
    ).fetchall()
    return {r["wallet"]: (r["total"] or 0.0) for r in rows}


def _holders_by_asset(conn: sqlite3.Connection, snapshot_id: int) -> Dict[str, set]:
    out: Dict[str, set] = {}
    for r in conn.execute(
        "SELECT wallet, asset FROM positions WHERE snapshot_id=?", (snapshot_id,)
    ):
        out.setdefault(r["asset"], set()).add(r["wallet"])
    return out


def _best_rank_weights(conn: sqlite3.Connection, snapshot_id: int) -> Dict[str, float]:
    """Weight each wallet by its best (lowest) leaderboard rank: rank 1 -> ~1.0,
    rank 50 -> ~0.2. Used so markets backed by higher-ranked traders score more."""
    weights: Dict[str, float] = {}
    for r in conn.execute(
        "SELECT wallet, MIN(rank) AS best FROM leaderboard_entries "
        "WHERE snapshot_id=? GROUP BY wallet",
        (snapshot_id,),
    ):
        rank = r["best"] or 50
        weights[r["wallet"]] = max(0.2, 1.0 - (rank - 1) / 60.0)
    return weights


def consensus_board(
    conn: sqlite3.Connection,
    snapshot_id: int,
    min_holders: int = config.MIN_HOLDERS_DEFAULT,
    hide_ended: bool = True,
    now_iso: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Return consensus positions for a snapshot, richest first, each annotated
    with the full set of consensus-quality metrics."""
    if hide_ended and now_iso is None:
        from datetime import datetime, timezone

        now_iso = datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    prev_id = store.previous_snapshot_id(conn, snapshot_id)
    prev_by_asset = _holders_by_asset(conn, prev_id) if prev_id else {}
    book_totals = _wallet_book_totals(conn, snapshot_id)
    weights = _best_rank_weights(conn, snapshot_id)
    meta = store.get_market_meta(conn)

    rows = conn.execute(
        """SELECT wallet, asset, condition_id, title, outcome, outcome_index,
                  size, avg_price, cur_price, current_value, cash_pnl,
                  slug, event_slug, end_date
           FROM positions WHERE snapshot_id=?""",
        (snapshot_id,),
    ).fetchall()

    groups: Dict[str, Dict[str, Any]] = {}
    cond_assets: Dict[str, set] = {}  # condition_id -> set of held assets (for contested)
    for r in rows:
        if hide_ended and r["end_date"] and r["end_date"] < now_iso:
            continue
        asset = r["asset"]
        cond_assets.setdefault(r["condition_id"], set()).add(asset)
        g = groups.setdefault(
            asset,
            {
                "asset": asset,
                "condition_id": r["condition_id"],
                "title": r["title"],
                "outcome": r["outcome"],
                "outcome_index": r["outcome_index"],
                "cur_price": r["cur_price"],
                "slug": r["slug"],
                "event_slug": r["event_slug"],
                "end_date": r["end_date"],
                "holders": [],
                "total_value": 0.0,
                "total_size": 0.0,
                "total_pnl": 0.0,
                "new_entrants": 0,
                "weighted": 0.0,
            },
        )
        book = book_totals.get(r["wallet"], 0.0)
        conviction = (r["current_value"] / book) if book > 0 else 0.0
        is_new = prev_id is not None and r["wallet"] not in prev_by_asset.get(asset, set())
        g["holders"].append(
            {
                "wallet": r["wallet"],
                "size": r["size"],
                "avg_price": r["avg_price"],
                "current_value": r["current_value"] or 0.0,
                "cash_pnl": r["cash_pnl"],
                "conviction": conviction,
                "is_new": is_new,
            }
        )
        g["total_value"] += r["current_value"] or 0.0
        g["total_size"] += r["size"] or 0.0
        g["total_pnl"] += r["cash_pnl"] or 0.0
        g["weighted"] += weights.get(r["wallet"], 0.5)
        if is_new:
            g["new_entrants"] += 1

    board: List[Dict[str, Any]] = []
    for g in groups.values():
        g["headcount"] = len(g["holders"])
        if g["headcount"] < min_holders:
            continue
        convs = [h["conviction"] for h in g["holders"]]
        g["avg_conviction"] = sum(convs) / g["headcount"]
        g["median_conviction"] = median(convs)
        g["strong_holders"] = sum(1 for c in convs if c >= config.CONVICTION_STRONG)
        # whale dominance
        top_val = max((h["current_value"] for h in g["holders"]), default=0.0)
        g["top_holder_value"] = top_val
        g["whale_share"] = (top_val / g["total_value"]) if g["total_value"] > 0 else 0.0
        g["whale_dominated"] = g["whale_share"] >= config.WHALE_DOMINANCE
        # exited since last snapshot
        prev_holders = prev_by_asset.get(g["asset"], set())
        cur_holders = {h["wallet"] for h in g["holders"]}
        g["exited"] = len(prev_holders - cur_holders) if prev_id else 0
        # contested: are tracked traders also holding the OPPOSITE outcome?
        g["contested"] = len(cond_assets.get(g["condition_id"], set())) > 1
        # metadata join (restricted / category)
        m = meta.get(g["condition_id"])
        g["restricted"] = bool(m["restricted"]) if m else None
        g["category"] = m["category"] if m else None
        # genuine consensus + composite signal score
        g["genuine"] = g["strong_holders"] >= 3 and not g["whale_dominated"]
        base = (
            g["strong_holders"] * 3.0
            + (g["headcount"] - g["strong_holders"]) * 0.5
            + g["new_entrants"] * 2.0
            + g["weighted"] * 0.5
        )
        g["signal_score"] = round(base * (0.5 if g["whale_dominated"] else 1.0), 1)
        board.append(g)

    board.sort(key=lambda g: (g["headcount"], g["total_value"]), reverse=True)
    return board


def attach_names(conn: sqlite3.Connection, board: List[Dict[str, Any]]) -> None:
    """Fill in trader display names on each holder (in place)."""
    names = store.trader_name_map(conn)
    for g in board:
        for h in g["holders"]:
            h["name"] = names.get(h["wallet"], h["wallet"][:10])
        g["holders"].sort(key=lambda h: h["current_value"] or 0.0, reverse=True)


def snapshot_meta(conn: sqlite3.Connection, snapshot_id: int) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM snapshots WHERE id=?", (snapshot_id,)
    ).fetchone()

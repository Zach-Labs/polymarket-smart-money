"""Snapshot pipeline.

Two-tier design:
  - The *watchlist* (top-N profit traders) changes slowly -> refresh every ~12h.
  - Their *positions* change fast -> snapshot every ~minute, reusing the
    cached watchlist so we don't re-hit the leaderboard each time.

`run_snapshot()` ties it together for one-off CLI runs; the server's scheduler
calls `build_watchlist()` and `snapshot_positions()` separately.
"""
from __future__ import annotations

import time
from typing import Dict, Optional

import config
from smartmoney import store
from smartmoney.api import PolymarketClient
from smartmoney.categorize import categorize


def build_watchlist(client: PolymarketClient) -> Dict[str, Dict]:
    """Union the configured leaderboard windows into one watchlist.

    Returns {wallet: {"name", "pseudonym", "ranks": {window: {rank, amount}}}}.
    """
    watch: Dict[str, Dict] = {}
    for window in config.LEADERBOARD_WINDOWS:
        rows = client.leaderboard(
            window=window, rank_type=config.LEADERBOARD_TYPE, limit=config.TOP_N
        )
        for rank, row in enumerate(rows, start=1):
            wallet = (row.get("proxyWallet") or "").lower()
            if not wallet:
                continue
            entry = watch.setdefault(
                wallet,
                {
                    "name": row.get("name") or row.get("pseudonym") or wallet[:10],
                    "pseudonym": row.get("pseudonym") or "",
                    "ranks": {},
                },
            )
            entry["ranks"][window] = {
                "rank": rank,
                "amount": float(row.get("amount") or 0.0),
            }
    return watch


def snapshot_positions(
    client: PolymarketClient,
    watch: Dict[str, Dict],
    verbose: bool = False,
) -> int:
    """Pull open positions for every wallet in `watch`, store as one snapshot.

    Records leaderboard membership too (from the cached watchlist) so each
    snapshot is self-contained. Prunes old snapshots per retention config.
    """
    ts = int(time.time())
    t0 = time.time()
    conn = store.connect()
    snap_id = store.create_snapshot(
        conn, ts, config.LEADERBOARD_TYPE, ",".join(config.LEADERBOARD_WINDOWS)
    )

    for wallet, info in watch.items():
        store.upsert_trader(conn, wallet, info["name"], info["pseudonym"], ts)
        for window, r in info["ranks"].items():
            store.add_leaderboard_entry(
                conn, snap_id, wallet, window, r["rank"], r["amount"]
            )

    num_with_pos = 0
    num_positions = 0
    n = len(watch)
    for i, wallet in enumerate(watch, start=1):
        try:
            positions = client.positions(wallet)
        except Exception as e:  # noqa: BLE001 - one bad wallet shouldn't kill the run
            if verbose:
                print(f"      ! {wallet[:10]} failed: {e}")
            positions = []
        if positions:
            num_with_pos += 1
        for p in positions:
            store.add_position(conn, snap_id, wallet, p)
            num_positions += 1
        if verbose and (i % 20 == 0 or i == n):
            print(f"      {i}/{n} wallets | {num_with_pos} holding | {num_positions} pos")
        time.sleep(config.REQUEST_DELAY_SECONDS)

    dur_ms = int((time.time() - t0) * 1000)
    store.finalize_snapshot(
        conn, snap_id, n, num_with_pos, num_positions, duration_ms=dur_ms
    )
    pruned = store.prune_snapshots(conn, keep=config.MAX_SNAPSHOTS)
    conn.commit()

    meta_fetched = refresh_market_meta(client, conn, snap_id, verbose=verbose)
    conn.commit()
    conn.close()

    if verbose:
        extra = f" (pruned {pruned} old)" if pruned else ""
        print(
            f"      snapshot #{snap_id}: {n} traders, {num_with_pos} holding, "
            f"{num_positions} positions, {meta_fetched} markets enriched{extra}"
        )
    return snap_id


def refresh_market_meta(client, conn, snapshot_id, verbose=False) -> int:
    """Fetch & cache metadata (restricted flag, category) for the most-held
    markets that don't already have fresh metadata.

    Capped at MAX_META_PER_SNAPSHOT per run (highest-holder markets first) so a
    snapshot stays fast; the 24h cache fills the backlog over several runs.
    Commits incrementally so progress survives interruption.
    """
    now = int(time.time())
    rows = conn.execute(
        """SELECT condition_id, MIN(title) AS title, MIN(slug) AS slug,
                  MIN(end_date) AS end_date, COUNT(DISTINCT wallet) AS holders
           FROM positions
           WHERE snapshot_id=? AND condition_id IS NOT NULL
           GROUP BY condition_id
           HAVING holders >= ?
           ORDER BY holders DESC""",
        (snapshot_id, config.META_MIN_HOLDERS),
    ).fetchall()
    fresh = store.fresh_meta_ids(conn, config.MARKET_META_TTL_SECONDS, now)
    todo = [r for r in rows if r["condition_id"] not in fresh][: config.MAX_META_PER_SNAPSHOT]
    fetched = 0
    for r in todo:
        cid = r["condition_id"]
        m = client.market_meta(cid) or {}
        meta = {
            "restricted": m.get("restricted"),
            "category": categorize(r["title"], r["slug"]),
            "question": m.get("question") or r["title"],
            "end_date": m.get("endDate") or r["end_date"],
            "closed": m.get("closed"),
        }
        store.upsert_market_meta(conn, cid, meta, now)
        fetched += 1
        if fetched % 15 == 0:
            conn.commit()
        time.sleep(config.GAMMA_DELAY_SECONDS)
    if verbose:
        backlog = len([r for r in rows if r["condition_id"] not in fresh]) - fetched
        print(f"      enriched {fetched} markets ({backlog} still queued for next runs)")
    return fetched


def run_snapshot(
    client: Optional[PolymarketClient] = None,
    watch: Optional[Dict[str, Dict]] = None,
    verbose: bool = True,
) -> int:
    """One full snapshot: (re)build watchlist if needed, then pull positions."""
    client = client or PolymarketClient()
    if watch is None:
        if verbose:
            print(
                f"[1/2] Fetching {config.LEADERBOARD_TYPE} leaderboard "
                f"{config.LEADERBOARD_WINDOWS} (top {config.TOP_N})..."
            )
        watch = build_watchlist(client)
        if verbose:
            print(f"      -> {len(watch)} unique wallets to track")
    if verbose:
        print(f"[2/2] Pulling open positions for {len(watch)} wallets...")
    return snapshot_positions(client, watch, verbose=verbose)


if __name__ == "__main__":
    run_snapshot()

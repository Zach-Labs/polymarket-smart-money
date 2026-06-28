"""Local dashboard + background scheduler.

Running `serve.py` does several things at once:
  1. Serves the consensus dashboard (with filters, search, trader/market pages).
  2. Runs a background scheduler: refresh the top-N leaderboard every ~12h and
     re-pull everyone's positions every ~minute, enriching markets with metadata.
  3. Exposes a manual "Refresh now" button + JSON API + CSV export.
"""
from __future__ import annotations

import csv
import io
import os
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Dict, List, Optional

from fastapi import FastAPI, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.templating import Jinja2Templates

import config
from smartmoney import consensus, store
from smartmoney.api import PolymarketClient
from smartmoney.categorize import CATEGORIES
from smartmoney.pipeline import build_watchlist, refresh_market_meta, snapshot_positions


# --------------------------------------------------------------------------- #
# Background scheduler
# --------------------------------------------------------------------------- #
class Scheduler:
    """One daemon thread. Snapshots positions on an interval; rebuilds the
    leaderboard watchlist on a slower interval; can be poked to refresh now."""

    def __init__(self) -> None:
        self.client = PolymarketClient()
        self.watch: Dict[str, Dict] = {}
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.running = False
        self.started_at = int(time.time())
        self._last_lb = 0.0
        self.status = {
            "last_snapshot_ts": None,
            "last_snapshot_id": None,
            "last_leaderboard_ts": None,
            "refreshing": False,
            "watch_size": 0,
            "snapshots_taken": 0,
            "throttle": 0.0,
            "error": None,
        }

    def start(self) -> None:
        if self.running:
            return
        self.running = True
        threading.Thread(target=self._loop, daemon=True).start()

    def trigger_now(self) -> None:
        self.wake.set()

    def _ensure_watchlist(self, force: bool = False) -> None:
        now = time.time()
        stale = (now - self._last_lb) >= config.LEADERBOARD_REFRESH_SECONDS
        if force or not self.watch or stale:
            w = build_watchlist(self.client)
            if w:
                self.watch = w
                self._last_lb = now
                self.status["last_leaderboard_ts"] = int(now)
                self.status["watch_size"] = len(w)

    def _do_snapshot(self) -> None:
        with self.lock:
            self.status["refreshing"] = True
            try:
                self._ensure_watchlist()
                sid = snapshot_positions(self.client, self.watch, verbose=False)
                self.status["last_snapshot_id"] = sid
                self.status["last_snapshot_ts"] = int(time.time())
                self.status["snapshots_taken"] += 1
                self.status["throttle"] = round(self.client.throttle, 2)
                self.status["error"] = None
            except Exception as e:  # noqa: BLE001 - keep the loop alive
                self.status["error"] = str(e)
            finally:
                self.status["refreshing"] = False

    def _loop(self) -> None:
        while self.running:
            self._do_snapshot()
            self.wake.wait(timeout=config.POSITIONS_REFRESH_SECONDS)
            self.wake.clear()


scheduler = Scheduler()


@asynccontextmanager
async def lifespan(app: FastAPI):
    scheduler.start()
    yield


app = FastAPI(title="Polymarket Smart-Money Consensus", lifespan=lifespan)
templates = Jinja2Templates(
    directory=os.path.join(os.path.dirname(__file__), "templates")
)

SORTS = {
    "signal": lambda g: (g["signal_score"], g["headcount"]),
    "heads": lambda g: (g["headcount"], g["total_value"]),
    "strong": lambda g: (g["strong_holders"], g["total_value"]),
    "value": lambda g: (g["total_value"], g["headcount"]),
    "conviction": lambda g: (g["avg_conviction"], g["headcount"]),
    "new": lambda g: (g["new_entrants"], g["headcount"]),
    "pnl": lambda g: (g["total_pnl"], g["headcount"]),
}


def _fmt_ts(ts: Optional[int]) -> str:
    if not ts:
        return "—"
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _ago(ts: Optional[int]) -> str:
    if not ts:
        return "never"
    secs = max(0, int(time.time()) - ts)
    if secs < 60:
        return f"{secs}s ago"
    if secs < 3600:
        return f"{secs // 60}m ago"
    return f"{secs // 3600}h ago"


def _apply_filters(board, genuine, hide_whale, restricted, category, search):
    out = []
    q = (search or "").strip().lower()
    for g in board:
        if genuine and not g["genuine"]:
            continue
        if hide_whale and g["whale_dominated"]:
            continue
        if restricted == "open" and g["restricted"] is True:
            continue
        if restricted == "restricted" and g["restricted"] is not True:
            continue
        if category and category != "all" and g["category"] != category:
            continue
        if q and q not in (g["title"] or "").lower():
            continue
        out.append(g)
    return out


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
@app.get("/favicon.ico")
def favicon():
    return Response(status_code=204)


@app.get("/healthz", response_class=PlainTextResponse)
def healthz():
    return "ok" if scheduler.status["last_snapshot_id"] else "warming"


@app.get("/api/status")
def api_status():
    s = dict(scheduler.status)
    s["uptime_s"] = int(time.time()) - scheduler.started_at
    return JSONResponse(s)


@app.get("/api/consensus")
def api_consensus(
    min_holders: int = config.MIN_HOLDERS_DEFAULT,
    genuine: bool = False,
    hide_whale: bool = False,
    restricted: str = "all",
    category: str = "all",
    search: str = "",
    sort: str = "signal",
    limit: int = 100,
):
    conn = store.connect()
    sid = store.latest_snapshot_id(conn)
    if sid is None:
        conn.close()
        return JSONResponse({"snapshot": None, "markets": []})
    board = consensus.consensus_board(conn, sid, min_holders=min_holders)
    consensus.attach_names(conn, board)
    board = _apply_filters(board, genuine, hide_whale, restricted, category, search)
    if sort in SORTS:
        board.sort(key=SORTS[sort], reverse=True)
    conn.close()
    slim = [
        {
            k: g[k]
            for k in (
                "title", "outcome", "cur_price", "headcount", "strong_holders",
                "total_value", "whale_share", "whale_dominated", "new_entrants",
                "exited", "contested", "genuine", "restricted", "category",
                "signal_score", "avg_conviction", "end_date", "event_slug",
            )
        }
        for g in board[:limit]
    ]
    return JSONResponse({"snapshot": sid, "count": len(slim), "markets": slim})


@app.get("/export.csv")
def export_csv(min_holders: int = config.MIN_HOLDERS_DEFAULT):
    conn = store.connect()
    sid = store.latest_snapshot_id(conn)
    board = consensus.consensus_board(conn, sid, min_holders=min_holders) if sid else []
    conn.close()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(
        ["title", "outcome", "price", "headcount", "strong_holders", "total_value",
         "whale_share", "genuine", "contested", "restricted", "category",
         "new_entrants", "signal_score", "resolves"]
    )
    for g in board:
        w.writerow(
            [g["title"], g["outcome"], g["cur_price"], g["headcount"],
             g["strong_holders"], round(g["total_value"]), round(g["whale_share"], 2),
             g["genuine"], g["contested"], g["restricted"], g["category"],
             g["new_entrants"], g["signal_score"], (g["end_date"] or "")[:10]]
        )
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=consensus.csv"},
    )


@app.post("/refresh")
def refresh_now():
    scheduler.trigger_now()
    return RedirectResponse(url="/", status_code=303)


@app.get("/", response_class=HTMLResponse)
def dashboard(
    request: Request,
    snapshot_id: Optional[int] = None,
    sort: str = "signal",
    min_holders: int = config.MIN_HOLDERS_DEFAULT,
    genuine: bool = False,
    hide_whale: bool = False,
    restricted: str = "all",
    category: str = "all",
    search: str = "",
):
    conn = store.connect()
    snap_id = snapshot_id or store.latest_snapshot_id(conn)
    if snap_id is None:
        conn.close()
        return templates.TemplateResponse(
            "dashboard.html",
            {
                "request": request,
                "empty": True,
                "refresh_seconds": config.POSITIONS_REFRESH_SECONDS,
                "status": scheduler.status,
            },
        )

    board = consensus.consensus_board(conn, snap_id, min_holders=min_holders)
    consensus.attach_names(conn, board)
    total_markets = len(board)
    board = _apply_filters(board, genuine, hide_whale, restricted, category, search)
    if sort in SORTS:
        board.sort(key=SORTS[sort], reverse=True)

    meta = consensus.snapshot_meta(conn, snap_id)
    snapshots = store.list_snapshots(conn, limit=40)
    conn.close()

    is_live = snapshot_id is None
    return templates.TemplateResponse(
        "dashboard.html",
        {
            "request": request,
            "empty": False,
            "board": board,
            "total_markets": total_markets,
            "shown": len(board),
            "meta": meta,
            "meta_when": _fmt_ts(meta["ts"]) if meta else "—",
            "meta_ago": _ago(meta["ts"]) if meta else "—",
            "snap_id": snap_id,
            "is_live": is_live,
            "snapshots": [
                {"id": s["id"], "when": _fmt_ts(s["ts"]), "n": s["num_positions"]}
                for s in snapshots
            ],
            "sort": sort,
            "min_holders": min_holders,
            "genuine": genuine,
            "hide_whale": hide_whale,
            "restricted": restricted,
            "category": category,
            "categories": CATEGORIES,
            "search": search,
            "refresh_seconds": config.POSITIONS_REFRESH_SECONDS,
            "status": scheduler.status,
            "conviction_strong": int(config.CONVICTION_STRONG * 100),
        },
    )


@app.get("/trader/{wallet}", response_class=HTMLResponse)
def trader_page(request: Request, wallet: str):
    wallet = wallet.lower()
    conn = store.connect()
    sid = store.latest_snapshot_id(conn)
    names = store.trader_name_map(conn)
    rows = store.trader_positions(conn, sid, wallet) if sid else []
    ranks = conn.execute(
        "SELECT window, rank, amount FROM leaderboard_entries "
        "WHERE snapshot_id=? AND wallet=? ORDER BY rank",
        (sid, wallet),
    ).fetchall() if sid else []
    conn.close()
    positions = [dict(r) for r in rows]
    total = sum((p["current_value"] or 0) for p in positions)
    for p in positions:
        p["conviction"] = (p["current_value"] / total) if total else 0
    return templates.TemplateResponse(
        "trader.html",
        {
            "request": request,
            "wallet": wallet,
            "name": names.get(wallet, wallet[:10]),
            "positions": positions,
            "total": total,
            "ranks": [dict(r) for r in ranks],
        },
    )


@app.get("/market/{condition_id}", response_class=HTMLResponse)
def market_page(request: Request, condition_id: str):
    conn = store.connect()
    sid = store.latest_snapshot_id(conn)
    names = store.trader_name_map(conn)
    rows = store.market_holders(conn, sid, condition_id) if sid else []
    conn.close()
    holders = [dict(r) for r in rows]
    for h in holders:
        h["name"] = names.get(h["wallet"], h["wallet"][:10])
    title = holders[0]["title"] if holders else condition_id
    event_slug = holders[0]["event_slug"] if holders else None
    return templates.TemplateResponse(
        "market.html",
        {
            "request": request,
            "title": title,
            "condition_id": condition_id,
            "event_slug": event_slug,
            "holders": holders,
        },
    )


def main() -> None:
    import uvicorn

    print(f"Dashboard -> http://{config.SERVER_HOST}:{config.SERVER_PORT}")
    print(
        f"Scheduler -> positions every {config.POSITIONS_REFRESH_SECONDS}s, "
        f"leaderboard every {config.LEADERBOARD_REFRESH_SECONDS // 3600}h"
    )
    uvicorn.run(
        app, host=config.SERVER_HOST, port=config.SERVER_PORT, log_level="warning"
    )


if __name__ == "__main__":
    main()

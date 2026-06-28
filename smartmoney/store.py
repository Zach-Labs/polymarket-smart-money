"""SQLite persistence. Every run is a timestamped snapshot so we keep history
(which is what powers the 'who just entered' momentum signal).
"""
from __future__ import annotations

import sqlite3
from typing import Any, Dict, List, Optional

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS traders (
    wallet      TEXT PRIMARY KEY,
    name        TEXT,
    pseudonym   TEXT,
    first_seen  INTEGER,
    last_seen   INTEGER
);

CREATE TABLE IF NOT EXISTS snapshots (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    ts             INTEGER NOT NULL,
    rank_type      TEXT,
    windows        TEXT,
    num_traders    INTEGER,
    num_with_pos   INTEGER,
    num_positions  INTEGER,
    duration_ms    INTEGER
);

CREATE TABLE IF NOT EXISTS leaderboard_entries (
    snapshot_id  INTEGER NOT NULL,
    wallet       TEXT NOT NULL,
    window       TEXT NOT NULL,
    rank         INTEGER,
    amount       REAL,
    PRIMARY KEY (snapshot_id, wallet, window)
);

CREATE TABLE IF NOT EXISTS positions (
    snapshot_id    INTEGER NOT NULL,
    wallet         TEXT NOT NULL,
    condition_id   TEXT,
    asset          TEXT NOT NULL,
    title          TEXT,
    outcome        TEXT,
    outcome_index  INTEGER,
    size           REAL,
    avg_price      REAL,
    cur_price      REAL,
    current_value  REAL,
    cash_pnl       REAL,
    slug           TEXT,
    event_slug     TEXT,
    end_date       TEXT,
    PRIMARY KEY (snapshot_id, wallet, asset)
);

CREATE TABLE IF NOT EXISTS market_meta (
    condition_id TEXT PRIMARY KEY,
    restricted   INTEGER,
    category     TEXT,
    question     TEXT,
    end_date     TEXT,
    closed       INTEGER,
    fetched_at   INTEGER
);

CREATE INDEX IF NOT EXISTS idx_pos_snapshot ON positions(snapshot_id);
CREATE INDEX IF NOT EXISTS idx_pos_asset ON positions(snapshot_id, asset);
CREATE INDEX IF NOT EXISTS idx_pos_wallet ON positions(snapshot_id, wallet);
CREATE INDEX IF NOT EXISTS idx_pos_condition ON positions(snapshot_id, condition_id);
CREATE INDEX IF NOT EXISTS idx_lb_snapshot ON leaderboard_entries(snapshot_id);
"""


def connect(db_path: Optional[str] = None) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path or config.DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    # WAL lets the dashboard read while the scheduler writes; busy_timeout
    # avoids 'database is locked' under that contention.
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=8000")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns introduced after a DB was first created (idempotent)."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(snapshots)")}
    if "duration_ms" not in cols:
        conn.execute("ALTER TABLE snapshots ADD COLUMN duration_ms INTEGER")


# --- writes ------------------------------------------------------------------
def upsert_trader(
    conn: sqlite3.Connection, wallet: str, name: str, pseudonym: str, ts: int
) -> None:
    conn.execute(
        """
        INSERT INTO traders (wallet, name, pseudonym, first_seen, last_seen)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(wallet) DO UPDATE SET
            name = excluded.name,
            pseudonym = excluded.pseudonym,
            last_seen = excluded.last_seen
        """,
        (wallet, name, pseudonym, ts, ts),
    )


def create_snapshot(
    conn: sqlite3.Connection, ts: int, rank_type: str, windows: str
) -> int:
    cur = conn.execute(
        "INSERT INTO snapshots (ts, rank_type, windows) VALUES (?, ?, ?)",
        (ts, rank_type, windows),
    )
    return int(cur.lastrowid)


def add_leaderboard_entry(
    conn: sqlite3.Connection,
    snapshot_id: int,
    wallet: str,
    window: str,
    rank: int,
    amount: float,
) -> None:
    conn.execute(
        """INSERT OR REPLACE INTO leaderboard_entries
           (snapshot_id, wallet, window, rank, amount) VALUES (?, ?, ?, ?, ?)""",
        (snapshot_id, wallet, window, rank, amount),
    )


def add_position(
    conn: sqlite3.Connection, snapshot_id: int, wallet: str, p: Dict[str, Any]
) -> None:
    conn.execute(
        """INSERT OR REPLACE INTO positions
           (snapshot_id, wallet, condition_id, asset, title, outcome,
            outcome_index, size, avg_price, cur_price, current_value, cash_pnl,
            slug, event_slug, end_date)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            snapshot_id,
            wallet,
            p.get("conditionId"),
            str(p.get("asset")),
            p.get("title"),
            p.get("outcome"),
            p.get("outcomeIndex"),
            p.get("size"),
            p.get("avgPrice"),
            p.get("curPrice"),
            p.get("currentValue"),
            p.get("cashPnl"),
            p.get("slug"),
            p.get("eventSlug"),
            p.get("endDate"),
        ),
    )


def finalize_snapshot(
    conn: sqlite3.Connection,
    snapshot_id: int,
    num_traders: int,
    num_with_pos: int,
    num_positions: int,
    duration_ms: Optional[int] = None,
) -> None:
    conn.execute(
        """UPDATE snapshots SET num_traders=?, num_with_pos=?, num_positions=?,
           duration_ms=? WHERE id=?""",
        (num_traders, num_with_pos, num_positions, duration_ms, snapshot_id),
    )


# --- market metadata cache ---------------------------------------------------
def get_market_meta(conn: sqlite3.Connection) -> Dict[str, sqlite3.Row]:
    return {
        r["condition_id"]: r
        for r in conn.execute("SELECT * FROM market_meta").fetchall()
    }


def fresh_meta_ids(conn: sqlite3.Connection, ttl: int, now: int) -> set:
    rows = conn.execute(
        "SELECT condition_id FROM market_meta WHERE fetched_at >= ?", (now - ttl,)
    ).fetchall()
    return {r["condition_id"] for r in rows}


def upsert_market_meta(
    conn: sqlite3.Connection, condition_id: str, meta: Dict[str, Any], now: int
) -> None:
    conn.execute(
        """INSERT OR REPLACE INTO market_meta
           (condition_id, restricted, category, question, end_date, closed, fetched_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            condition_id,
            1 if meta.get("restricted") else 0,
            meta.get("category"),
            meta.get("question"),
            meta.get("end_date"),
            1 if meta.get("closed") else 0,
            now,
        ),
    )


# --- reads -------------------------------------------------------------------
def latest_snapshot_id(conn: sqlite3.Connection) -> Optional[int]:
    row = conn.execute("SELECT MAX(id) AS id FROM snapshots WHERE num_positions IS NOT NULL").fetchone()
    return row["id"] if row and row["id"] is not None else None


def previous_snapshot_id(conn: sqlite3.Connection, before_id: int) -> Optional[int]:
    row = conn.execute(
        "SELECT MAX(id) AS id FROM snapshots WHERE id < ? AND num_positions IS NOT NULL",
        (before_id,),
    ).fetchone()
    return row["id"] if row and row["id"] is not None else None


def list_snapshots(conn: sqlite3.Connection, limit: int = 30) -> List[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM snapshots WHERE num_positions IS NOT NULL "
        "ORDER BY id DESC LIMIT ?",
        (limit,),
    ).fetchall()


def trader_positions(
    conn: sqlite3.Connection, snapshot_id: int, wallet: str
) -> List[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM positions WHERE snapshot_id=? AND wallet=? "
        "ORDER BY current_value DESC",
        (snapshot_id, wallet),
    ).fetchall()


def market_holders(
    conn: sqlite3.Connection, snapshot_id: int, condition_id: str
) -> List[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM positions WHERE snapshot_id=? AND condition_id=? "
        "ORDER BY current_value DESC",
        (snapshot_id, condition_id),
    ).fetchall()


def trader_name_map(conn: sqlite3.Connection) -> Dict[str, str]:
    return {
        r["wallet"]: (r["name"] or r["pseudonym"] or r["wallet"][:10])
        for r in conn.execute("SELECT wallet, name, pseudonym FROM traders").fetchall()
    }


# --- maintenance -------------------------------------------------------------
def prune_snapshots(conn: sqlite3.Connection, keep: int) -> int:
    """Delete all but the most recent `keep` snapshots. Returns count removed."""
    row = conn.execute(
        "SELECT id FROM snapshots ORDER BY id DESC LIMIT 1 OFFSET ?", (keep,)
    ).fetchone()
    if not row:
        return 0
    cutoff = row["id"]
    for table in ("positions", "leaderboard_entries", "snapshots"):
        col = "id" if table == "snapshots" else "snapshot_id"
        conn.execute(f"DELETE FROM {table} WHERE {col} <= ?", (cutoff,))
    return conn.execute("SELECT changes() AS c").fetchone()["c"]

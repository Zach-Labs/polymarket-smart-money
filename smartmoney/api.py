"""Thin client over Polymarket's public read APIs.

No auth required — positions are public on-chain data. We only read here;
anything that moves money lives in a separate (future) module.
"""
from __future__ import annotations

import random
import threading
import time
from typing import Any, Dict, List, Optional

import requests

import config


class PolymarketClient:
    def __init__(self) -> None:
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": "smart-money-tracker/0.2",
                "Accept": "application/json",
                "Accept-Encoding": "gzip, deflate",
            }
        )
        # adaptive throttle: grows when we see 429s, decays when we don't
        self._extra_delay = 0.0
        self._lock = threading.Lock()
        self._lb_cache: Dict[str, Any] = {}  # window -> (ts, rows)

    # -- low-level GET with retry/backoff -------------------------------------
    def _get(self, url: str, params: Optional[Dict[str, Any]] = None) -> Any:
        last_err: Optional[Exception] = None
        if self._extra_delay:
            time.sleep(self._extra_delay)
        for attempt in range(config.MAX_RETRIES):
            try:
                resp = self.session.get(
                    url, params=params, timeout=config.REQUEST_TIMEOUT_SECONDS
                )
                if resp.status_code == 429:
                    self._bump_throttle()
                    time.sleep((1.5 ** attempt) + random.uniform(0, 0.5))
                    continue
                resp.raise_for_status()
                self._ease_throttle()
                return resp.json()
            except Exception as e:  # noqa: BLE001 - retry on anything transient
                last_err = e
                time.sleep(0.5 * (attempt + 1) + random.uniform(0, 0.3))
        raise RuntimeError(f"GET failed after retries: {url} :: {last_err}")

    def _bump_throttle(self) -> None:
        with self._lock:
            self._extra_delay = min(2.0, self._extra_delay + 0.25)

    def _ease_throttle(self) -> None:
        if self._extra_delay:
            with self._lock:
                self._extra_delay = max(0.0, self._extra_delay - 0.02)

    @property
    def throttle(self) -> float:
        return self._extra_delay

    # -- leaderboard ----------------------------------------------------------
    def leaderboard(
        self, window: str, rank_type: str = "profit", limit: int = 50, ttl: float = 30.0
    ) -> List[Dict[str, Any]]:
        """Top traders for a window. Cached briefly to avoid duplicate fetches.

        window: "1d" | "7d" | "30d" | "all"; rank_type: "profit" | "volume"
        Returns: [{proxyWallet, name, pseudonym, amount}, ...]
        """
        key = f"{rank_type}:{window}:{limit}"
        cached = self._lb_cache.get(key)
        now = time.time()
        if cached and (now - cached[0]) < ttl:
            return cached[1]
        url = f"{config.LEADERBOARD_HOST}/{rank_type}"
        params: Dict[str, Any] = {"limit": limit}
        if window and window != "all":
            params["window"] = window
        data = self._get(url, params)
        rows = data if isinstance(data, list) else []
        self._lb_cache[key] = (now, rows)
        return rows

    # -- positions ------------------------------------------------------------
    def positions(self, wallet: str) -> List[Dict[str, Any]]:
        """A wallet's current open positions (dust filtered out).

        Each item already carries human-readable `title` and `outcome`.
        """
        url = f"{config.DATA_HOST}/positions"
        params = {
            "user": wallet,
            "sizeThreshold": config.SIZE_THRESHOLD,
            "sortBy": "CURRENT",
            "sortDirection": "DESC",
            "limit": 500,
        }
        data = self._get(url, params)
        return data if isinstance(data, list) else []

    # -- market metadata (Gamma) ----------------------------------------------
    def market_meta(self, condition_id: str) -> Optional[Dict[str, Any]]:
        """Fetch one market's metadata (restricted flag, dates, etc.).

        Optional enrichment, so it fails fast (single attempt, short timeout)
        rather than blocking a snapshot on retries. Returns the market or None.
        """
        url = f"{config.GAMMA_HOST}/markets"
        try:
            resp = self.session.get(
                url,
                params={"condition_ids": condition_id, "limit": 1},
                timeout=config.GAMMA_TIMEOUT_SECONDS,
            )
            if resp.status_code != 200:
                return None
            data = resp.json()
        except Exception:
            return None
        if isinstance(data, list) and data:
            return data[0]
        return None

    # -- trader account value (optional enrichment) ---------------------------
    def value(self, wallet: str) -> float:
        url = f"{config.DATA_HOST}/value"
        try:
            data = self._get(url, {"user": wallet})
            if isinstance(data, list) and data:
                return float(data[0].get("value") or 0.0)
        except Exception:
            pass
        return 0.0

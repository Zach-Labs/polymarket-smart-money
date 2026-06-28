"""Lightweight market categorization from title/slug keywords.

No API field gives us a clean category, so we infer one. Good enough to let the
dashboard filter "show me only sports / only politics", etc.
"""
from __future__ import annotations

import re
from typing import Optional

# order matters: first match wins
_RULES = [
    ("crypto", r"\b(bitcoin|btc|ethereum|eth|solana|sol|crypto|dogecoin|xrp|"
               r"binance|coinbase|stablecoin|memecoin)\b"),
    ("sports", r"\b(vs\.?|win on \d|fc|nba|nfl|mlb|nhl|ufc|world cup|"
               r"premier league|la liga|champions league|super bowl|"
               r"royals|yankees|dodgers|lakers|f1|grand prix|tennis|"
               r"o/u|over/under|playoffs|finals|defeat|beat)\b"),
    ("politics", r"\b(president|election|nomination|senate|house|congress|"
                 r"governor|prime minister|parliament|vote|poll|democrat|"
                 r"republican|gop|trump|biden|vance|impeach|cabinet)\b"),
    ("geopolitics", r"\b(war|invade|invasion|ceasefire|peace deal|nuclear|"
                    r"sanction|nato|missile|strike|regime|treaty|hostage|"
                    r"iran|ukraine|russia|israel|gaza|china|taiwan|hormuz)\b"),
    ("econ", r"\b(fed|interest rate|inflation|cpi|gdp|recession|rate cut|"
             r"unemployment|tariff|jobs report)\b"),
    ("entertainment", r"\b(oscar|grammy|album|movie|box office|spotify|"
                      r"netflix|rotten tomatoes|emmy|billboard|gta)\b"),
]

_COMPILED = [(name, re.compile(pat, re.I)) for name, pat in _RULES]

CATEGORIES = ["sports", "politics", "geopolitics", "crypto", "econ",
              "entertainment", "other"]


def categorize(title: Optional[str], slug: Optional[str] = None) -> str:
    text = f"{title or ''} {slug or ''}"
    for name, rx in _COMPILED:
        if rx.search(text):
            return name
    return "other"

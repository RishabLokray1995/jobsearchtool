"""Registry of known-ATS adapters (tier 1)."""
from __future__ import annotations

from .base import Adapter
from .enterprise import Eightfold, OracleRC, Workday
from .simple import Ashby, BambooHR, Greenhouse, Lever, Recruitee, SmartRecruiters, Workable

ADAPTERS: list[Adapter] = [
    Greenhouse(), Lever(), Ashby(), Workday(), SmartRecruiters(), Workable(),
    Recruitee(), BambooHR(), Eightfold(), OracleRC(),
]


def match_url(url: str) -> tuple[Adapter, dict] | None:
    for a in ADAPTERS:
        try:
            params = a.match(url)
        except Exception:
            params = None
        if params:
            return a, params
    return None


def get_adapter(name: str) -> Adapter | None:
    return next((a for a in ADAPTERS if a.name == name), None)


__all__ = ["ADAPTERS", "Adapter", "match_url", "get_adapter"]

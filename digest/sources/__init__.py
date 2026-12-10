"""Source adapters. Each adapter turns one platform's raw answers into Items and never touches storage."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from ..config import Config
from ..fetcher import Fetcher


@dataclass
class SourceContext:
    cfg: Config
    fetcher: Fetcher
    now: datetime = field(default_factory=lambda: datetime.now(UTC))
    known_urls: set[str] = field(default_factory=set)  # canonical URLs already stored, to skip detail requests


def ts(value) -> datetime | None:
    if value in (None, "", 0):
        return None
    try:
        return datetime.fromtimestamp(float(value), UTC)
    except (TypeError, ValueError, OverflowError):
        return None


def all_sources():
    from . import news, reddit, steam, x, youtube

    return {
        "reddit": reddit.fetch,
        "youtube": youtube.fetch,
        "news": news.fetch,
        "steam": steam.fetch,
        "x": x.fetch,
    }

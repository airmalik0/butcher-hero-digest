from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Item:
    """One publication found in a source: an article, a video, a post, a comment, a review."""

    source: str  # reddit | youtube | news | steam | x
    kind: str  # article | video | post | comment | review | discussion
    url: str
    title: str = ""
    text: str = ""
    author: str = ""
    platform: str = ""  # human-readable place: "r/ButcherHero_HooknChew", "YouTube", "GamingonPhone"
    published_at: datetime | None = None
    thread_url: str = ""  # for comments: the thread they belong to
    thread_published_at: datetime | None = None
    only_title: bool = False  # only the headline was available, no body text
    links: list[str] = field(default_factory=list)  # outbound links found in the text
    extra: dict = field(default_factory=dict)

    # filled by the pipeline
    canonical_url: str = ""
    item_id: str = ""
    status: str = "new"  # kept | official | mirror | homonym | duplicate | stale
    status_reason: str = ""
    reacts_to: str = ""  # official item_id this publication discusses
    is_thread_update: bool = False


@dataclass
class SourceResult:
    name: str
    ok: bool
    items: list[Item] = field(default_factory=list)
    error: str = ""
    note: str = ""  # partial degradation that did not stop the source
    backend: str = ""  # which backend actually answered (e.g. "reddit.com", "pullpush")
    fresh_until: datetime | None = None  # set when the backend lags behind: its newest data is from this moment

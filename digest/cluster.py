"""Groups new publications into topic cards.

A card is one topic: a thread with its new comments, or the same story/guide/argument appearing on several
platforms. Rules, in order: same thread -> same card; near-duplicate text -> the original's card; same external
link or same author with the same title -> same card; title keywords overlap >= threshold with a card updated in
the last `topic_merge_days` -> that card; otherwise a new card.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from .config import Config
from .models import Item
from .store import Store
from .textutil import canonical_url, domain_of, jaccard, keywords, normalize, sha1

GENERIC = {
    "butcher",
    "hero",
    "heros",
    "butchers",
    "hook",
    "chew",
    "hookn",
    "rpg",
    "game",
    "games",
    "idle",
    "monster",
    "survival",
    "mobile",
    "android",
    "ios",
    "play",
    "playing",
    "gameplay",
    "video",
    "help",
    "question",
    "anyone",
    "guys",
    "post",
    "update",
    "мясник",
    "игра",
    "игры",
}
NOT_A_TOPIC_LINK = (
    "play.google.com",
    "apps.apple.com",
    "youtube.com",
    "youtu.be",
    "reddit.com",
    "redd.it",
    "x.com",
    "twitter.com",
    "discord.gg",
    "t.me",
)


def topic_keywords(it: Item) -> set[str]:
    base = it.title or it.extra.get("thread_title") or it.text[:300]
    return keywords(base, GENERIC)


def topic_links(it: Item) -> set[str]:
    return {canonical_url(link) for link in it.links if not any(d in domain_of(link) for d in NOT_A_TOPIC_LINK)}


class Clusterer:
    def __init__(self, cfg: Config, store: Store, run_id: int, now: datetime):
        self.cfg = cfg
        self.store = store
        self.run_id = run_id
        self.now = now
        self.threshold = 0.5
        days = int(cfg.search.get("topic_merge_days", 14))
        self.cards = []
        for row in store.recent_cards(now - timedelta(days=days)):
            items = store.card_items(row["card_id"])
            self.cards.append(self._card_view(row["card_id"], set(json.loads(row["keywords"] or "[]")), items))
        self.created: set[str] = set()
        self.updated: set[str] = set()

    @staticmethod
    def _card_view(card_id: str, kw: set[str], items: list[Item]) -> dict:
        return {
            "card_id": card_id,
            "keywords": kw,
            "links": set().union(*(topic_links(i) for i in items)) if items else set(),
            "titles": {(i.author.lower(), normalize(i.title)) for i in items if i.title},
        }

    def _attach(self, it: Item, card_id: str) -> None:
        self.store.set_item_card(it.item_id, card_id)
        if card_id not in self.created:
            self.store.touch_card(card_id, self.run_id, self.now)
            self.updated.add(card_id)
        for c in self.cards:
            if c["card_id"] == card_id:
                c["links"] |= topic_links(it)
                if it.title:
                    c["titles"].add((it.author.lower(), normalize(it.title)))

    def _new_card(self, it: Item, thread_url: str = "") -> str:
        card_id = sha1(it.canonical_url)[:12]
        kw = topic_keywords(it)
        title = it.title or it.extra.get("thread_title") or it.text[:80]
        self.store.create_card(card_id, title, kw, thread_url, self.run_id, self.now)
        self.store.set_item_card(it.item_id, card_id)
        self.created.add(card_id)
        self.cards.append(self._card_view(card_id, kw, [it]))
        return card_id

    def _match(self, it: Item) -> str | None:
        kw = topic_keywords(it)
        links = topic_links(it)
        title_key = (it.author.lower(), normalize(it.title))
        best, best_score = None, 0.0
        for c in self.cards:
            if links & c["links"] or (it.title and title_key in c["titles"]):
                return c["card_id"]
            score = jaccard(kw, c["keywords"])
            if score > best_score and len(kw & c["keywords"]) >= 2:
                best, best_score = c["card_id"], score
        return best if best_score >= self.threshold else None

    def assign(self, it: Item) -> str:
        thread = canonical_url(it.thread_url) if it.thread_url else ""
        if it.kind in ("post", "discussion") and it.source in ("reddit", "steam"):
            thread = it.canonical_url
        if thread:
            card_id = self.store.card_for_thread(thread)
            if card_id:
                self._attach(it, card_id)
                return card_id
        dup = it.extra.get("duplicate_of")
        if dup:
            original = self.store.item_by_id(dup)
            if original and original.extra.get("card_id"):
                self._attach(it, original.extra["card_id"])
                return original.extra["card_id"]
        if it.kind != "comment":
            card_id = self._match(it)
            if card_id:
                self._attach(it, card_id)
                return card_id
        return self._new_card(it, thread)

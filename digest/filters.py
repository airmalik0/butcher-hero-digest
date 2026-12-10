"""Decides what each new publication is: third-party material for the digest, the studio's own post, a mirror
of it, a namesake (another game / show / person), a near-duplicate, or too old."""

from __future__ import annotations

from datetime import datetime, timedelta

from .config import Config
from .models import Item
from .textutil import containment, domain_of, jaccard, new_material, normalize, phrase_in, shingles


def full_text(it: Item) -> str:
    return f"{it.title}\n{it.text}"


class Classifier:
    def __init__(self, cfg: Config, official_items: list[Item], now: datetime):
        self.cfg = cfg
        self.now = now
        off = cfg.official
        self.domains = {d.lower() for d in off.get("domains", [])}
        self.subreddits = {s.lower() for s in off.get("reddit_subreddits", [])}
        self.reddit_users = {u.lower() for u in off.get("reddit_users", [])}
        self.yt_channels = {c.lower() for c in off.get("youtube_channels", [])}
        self.x_accounts = {a.lower().lstrip("@") for a in off.get("x_accounts", [])}
        self.steam_authors = {a.lower() for a in off.get("steam_authors", [])}
        self.mirror_similarity = float(off.get("mirror_similarity", 0.6))
        self.mirror_min_new_share = float(off.get("mirror_min_new_share", 0.25))
        self.official = list(official_items)
        self.official_shingles = {o.item_id: shingles(full_text(o)) for o in self.official}
        game = cfg.game
        self.variants = game.get("name_variants", [])
        self.strong = game.get("strong_signals", [])
        self.homonyms = game.get("homonyms", [])
        self.context_subs = {s.lower() for s in cfg.source("reddit").get("subreddits", [])} | self.subreddits
        self.lookback = timedelta(days=int(cfg.search.get("lookback_days", 75)))
        self.update_gap = timedelta(days=int(cfg.search.get("thread_update_days", 3)))

    # -- official ------------------------------------------------------------------------------------------
    def is_official(self, it: Item) -> str:
        """Returns the reason if the publication comes from a studio channel, else ''."""
        dom = domain_of(it.url)
        if any(dom == d or dom.endswith("." + d) for d in self.domains):
            return f"домен студии {dom}"
        if it.source == "reddit":
            sub = (it.extra.get("subreddit") or "").lower()
            if sub in self.subreddits:
                return f"официальный сабреддит r/{it.extra.get('subreddit')}"
            if it.author.lower() in self.reddit_users:
                return f"официальный аккаунт u/{it.author}"
        if it.source == "youtube":
            ids = {
                it.author.lower(),
                (it.extra.get("channel_id") or "").lower(),
                (it.extra.get("handle") or "").lower(),
            }
            if ids & self.yt_channels or it.extra.get("official_feed"):
                return f"официальный канал {it.author}"
        if it.source == "x" and (it.extra.get("handle") or it.author.lstrip("@")).lower() in self.x_accounts:
            return f"официальный аккаунт {it.author}"
        if it.source == "steam" and (it.author.lower() in self.steam_authors or it.extra.get("official_feed")):
            return "официальный пост в Steam"
        return ""

    def official_match(self, it: Item) -> tuple[Item | None, float]:
        """The official post this publication repeats or discusses, and how similar the texts are."""
        mine = shingles(full_text(it))
        best, best_score = None, 0.0
        for off in self.official:
            score = max(
                jaccard(mine, self.official_shingles[off.item_id]),
                containment(self.official_shingles[off.item_id], mine),
            )
            linked = off.canonical_url in {link.lower() for link in it.links} or off.url in it.links
            if linked:
                score = max(score, 0.99)
            if score > best_score:
                best, best_score = off, score
        if best is None:
            for link in it.links:
                dom = domain_of(link)
                if any(dom == d or dom.endswith("." + d) for d in self.domains):
                    return None, 0.5  # links to a studio page we have not stored
        return best, best_score

    # -- relevance -----------------------------------------------------------------------------------------
    def relevance(self, it: Item) -> str:
        """'' if the publication is about the game, otherwise the reason it is not."""
        text = normalize(full_text(it) + " " + it.extra.get("thread_title", ""))
        in_context = it.source == "steam" or (
            it.source == "reddit" and (it.extra.get("subreddit") or "").lower() in self.context_subs
        )
        named = any(phrase_in(v, text) for v in self.variants)
        homonym = next((h for h in self.homonyms if phrase_in(h, text)), "")
        strong = any(phrase_in(s, text) for s in self.strong)
        if homonym and not (strong or in_context):
            return f"омоним: «{homonym}»"
        if not (named or in_context):
            return "нет названия игры"
        return ""

    # -- the whole decision --------------------------------------------------------------------------------
    def classify(self, it: Item) -> Item:
        if it.kind == "comment" and it.thread_published_at and it.published_at:
            it.is_thread_update = it.published_at - it.thread_published_at >= self.update_gap
        if it.published_at and self.now - it.published_at > self.lookback and not it.is_thread_update:
            it.status, it.status_reason = "stale", "старше окна поиска"
            return it
        reason = self.is_official(it)
        if reason:
            it.status, it.status_reason = "official", reason
            return it
        reason = self.relevance(it)
        if reason:
            it.status, it.status_reason = "homonym", reason
            return it
        off, score = self.official_match(it)
        if off is not None and score >= self.mirror_similarity:
            added = new_material(full_text(it), full_text(off))
            total = max(len(full_text(it).split()), 1)
            added_share = sum(len(s.split()) for s in added) / total
            if added_share < self.mirror_min_new_share:
                it.status, it.status_reason = "mirror", f"повтор поста студии без нового материала ({off.url})"
                return it
        if off is not None and score >= 0.2:
            it.reacts_to = off.item_id
            it.extra["added_by_author"] = new_material(full_text(it), full_text(off))[:6]
        it.status = "kept"
        return it

    def remember_official(self, it: Item) -> None:
        self.official.append(it)
        self.official_shingles[it.item_id] = shingles(full_text(it))


def near_duplicate(it: Item, candidates: list[Item], threshold: float = 0.8) -> Item | None:
    """Same text published under another URL (cross-posts, syndicated articles)."""
    mine = shingles(full_text(it))
    body = shingles(it.text) if len(it.text.split()) >= 12 else set()
    if len(mine) < 4:
        return None
    for c in candidates:
        if c.kind == "comment" or it.kind == "comment":
            continue  # short replies repeat each other ("same here") without being the same publication
        if jaccard(mine, shingles(full_text(c))) >= threshold:
            return c
        if body and len(c.text.split()) >= 12 and jaccard(body, shingles(c.text)) >= threshold:
            return c  # same body under a different headline: a cross-post
    return None

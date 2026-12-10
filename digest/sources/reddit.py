"""Reddit: keyword search, game subreddits and their comments.

Backends, in order:
  1. reddit.com JSON (OAuth app-only if REDDIT_CLIENT_ID/SECRET are set, otherwise the public .json endpoints);
  2. PullPush (public Pushshift mirror, no key) - used when reddit.com refuses the request (403 from datacenter IPs).
"""

from __future__ import annotations

import os
import re

from ..fetcher import BROWSER_UA, FetchError
from ..models import Item, SourceResult
from ..textutil import canonical_url, extract_links, strip_html
from . import SourceContext, ts

PULLPUSH = "https://api.pullpush.io/reddit/search"


def _post_item(d: dict) -> Item:
    permalink = d.get("permalink") or f"/comments/{d.get('id')}"
    body = strip_html(d.get("selftext") or "")
    if body in ("[removed]", "[deleted]"):
        body = ""
    link = d.get("url_overridden_by_dest") or d.get("url") or ""
    links = extract_links(body) + ([link] if link and "reddit.com" not in link and "redd.it" not in link else [])
    return Item(
        source="reddit",
        kind="post",
        url=f"https://www.reddit.com{permalink}",
        title=d.get("title") or "",
        text=body,
        author=d.get("author") or "",
        platform=f"r/{d.get('subreddit')}",
        published_at=ts(d.get("created_utc")),
        only_title=not body,
        links=links,
        extra={
            "subreddit": d.get("subreddit") or "",
            "num_comments": d.get("num_comments") or 0,
            "score": d.get("score") or 0,
            "id": d.get("id"),
        },
    )


def _comment_item(d: dict) -> Item:
    link_id = (d.get("link_id") or "").removeprefix("t3_")
    permalink = d.get("permalink") or f"/comments/{link_id}/_/{d.get('id')}"
    body = strip_html(d.get("body") or "")
    return Item(
        source="reddit",
        kind="comment",
        url=f"https://www.reddit.com{permalink}",
        title="",
        text=body,
        author=d.get("author") or "",
        platform=f"r/{d.get('subreddit')}",
        published_at=ts(d.get("created_utc")),
        thread_url=f"https://www.reddit.com/comments/{link_id}",
        links=extract_links(body),
        extra={"subreddit": d.get("subreddit") or "", "score": d.get("score") or 0, "link_id": link_id},
    )


class _RedditCom:
    name = "reddit.com"

    def __init__(self, ctx: SourceContext):
        self.ctx = ctx
        self.base = "https://www.reddit.com"
        self.headers = {"User-Agent": BROWSER_UA}
        cid, secret = os.environ.get("REDDIT_CLIENT_ID"), os.environ.get("REDDIT_CLIENT_SECRET")
        if cid and secret and ctx.fetcher.mode != "replay":
            self._oauth(cid, secret)

    def _oauth(self, cid: str, secret: str) -> None:
        r = self.ctx.fetcher.client.post(
            "https://www.reddit.com/api/v1/access_token",
            data={"grant_type": "client_credentials"},
            auth=(cid, secret),
            headers={"User-Agent": "butcher-hero-digest/0.1"},
        )
        if r.status_code == 200 and "access_token" in r.json():
            self.base = "https://oauth.reddit.com"
            self.headers = {
                "User-Agent": "butcher-hero-digest/0.1",
                "Authorization": f"bearer {r.json()['access_token']}",
            }

    def _listing(self, path: str, params: dict) -> list[dict]:
        url = f"{self.base}{path}" + ("" if self.base.startswith("https://oauth") else ".json")
        data = self.ctx.fetcher.get("reddit", url, params=params, headers=self.headers, retries=0).json()
        if isinstance(data, list):  # comments endpoint: [post listing, comment listing]
            return [c["data"] for part in data for c in part["data"]["children"]]
        return [c["data"] for c in data["data"]["children"]]

    def search(self, q: str, limit: int) -> list[dict]:
        return self._listing("/search", {"q": q, "sort": "new", "t": "year", "limit": min(limit, 100)})

    def subreddit_posts(self, sub: str, limit: int) -> list[dict]:
        return self._listing(f"/r/{sub}/new", {"limit": min(limit, 100)})

    def subreddit_comments(self, sub: str, limit: int) -> list[dict]:
        return self._listing(f"/r/{sub}/comments", {"limit": min(limit, 100)})

    def comment_search(self, q: str, limit: int) -> list[dict]:
        return []  # reddit.com has no public comment search; subreddit comments cover game communities

    def posts_by_ids(self, ids: list[str]) -> list[dict]:
        if not ids:
            return []
        return self._listing("/by_id/" + ",".join(f"t3_{i}" for i in ids[:100]), {})


class _PullPush:
    name = "pullpush"

    def __init__(self, ctx: SourceContext):
        self.ctx = ctx

    def _get(self, kind: str, params: dict) -> list[dict]:
        resp = self.ctx.fetcher.get("reddit", f"{PULLPUSH}/{kind}/", params=params, retries=1, timeout=90)
        return resp.json().get("data", [])

    def search(self, q: str, limit: int) -> list[dict]:
        return self._get("submission", {"q": q, "size": min(limit, 100), "sort": "desc", "sort_type": "created_utc"})

    def subreddit_posts(self, sub: str, limit: int) -> list[dict]:
        return self._get("submission", {"subreddit": sub, "size": min(limit, 100), "sort": "desc"})

    def subreddit_comments(self, sub: str, limit: int) -> list[dict]:
        return self._get("comment", {"subreddit": sub, "size": min(limit, 100), "sort": "desc"})

    def comment_search(self, q: str, limit: int) -> list[dict]:
        return self._get("comment", {"q": q, "size": min(limit, 100), "sort": "desc"})

    def posts_by_ids(self, ids: list[str]) -> list[dict]:
        if not ids:
            return []
        return self._get("submission", {"ids": ",".join(ids[:100])})


def _collect(backend, ctx: SourceContext) -> tuple[list[Item], list[str]]:
    conf = ctx.cfg.source("reddit")
    limit = int(conf.get("max_items", 100))
    subs = list(conf.get("subreddits", [])) + list(ctx.cfg.official.get("reddit_subreddits", []))
    posts: dict[str, dict] = {}
    comments: dict[str, dict] = {}
    errors: list[str] = []
    calls = 0

    def safe(fn, *args):
        nonlocal calls
        calls += 1
        try:
            return fn(*args)
        except (FetchError, KeyError, ValueError) as exc:
            errors.append(f"{fn.__name__}{args[:1]}: {exc}")
            if isinstance(backend, _RedditCom) and len(errors) == calls:
                raise  # the very first reddit.com request failed: switch to the mirror right away
            return []

    for q in conf.get("queries", []):
        for d in safe(backend.search, q, limit):
            posts[d["id"]] = d
    for sub in subs:
        for d in safe(backend.subreddit_posts, sub, limit):
            posts[d["id"]] = {**d, "_context": True}
        for d in safe(backend.subreddit_comments, sub, limit):
            comments[d["id"]] = {**d, "_context": True}
    for q in conf.get("queries", [])[:1]:
        for d in safe(backend.comment_search, q, limit):
            comments.setdefault(d["id"], d)
    if calls and len(errors) == calls:
        raise FetchError("; ".join(errors[:2]))

    # threads the comments belong to: needed to know whether a comment is an update in an old thread
    thread_ids = {(c.get("link_id") or "").removeprefix("t3_") for c in comments.values()} - set(posts) - {""}
    threads = {d["id"]: d for d in safe(backend.posts_by_ids, sorted(thread_ids))} if thread_ids else {}
    threads.update(posts)

    items = []
    for d in posts.values():
        it = _post_item(d)
        it.extra["context"] = bool(d.get("_context"))
        items.append(it)
    for d in comments.values():
        if (d.get("body") or "") in ("[removed]", "[deleted]", ""):
            continue
        it = _comment_item(d)
        thread = threads.get(it.extra["link_id"])
        it.extra["context"] = bool(d.get("_context"))
        if thread:
            it.thread_published_at = ts(thread.get("created_utc"))
            it.title = thread.get("title") or ""
            it.extra["thread_title"] = thread.get("title") or ""
            it.extra["thread_author"] = thread.get("author") or ""
            it.extra["thread_subreddit"] = thread.get("subreddit") or ""
        items.append(it)
    for it in items:
        it.canonical_url = canonical_url(it.url)
    return items, errors


def _short(error: str) -> str:
    """'search(...): HTTP 403 from https://...' -> 'HTTP 403'."""
    m = re.search(r"HTTP \d{3}|ReadTimeout|ConnectTimeout|ConnectError|no saved response", error)
    if m and m.group(0) == "no saved response":
        return "в записи нет ответа"
    return m.group(0) if m else error[:40]


def fetch(ctx: SourceContext) -> SourceResult:
    errors = []
    for backend_cls in (_RedditCom, _PullPush):
        try:
            backend = backend_cls(ctx)
            items, partial = _collect(backend, ctx)
            notes = [f"reddit.com отказал ({_short(errors[0])}), данные через зеркало PullPush"] if errors else []
            if partial:
                notes.append(f"без ответа {len(partial)} запросов ({_short(partial[0])})")
            return SourceResult("reddit", True, items, note="; ".join(notes), backend=backend.name)
        except (FetchError, KeyError, ValueError) as exc:
            errors.append(f"{backend_cls.name}: {exc}")
    return SourceResult("reddit", False, error="; ".join(errors))

"""Steam: community discussions (topic + replies), user reviews, and the official news feed of the app."""

from __future__ import annotations

import html
import json
import re

from ..fetcher import BROWSER_UA, FetchError
from ..models import Item, SourceResult
from ..textutil import canonical_url, extract_links, strip_html
from . import SourceContext, ts

HEADERS = {"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.8"}


def _clean_author(raw: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", raw or "")).strip()


def parse_forum(page: str) -> list[dict]:
    topics = []
    for m in re.finditer(r'data-gidforumtopic="(\d+)"(.*?)(?=data-gidforumtopic="|forum_paging)', page, re.S):
        block = m.group(2)
        url = re.search(r'class="forum_topic_overlay" href="([^"]+)"', block)
        name = re.search(r'class="forum_topic_name[^"]*"[^>]*>(.*?)</div>', block, re.S)
        replies = re.search(r'forum_topic_reply_count">.*?([\d,]+)\s*</div>', block, re.S)
        last = re.search(r'data-timestamp="(\d+)"', block)
        if url and name:
            topics.append(
                {
                    "id": m.group(1),
                    "url": url.group(1),
                    "title": strip_html(name.group(1)),
                    "replies": int(replies.group(1).replace(",", "")) if replies else 0,
                    "last_post": int(last.group(1)) if last else None,
                }
            )
    return topics


def parse_topic(page: str) -> dict:
    title = re.search(r'class="topic"[^>]*>(.*?)</div>', page, re.S)
    op_text = re.search(r'id="forum_op_content_\d+"[^>]*>(.*?)</div>\s*<div class="forum_op_footer"', page, re.S)
    op_author = re.search(r'class="hoverunderline forum_op_author[^"]*"[^>]*>(.*?)</a>', page, re.S)
    op_time = re.search(r'commentthread_comment_timestamp"[^>]*data-timestamp="(\d+)"', page)
    replies = []
    pattern = (
        r'id="comment_(\d+)".*?commentthread_author_link[^>]*>\s*<bdi>(.*?)</bdi>.*?data-timestamp="(\d+)"'
        r'.*?commentthread_comment_text"[^>]*>(.*?)</div>'
    )
    for m in re.finditer(pattern, page, re.S):
        text = strip_html(m.group(4))
        text = re.sub(r"Originally posted by [^:]+:\s*", "« ", text)
        replies.append({"id": m.group(1), "author": _clean_author(m.group(2)), "ts": int(m.group(3)), "text": text})
    return {
        "title": strip_html(title.group(1)) if title else "",
        "text": strip_html(op_text.group(1)) if op_text else "",
        "author": _clean_author(op_author.group(1)) if op_author else "",
        "ts": int(op_time.group(1)) if op_time else None,
        "replies": replies,
    }


def fetch(ctx: SourceContext) -> SourceResult:
    app_id = ctx.cfg.source("steam").get("app_id")
    items: list[Item] = []
    notes = []
    try:
        forum = ctx.fetcher.get("steam", f"https://steamcommunity.com/app/{app_id}/discussions/", headers=HEADERS).text
    except FetchError as exc:
        return SourceResult("steam", False, error=f"обсуждения: {exc}")
    prefix = f"https://steamcommunity.com/app/{app_id}/discussions/"
    topics = [t for t in parse_forum(forum) if t["url"].startswith(prefix)]  # never follow other hosts
    for topic in topics[:20]:
        try:
            page = ctx.fetcher.get("steam", topic["url"], headers=HEADERS).text
        except FetchError as exc:
            notes.append(f"тема {topic['id']}: {exc}")
            continue
        t = parse_topic(page)
        op = Item(
            source="steam",
            kind="discussion",
            url=topic["url"],
            title=t["title"] or topic["title"],
            text=t["text"],
            author=t["author"],
            platform="Steam Community",
            published_at=ts(t["ts"]),
            only_title=not t["text"],
            links=extract_links(t["text"]),
            extra={"replies": topic["replies"], "topic_id": topic["id"]},
        )
        items.append(op)
        for r in t["replies"]:
            items.append(
                Item(
                    source="steam",
                    kind="comment",
                    url=f"{topic['url']}#c{r['id']}",
                    title=op.title,
                    text=r["text"],
                    author=r["author"],
                    platform="Steam Community",
                    published_at=ts(r["ts"]),
                    thread_url=topic["url"],
                    thread_published_at=op.published_at,
                    links=extract_links(r["text"]),
                    extra={"thread_title": op.title, "thread_author": op.author},
                )
            )

    try:
        resp = ctx.fetcher.get(
            "steam",
            f"https://store.steampowered.com/appreviews/{app_id}",
            params={"json": 1, "filter": "recent", "language": "all", "num_per_page": 50, "purchase_type": "all"},
            headers=HEADERS,
        )
        data = json.loads(resp.text)
        for r in data.get("reviews", []):
            items.append(
                Item(
                    source="steam",
                    kind="review",
                    url=f"https://steamcommunity.com/profiles/{r['author']['steamid']}/recommended/{app_id}/",
                    title=("Рекомендует" if r.get("voted_up") else "Не рекомендует") + " (обзор Steam)",
                    text=r.get("review", ""),
                    author=r["author"].get("steamid", ""),
                    platform="Steam Reviews",
                    published_at=ts(r.get("timestamp_created")),
                )
            )
    except (FetchError, ValueError, KeyError):
        notes.append("обзоров нет: игра в Steam ещё не вышла")

    try:
        resp = ctx.fetcher.get(
            "steam", "https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/", params={"appid": app_id, "count": 10}
        )
        for n in resp.json().get("appnews", {}).get("newsitems", []):
            items.append(
                Item(
                    source="steam",
                    kind="article",
                    url=n["url"],
                    title=n.get("title", ""),
                    text=strip_html(n.get("contents", "")),
                    author=n.get("author") or "Steam News",
                    platform="Steam News",
                    published_at=ts(n.get("date")),
                    extra={"official_feed": n.get("feedname") == "steam_community_announcements"},
                )
            )
    except (FetchError, ValueError):
        notes.append("новости приложения недоступны")

    for it in items:
        it.canonical_url = canonical_url(it.url) + (it.url[it.url.index("#") :] if "#c" in it.url else "")
    return SourceResult("steam", True, items, note="; ".join(notes), backend="steamcommunity")

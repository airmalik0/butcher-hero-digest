"""X (Twitter).

Live search needs the official API v2 (X_BEARER_TOKEN; recent search is a paid tier). Scraping x.com without an
account breaks X's terms, so without a token the source is reported as "not checked". Demo/replay mode reads
fixtures/x/saved_search.json - see the note inside that file for how it was captured.
"""

from __future__ import annotations

import json
import os
from datetime import datetime

from ..fetcher import FetchError
from ..models import Item, SourceResult
from ..textutil import canonical_url, extract_links
from . import SourceContext

API = "https://api.x.com/2/tweets/search/recent"


def parse_v2(data: dict) -> list[Item]:
    users = {u["id"]: u for u in data.get("includes", {}).get("users", [])}
    items = []
    for t in data.get("data", []):
        user = users.get(t.get("author_id"), {})
        handle = user.get("username") or t.get("author_id") or ""
        refs = t.get("referenced_tweets") or []
        created = t.get("created_at")
        item = Item(
            source="x",
            kind="post",
            url=f"https://x.com/{handle}/status/{t['id']}",
            title="",
            text=t.get("text", ""),
            author=f"@{handle}",
            platform="X",
            published_at=datetime.fromisoformat(created.replace("Z", "+00:00")) if created else None,
            links=extract_links(t.get("text", "")),
            extra={
                "handle": handle.lower(),
                "conversation_id": t.get("conversation_id"),
                "retweet_of": next((r["id"] for r in refs if r.get("type") == "retweeted"), ""),
                "quote_of": next((r["id"] for r in refs if r.get("type") == "quoted"), ""),
            },
        )
        if t.get("conversation_id") and t["conversation_id"] != t["id"]:
            item.kind = "comment"
            item.thread_url = f"https://x.com/i/status/{t['conversation_id']}"
        item.canonical_url = canonical_url(item.url)
        items.append(item)
    return items


def fetch(ctx: SourceContext) -> SourceResult:
    conf = ctx.cfg.source("x")
    if ctx.fetcher.mode == "replay":
        path = ctx.cfg.fixtures_dir / "x" / "saved_search.json"
        if not path.exists():
            return SourceResult("x", False, error="нет сохранённых данных X")
        return SourceResult(
            "x",
            True,
            parse_v2(json.loads(path.read_text("utf-8"))),
            note="сохранённые данные (живой поиск X без платного API недоступен)",
            backend="saved",
        )
    token = os.environ.get("X_BEARER_TOKEN")
    if not token:
        return SourceResult("x", False, error="поиск X без входа недоступен; нужен X_BEARER_TOKEN (API v2)")
    items: list[Item] = []
    try:
        for q in conf.get("queries", []):
            resp = ctx.fetcher.get(
                "x",
                API,
                headers={"Authorization": f"Bearer {token}"},
                params={
                    "query": q,
                    "max_results": 50,
                    "tweet.fields": "created_at,author_id,conversation_id,referenced_tweets,public_metrics",
                    "expansions": "author_id",
                    "user.fields": "username,name",
                },
            )
            items.extend(parse_v2(resp.json()))
    except (FetchError, ValueError) as exc:
        return SourceResult("x", False, error=str(exc))
    return SourceResult("x", True, items, backend="api v2")

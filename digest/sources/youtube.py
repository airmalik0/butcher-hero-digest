"""YouTube without an API key: yt-dlp reads the public search results and video pages.

From datacenter IPs (GitHub Actions) YouTube answers video pages with "Sign in to confirm you're not a bot", while
search still works. Then the date and description come from the channel's public RSS feed (latest 15 videos).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from urllib.parse import quote_plus

from ..fetcher import FetchError
from ..models import Item, SourceResult
from ..textutil import canonical_url, extract_links
from . import SourceContext

SORT_BY_DATE = "CAI%253D"
FEED = "https://www.youtube.com/feeds/videos.xml?channel_id={}"
NS = {
    "a": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}


def parse_feed(body: str) -> dict[str, dict]:
    """Channel RSS feed -> {video_id: {timestamp, title, description, view_count}}."""
    out = {}
    for e in ET.fromstring(body).iterfind("a:entry", NS):
        vid = e.findtext("yt:videoId", "", NS)
        try:
            stamp = datetime.fromisoformat(e.findtext("a:published", "", NS)).timestamp()
        except ValueError:
            continue
        stats = e.find("media:group/media:community/media:statistics", NS)
        views = stats.get("views") if stats is not None else None
        out[vid] = {
            "timestamp": stamp,
            "title": e.findtext("a:title", "", NS),
            "description": e.findtext("media:group/media:description", "", NS),
            "view_count": int(views) if views and views.isdigit() else None,
        }
    return out


def _channel_feed(ctx: SourceContext, channel_id: str, cache: dict) -> dict[str, dict]:
    if channel_id not in cache:
        try:
            cache[channel_id] = parse_feed(ctx.fetcher.get("youtube", FEED.format(channel_id), retries=1).text)
        except (FetchError, ET.ParseError):
            cache[channel_id] = {}
    return cache[channel_id]


def _ydl(opts: dict):
    import yt_dlp

    base = {"quiet": True, "no_warnings": True, "skip_download": True, "noprogress": True}
    return yt_dlp.YoutubeDL({**base, **opts})


def _search(url: str, limit: int) -> list[dict]:
    with _ydl({"extract_flat": "in_playlist", "playlistend": limit}) as ydl:
        info = ydl.extract_info(url, download=False)
    out = []
    for e in info.get("entries") or []:
        vid = e.get("id") or ""
        if len(vid) != 11:  # playlists and channels also appear in results
            continue
        out.append(
            {
                k: e.get(k)
                for k in (
                    "id",
                    "title",
                    "channel",
                    "channel_id",
                    "uploader_id",
                    "view_count",
                    "duration",
                    "description",
                )
            }
        )
    return out


def _details(video_id: str) -> dict:
    with _ydl({}) as ydl:
        info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
    keep = (
        "id",
        "title",
        "description",
        "channel",
        "channel_id",
        "uploader_id",
        "upload_date",
        "timestamp",
        "duration",
        "view_count",
        "like_count",
        "comment_count",
        "tags",
        "language",
    )
    return {k: info.get(k) for k in keep}


def _published(d: dict) -> datetime | None:
    if d.get("timestamp"):
        return datetime.fromtimestamp(d["timestamp"], UTC)
    if d.get("upload_date"):
        return datetime.strptime(d["upload_date"], "%Y%m%d").replace(tzinfo=UTC)
    return None


def fetch(ctx: SourceContext) -> SourceResult:
    conf = ctx.cfg.source("youtube")
    per_query = int(conf.get("max_per_query", 20))
    found: dict[str, dict] = {}
    errors = []
    queries = list(conf.get("queries", []))
    for q in queries:
        url = f"https://www.youtube.com/results?search_query={quote_plus(q)}&sp={SORT_BY_DATE}"
        try:
            for e in ctx.fetcher.call("youtube", f"search:{q}:{per_query}", lambda u=url: _search(u, per_query)):
                found.setdefault(e["id"], e)
        except FetchError as exc:
            errors.append(f"поиск «{q}»: {exc}")
    # official channel uploads: they are excluded from the digest but let us recognise mirrors and reactions
    for handle in ctx.cfg.official.get("youtube_channels", []):
        if not handle.startswith("@"):
            continue
        url = f"https://www.youtube.com/{handle}/videos"
        try:
            for e in ctx.fetcher.call("youtube", f"channel:{handle}:10", lambda u=url: _search(u, 10)):
                e.setdefault("channel", handle)
                e["_official_feed"] = True
                found.setdefault(e["id"], e)
        except FetchError as exc:
            errors.append(f"канал {handle}: {exc}")
    if queries and len(errors) >= len(queries):
        return SourceResult("youtube", False, error="; ".join(errors))

    items = []
    detail_budget = int(conf.get("details_limit", 25))
    feeds: dict[str, dict] = {}
    page_errors: list[str] = []
    via_feed = unresolved = 0
    for vid, e in found.items():
        url = f"https://www.youtube.com/watch?v={vid}"
        canon = canonical_url(url)
        if canon in ctx.known_urls:
            continue
        d = dict(e)
        if not e.get("_official_feed"):
            if detail_budget <= 0:
                continue  # no date without details: picked up by the next run instead of guessing
            detail_budget -= 1
            try:
                d.update(
                    {
                        k: v
                        for k, v in ctx.fetcher.call("youtube", f"video:{vid}", lambda v=vid: _details(v)).items()
                        if v not in (None, "")
                    }
                )
            except FetchError as exc:
                page_errors.append(str(exc))
                feed = _channel_feed(ctx, e.get("channel_id") or "", feeds) if e.get("channel_id") else {}
                if vid not in feed:
                    unresolved += 1  # no date: tried again by the next run instead of guessing
                    continue
                d.update({k: v for k, v in feed[vid].items() if v not in (None, "")})
                via_feed += 1
        description = (d.get("description") or "").strip()
        item = Item(
            source="youtube",
            kind="video",
            url=url,
            title=d.get("title") or "",
            text=description,
            author=d.get("channel") or d.get("uploader_id") or "",
            platform="YouTube",
            published_at=_published(d),
            only_title=len(description) < 40,
            links=extract_links(description),
            extra={
                "channel_id": d.get("channel_id") or "",
                "handle": d.get("uploader_id") or "",
                "views": d.get("view_count"),
                "duration": d.get("duration"),
                "official_feed": bool(e.get("_official_feed")),
            },
        )
        item.canonical_url = canon
        items.append(item)
    if page_errors:
        reason = "бот-проверка YouTube" if any("not a bot" in m for m in page_errors) else _short(page_errors[0])
        if not via_feed and not any(not i.extra["official_feed"] for i in items):
            error = f"страницы роликов не открылись ({reason}), ленты каналов их не содержат: проверено {unresolved}"
            return SourceResult("youtube", False, error="; ".join([error, *errors]))
        errors.insert(
            0,
            f"страницы роликов не открылись ({reason}): дата и описание из RSS-лент каналов у {via_feed}, "
            f"без даты отложено {unresolved}",
        )
    return SourceResult(
        "youtube", True, items, note="; ".join(errors), backend="yt-dlp" + (" + rss" if via_feed else "")
    )


def _short(message: str) -> str:
    return message.split(":", 1)[0][:60]

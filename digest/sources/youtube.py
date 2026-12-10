"""YouTube without an API key: yt-dlp reads the public search results and video pages."""

from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import quote_plus

from ..fetcher import FetchError
from ..models import Item, SourceResult
from ..textutil import canonical_url, extract_links
from . import SourceContext

SORT_BY_DATE = "CAI%253D"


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
            except FetchError:
                continue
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
    return SourceResult("youtube", True, items, note="; ".join(errors), backend="yt-dlp")

"""YouTube from a datacenter IP: search works, video pages ask to sign in. The channel feed below is a synthetic
sample in YouTube's RSS format (no real video)."""

from __future__ import annotations

from pathlib import Path

import httpx
from conftest import NOW

from digest.fetcher import Fetcher
from digest.sources import SourceContext, youtube

FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/"
 xmlns="http://www.w3.org/2005/Atom">
<entry><yt:videoId>AAAAAAAAAAA</yt:videoId><title>Butcher Hero boss tower guide</title>
 <published>2026-12-08T09:00:00+00:00</published>
 <media:group><media:description>How to clear floor 40 in Butcher Hero: upgrade the hook first.</media:description>
 <media:community><media:statistics views="1234"/></media:community></media:group></entry>
</feed>"""


def _ctx(cfg, monkeypatch, feed_status=200):
    def search(url, limit):
        if "/results?" not in url:
            return []
        return [
            {"id": "AAAAAAAAAAA", "title": "Butcher Hero boss tower guide", "channel": "SomeGamer", "channel_id": "UCx"}
        ]

    def details(video_id):
        raise RuntimeError("ERROR: [youtube] AAAAAAAAAAA: Sign in to confirm you're not a bot.")

    monkeypatch.setattr(youtube, "_search", search)
    monkeypatch.setattr(youtube, "_details", details)
    transport = httpx.MockTransport(lambda request: httpx.Response(feed_status, text=FEED))
    return SourceContext(cfg=cfg, fetcher=Fetcher("live", cfg.fixtures_dir, transport=transport), now=NOW)


def test_bot_check_on_video_pages_falls_back_to_channel_feed(cfg, monkeypatch):
    res = youtube.fetch(_ctx(cfg, monkeypatch))
    assert res.ok and res.backend == "yt-dlp + rss"
    (video,) = res.items
    assert video.published_at.date().isoformat() == "2026-12-08" and "floor 40" in video.text
    assert "бот-проверка" in res.note and "RSS" in res.note


def test_bot_check_without_feed_is_shown_as_not_checked(cfg, monkeypatch):
    res = youtube.fetch(_ctx(cfg, monkeypatch, feed_status=404))
    assert not res.ok and "бот-проверка" in res.error


API_DATA = Path(__file__).parent / "data" / "youtube_api"  # real search.list / videos.list answers, 10.12.2026


def _api_ctx(cfg, monkeypatch, status=200):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if status != 200:
            return httpx.Response(status, json={"error": {"code": status, "errors": [{"reason": "quotaExceeded"}]}})
        name = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, text=(API_DATA / f"{name}.json").read_text("utf-8"))

    monkeypatch.setenv("YOUTUBE_API_KEY", "test-youtube-key")
    monkeypatch.setattr(youtube, "_search", lambda url, limit: [])  # yt-dlp: official channel listing, fallback
    ctx = SourceContext(cfg=cfg, fetcher=Fetcher("live", cfg.fixtures_dir, transport=httpx.MockTransport(handler)))
    ctx.now = NOW
    return ctx, seen


def test_youtube_data_api_gives_dated_videos(cfg, monkeypatch):
    ctx, seen = _api_ctx(cfg, monkeypatch)
    res = youtube.fetch(ctx)
    assert res.ok and res.backend == "youtube data api"
    assert len(res.items) == 5 and all(i.published_at for i in res.items)
    assert {i.author for i in res.items} >= {"Game Hydro", "Shadic Gaming"}
    assert any("Hidden Chest" in i.title for i in res.items) and not any("&#39;" in i.title for i in res.items)
    assert all(r.headers["X-goog-api-key"] == "test-youtube-key" and "key=" not in str(r.url) for r in seen)
    searches = [r for r in seen if r.url.path.endswith("/search")]
    assert len(searches) == len(cfg.source("youtube")["queries"]) and searches[0].url.params["order"] == "date"


def test_youtube_api_refusal_falls_back_to_yt_dlp(cfg, monkeypatch):
    ctx, _ = _api_ctx(cfg, monkeypatch, status=403)
    res = youtube.fetch(ctx)
    assert res.backend.startswith("yt-dlp") and "YouTube Data API отказал (HTTP 403)" in res.note

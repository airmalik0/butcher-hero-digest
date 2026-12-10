"""YouTube from a datacenter IP: search works, video pages ask to sign in. The channel feed below is a synthetic
sample in YouTube's RSS format (no real video)."""

from __future__ import annotations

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

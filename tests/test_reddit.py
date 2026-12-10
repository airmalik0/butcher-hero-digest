"""Reddit without a key: the public feeds first, the PullPush mirror as a fallback, and an honest freshness label
when the mirror lags behind. The Atom feed below is a synthetic sample in reddit.com's feed format (no real posts)."""

from __future__ import annotations

from datetime import timedelta

import httpx
import pytest
from conftest import NOW, make_item, read_issue, run

from digest.fetcher import Fetcher
from digest.models import SourceResult
from digest.sources import SourceContext, reddit

SYNTHETIC_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<entry><author><name>/u/player_one</name></author>
 <category term="ButcherHero_HooknChew" label="r/ButcherHero_HooknChew"/>
 <content type="html">&lt;!-- SC_OFF --&gt;&lt;div class="md"&gt;&lt;p&gt;Boss tower floor 40 is impossible&lt;/p&gt;&lt;/div&gt;&lt;!-- SC_ON --&gt; submitted by &lt;a href="https://www.reddit.com/user/player_one"&gt;/u/player_one&lt;/a&gt;</content>
 <id>t3_abc123</id>
 <link href="https://www.reddit.com/r/ButcherHero_HooknChew/comments/abc123/boss_tower_floor_40/"/>
 <published>2026-12-09T10:00:00+00:00</published>
 <title>Boss tower floor 40</title></entry>
<entry><author><name>/u/player_two</name></author>
 <category term="ButcherHero_HooknChew" label="r/ButcherHero_HooknChew"/>
 <content type="html">&lt;div class="md"&gt;&lt;p&gt;Upgrade the hook first&lt;/p&gt;&lt;/div&gt;</content>
 <id>t1_kxyz12</id>
 <link href="https://www.reddit.com/r/ButcherHero_HooknChew/comments/abc123/boss_tower_floor_40/kxyz12/"/>
 <published>2026-12-09T11:00:00+00:00</published>
 <title>/u/player_two on Boss tower floor 40</title></entry>
</feed>"""


def _ctx(cfg, handler) -> SourceContext:
    fetcher = Fetcher("live", cfg.fixtures_dir, transport=httpx.MockTransport(handler))
    return SourceContext(cfg=cfg, fetcher=fetcher, now=NOW)


@pytest.fixture(autouse=True)
def _no_pause(monkeypatch):
    monkeypatch.setattr(reddit, "RSS_PAUSE", 0)
    monkeypatch.delenv("REDDIT_CLIENT_ID", raising=False)


def test_atom_feed_is_parsed_into_posts_and_comments():
    post, comment = reddit.parse_atom(SYNTHETIC_FEED)
    assert post["id"] == "abc123" and post["author"] == "player_one" and post["subreddit"] == "ButcherHero_HooknChew"
    assert "floor 40 is impossible" in post["selftext"] and "submitted by" not in post["selftext"]
    assert comment["link_id"] == "t3_abc123" and comment["_thread_title"] == "Boss tower floor 40"
    assert comment["permalink"].endswith("/comments/abc123/boss_tower_floor_40/kxyz12/")


def test_feeds_are_used_first_and_count_as_fresh(cfg):
    hosts = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == "www.reddit.com":
            return httpx.Response(200, text=SYNTHETIC_FEED)
        return httpx.Response(200, json={"data": []})

    res = reddit.fetch(_ctx(cfg, handler))
    assert res.ok and res.backend == "reddit rss" and res.fresh_until is None
    assert hosts[0] == "www.reddit.com"
    comment = next(i for i in res.items if i.kind == "comment")
    assert comment.title == "Boss tower floor 40" and comment.thread_url.endswith("/comments/abc123")


def test_lagging_mirror_is_reported_with_its_date(cfg):
    old = (NOW - timedelta(days=58)).timestamp()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "www.reddit.com":
            return httpx.Response(404, text="<feed><title>Not Found</title></feed>")
        post = {"id": "p1", "title": "Butcher Hero tier list", "author": "a", "subreddit": "ButcherHero_HooknChew"}
        return httpx.Response(200, json={"data": [{**post, "created_utc": old}]})

    res = reddit.fetch(_ctx(cfg, handler))
    assert res.ok and res.backend == "pullpush"
    assert res.fresh_until.date().isoformat() == "2026-10-13"
    assert "HTTP 404" in res.note


def test_page_says_reddit_is_checked_with_a_delay_and_never_claims_no_news(cfg, sources, fake_ai):
    sources.results["reddit"] = SourceResult(
        "reddit", True, [], backend="pullpush", fresh_until=NOW - timedelta(days=58)
    )
    run(cfg)
    issue = read_issue(cfg)
    assert issue["delayed"][0]["name"] == "reddit" and issue["all_checked"] is False and issue["no_news"] is False
    page = (cfg.site_dir / "index.html").read_text("utf-8")
    assert "Проверено с задержкой" in page and "свежие данные до 13 октября 2026" in page
    assert "Новых публикаций нет." not in page


def test_first_issue_says_since_when_it_was_accumulated(cfg, sources, fake_ai):
    sources.set(
        "steam",
        [
            make_item(
                "steam",
                "discussion",
                "https://steamcommunity.com/app/4744010/discussions/0/7/",
                title="Butcher Hero hook build",
                text="Which hook upgrades first in Butcher Hero?",
                days_ago=20,
            )
        ],
    )
    run(cfg)
    assert read_issue(cfg)["accumulated_since"] == "2026-11-20"
    assert "Первый выпуск: накоплено с 20 ноября 2026" in (cfg.site_dir / "index.html").read_text("utf-8")
    run(cfg, now=NOW + timedelta(days=1))
    assert read_issue(cfg, "2026-12-11")["accumulated_since"] is None

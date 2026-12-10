"""Other checks that matter for the digest to be trusted."""

from __future__ import annotations

from datetime import timedelta

import pytest
from conftest import NOW, count, make_item, read_issue, run

from digest.textutil import canonical_url


@pytest.mark.parametrize(
    ("url", "canonical"),
    [
        (
            "https://www.reddit.com/r/ButcherHero_HooknChew/comments/1abc23/title/?utm_source=share",
            "https://reddit.com/comments/1abc23",
        ),
        ("https://old.reddit.com/r/x/comments/1abc23/t/kxyz12/", "https://reddit.com/comments/1abc23/_/kxyz12"),
        ("https://youtu.be/dhdWSOE3sZ4?si=abc", "https://youtube.com/watch?v=dhdWSOE3sZ4"),
        ("https://m.youtube.com/watch?v=dhdWSOE3sZ4&t=10", "https://youtube.com/watch?v=dhdWSOE3sZ4"),
        ("https://www.youtube.com/shorts/dhdWSOE3sZ4", "https://youtube.com/watch?v=dhdWSOE3sZ4"),
        ("https://twitter.com/Multicast_Games/status/123?s=20", "https://x.com/multicast_games/status/123"),
        (
            "https://www.bing.com/news/apiclick.aspx?ref=FexRss&url=https%3a%2f%2fsite.com%2fa%3futm_source%3dx%26id%3d2",
            "https://site.com/a?id=2",
        ),
    ],
)
def test_canonical_url(url, canonical):
    assert canonical_url(url) == canonical


def test_namesakes_are_dropped_but_game_posts_with_the_same_words_stay(cfg, sources, fake_ai):
    boys = make_item(
        "reddit",
        "post",
        "https://www.reddit.com/r/TheBoys/comments/ee5555/butcher/",
        title="Billy Butcher is the real hero of The Boys",
        text="Homelander debate",
        subreddit="TheBoys",
    )
    dresden = make_item(
        "news",
        "article",
        "https://site.com/jim-butcher-hero",
        title="Jim Butcher's new Dresden book: a hero's side quest",
        text="Review of the novel.",
    )
    game = make_item(
        "reddit",
        "post",
        "https://www.reddit.com/r/AndroidGaming/comments/ff6666/bh/",
        title="Butcher Hero: is the Boss Tower worth it?",
        text="Hook'n'Chew RPG, mythic drops",
        subreddit="AndroidGaming",
    )
    sources.set("reddit", [boys, game])
    sources.set("news", [dresden])
    run(cfg)
    issue = read_issue(cfg)
    assert [c["items"][0]["url"] for c in issue["cards"]] == [game.url]
    assert issue["excluded"]["homonym"] == 2


def test_new_comment_in_old_thread_is_marked_as_update(cfg, sources, fake_ai):
    old_thread = make_item(
        "reddit",
        "post",
        "https://www.reddit.com/r/ButcherHero_HooknChew/comments/gg7777/geode/",
        title="Geode question",
        text="What do geodes drop?",
        days_ago=60,
    )
    sources.set("reddit", [old_thread])
    run(cfg, now=NOW - timedelta(days=59))

    fresh = make_item(
        "reddit",
        "comment",
        "https://www.reddit.com/r/ButcherHero_HooknChew/comments/gg7777/geode/c1/",
        text="After update 2 geodes drop mythic shards, tested 40 of them.",
        days_ago=0,
        thread_url=old_thread.url,
    )
    fresh.thread_published_at = old_thread.published_at
    sources.set("reddit", [old_thread, fresh])
    run(cfg)
    card = read_issue(cfg)["cards"][0]
    assert card["is_update"] is True and card["thread_updates"] == 1
    assert any(i["is_thread_update"] and i["new_today"] for i in card["items"])
    assert "новое в старой ветке" in (cfg.site_dir / "index.html").read_text("utf-8")


def test_same_topic_on_several_platforms_is_one_card(cfg, sources, fake_ai):
    title = "Butcher Hero: all 47 items, what drops them, and where + 57 Chests Map"
    sources.set(
        "reddit",
        [
            make_item(
                "reddit",
                "post",
                "https://www.reddit.com/r/ButcherHero_HooknChew/comments/hh8888/x/",
                title=title,
                text="Full map in the comments.",
                author="DEMON8209",
            )
        ],
    )
    sources.set(
        "youtube",
        [
            make_item(
                "youtube",
                "video",
                "https://www.youtube.com/watch?v=bbbbbbbbbbb",
                title="Butcher Hero 57 chests map and all 47 items drops",
                author="S3M4RiL",
            )
        ],
    )
    sources.set(
        "news",
        [
            make_item(
                "news",
                "article",
                "https://site.com/butcher-hero-items-drops-chests-map",
                title="Butcher Hero items: drops and chests map",
                text="",
                author="GameSite",
            )
        ],
    )
    run(cfg)
    cards = read_issue(cfg)["cards"]
    assert len(cards) == 1
    assert set(cards[0]["platforms"]) == {"r/ButcherHero_HooknChew", "YouTube", "GameSite"}


def test_cross_post_with_same_text_is_merged_not_duplicated(cfg, sources, fake_ai):
    text = "Butcher Hero save editing guide for iOS: export the save, change gems, import it back. Works on 2.1."
    a = make_item(
        "reddit",
        "post",
        "https://www.reddit.com/r/ButcherHero_HooknChew/comments/ii9999/a/",
        title="iOS Save Editing Guide",
        text=text,
    )
    b = make_item(
        "reddit",
        "post",
        "https://www.reddit.com/r/ButcherHero_SaveFile/comments/jj0000/b/",
        title="iOS save file editing (repost)",
        text=text,
        subreddit="ButcherHero_SaveFile",
    )
    sources.set("reddit", [a, b])
    run(cfg)
    issue = read_issue(cfg)
    assert len(issue["cards"]) == 1 and len(issue["cards"][0]["items"]) == 2
    assert issue["excluded"]["duplicate"] == 1


def test_no_news_only_after_every_source_was_checked(cfg, sources, fake_ai):
    run(cfg)
    assert read_issue(cfg)["no_news"] is True
    assert "Новых публикаций нет" in (cfg.site_dir / "index.html").read_text("utf-8")

    sources.fail("x", "поиск X без входа недоступен")
    run(cfg, now=NOW + timedelta(hours=1))
    issue = read_issue(cfg)
    assert issue["no_news"] is False and issue["unverified"][0]["name"] == "x"
    page = (cfg.site_dir / "index.html").read_text("utf-8")
    assert "Новых публикаций нет" not in page and "проверены не все источники" in page


def test_failed_source_keeps_previous_data(cfg, sources, fake_ai):
    sources.set(
        "steam",
        [
            make_item(
                "steam",
                "discussion",
                "https://steamcommunity.com/app/4744010/discussions/0/1/",
                title="Release date?",
                text="When on PC?",
            )
        ],
    )
    run(cfg)
    before = count(cfg, "items")
    sources.fail("steam", "HTTP 502")
    run(cfg, now=NOW + timedelta(days=1))
    assert count(cfg, "items") == before
    assert (cfg.data_dir / "issues" / "2026-12-10.json").exists()  # yesterday's issue untouched
    assert read_issue(cfg, "2026-12-11")["unverified"][0]["name"] == "steam"
    archive = (cfg.site_dir / "archive.html").read_text("utf-8")
    assert "2026-12-10.html" in archive and "2026-12-11.html" in archive


def test_rejected_key_stops_ai_and_is_shown(cfg, sources, fake_ai):
    fake_ai.mode = "badkey"
    sources.set(
        "youtube",
        [
            make_item(
                "youtube",
                "video",
                "https://www.youtube.com/watch?v=ccccccccccc",
                title="Butcher Hero tier list",
                author="X",
            )
        ],
    )
    sources.set(
        "news",
        [
            make_item(
                "news",
                "article",
                "https://site.com/butcher-hero-codes",
                title="Butcher Hero promo codes",
                author="Site",
            )
        ],
    )
    result = run(cfg)
    assert result["ai"]["ok"] is False and "ключ" in result["ai"]["error"]
    assert fake_ai.calls == 1  # stopped after the first refusal instead of hammering the provider
    assert all(c["ai_status"] == "pending" for c in read_issue(cfg)["cards"])


def test_old_publications_outside_the_window_are_skipped(cfg, sources, fake_ai):
    sources.set(
        "youtube",
        [
            make_item(
                "youtube",
                "video",
                "https://www.youtube.com/watch?v=ddddddddddd",
                title="Butcher Hero first look",
                author="X",
                days_ago=400,
            )
        ],
    )
    run(cfg)
    assert read_issue(cfg)["cards"] == [] and read_issue(cfg)["excluded"]["stale"] == 1


def test_busy_day_keeps_page_short_and_spends_quota_on_top_topics(cfg, sources, fake_ai):
    cfg.raw["issue"]["max_cards"] = 2
    cfg.ai.max_cards_per_run = 2
    big = make_item(
        "reddit",
        "post",
        "https://www.reddit.com/r/ButcherHero_HooknChew/comments/kk1111/x/",
        title="Boss Tower floor 14 wall",
        text="Is it the build or the levels?",
        num_comments=40,
    )
    replies = [
        make_item(
            "reddit",
            "comment",
            f"https://www.reddit.com/r/ButcherHero_HooknChew/comments/kk1111/x/c{n}/",
            text=f"reply {n}: levels matter more",
            thread_url=big.url,
            days_ago=0,
        )
        for n in range(5)
    ]
    small = [
        make_item(
            "youtube",
            "video",
            f"https://www.youtube.com/watch?v=small{n:06d}",
            title=t,
            author=f"ch{n}",
        )
        for n, t in enumerate(
            ["Butcher Hero blacksmith tips", "Butcher Hero golem farming route", "Butcher Hero promo codes december"]
        )
    ]
    sources.set("reddit", [big, *replies])
    sources.set("youtube", small)
    result = run(cfg)
    issue = read_issue(cfg)
    assert result["ai"]["ok"] is True and result["ai"]["done"] == 2
    assert len(issue["cards"]) == 2 and len(issue["more"]) == 2
    assert issue["cards"][0]["items"][0]["url"] == big.url  # the busiest topic leads and has a summary
    assert issue["cards"][0]["ai_status"] == "done"
    assert "ИИ недоступен" not in (cfg.site_dir / "index.html").read_text("utf-8")


def test_later_run_spends_spare_quota_and_a_broken_key_keeps_old_summaries(cfg, sources, fake_ai):
    cfg.ai.max_cards_per_run = 1
    videos = [
        make_item("youtube", "video", f"https://www.youtube.com/watch?v=spare{n:06d}", title=t, author=f"ch{n}")
        for n, t in enumerate(["Butcher Hero blacksmith tips", "Butcher Hero golem farming", "Butcher Hero codes"])
    ]
    sources.set("youtube", videos)
    run(cfg)
    assert [c["ai_status"] for c in read_issue(cfg)["cards"]].count("done") == 1

    run(cfg, now=NOW + timedelta(hours=1))  # nothing new: the spare quota goes to today's skipped topics
    assert [c["ai_status"] for c in read_issue(cfg)["cards"]].count("done") == 2

    fake_ai.mode = "badkey_list"  # failure drill: the AI is tried, refuses, and the page says so
    calls = fake_ai.calls
    run(cfg, now=NOW + timedelta(hours=2))
    issue = read_issue(cfg)
    assert issue["ai"]["ok"] is False and "ключ ИИ отклонён" in issue["ai"]["error"]
    assert [c["ai_status"] for c in issue["cards"]].count("done") == 2  # earlier summaries are kept
    assert "ИИ недоступен" in (cfg.site_dir / "index.html").read_text("utf-8")
    assert fake_ai.calls == calls + 1  # stopped at the first refusal instead of failing card after card


def _two_cards(sources):
    sources.set(
        "youtube",
        [make_item("youtube", "video", "https://www.youtube.com/watch?v=ddddddddddd", title="Butcher Hero boss tower")],
    )
    sources.set(
        "news", [make_item("news", "article", "https://site.com/butcher-hero-island", title="Butcher Hero island")]
    )


@pytest.mark.parametrize(("failure", "tries"), [("down", 3), ("timeout", 3), ("quota", 2)])
def test_main_model_down_hands_the_cards_to_the_next_link(cfg, sources, fake_ai, failure, tries):
    cfg.ai.fallback_models = ["backup-model"]
    fake_ai.per_model = {"test-model": failure}
    _two_cards(sources)
    result = run(cfg)
    assert result["ai"]["ok"] is True and result["ai"]["by_model"] == {"backup-model": 2}
    assert fake_ai.models.count("test-model") == tries  # retried, then skipped for the rest of the run
    cards = read_issue(cfg)["cards"]
    assert all(c["ai_status"] == "done" and c["ai_model"] == "backup-model" for c in cards)
    page = (cfg.site_dir / "index.html").read_text("utf-8")
    assert "ИИ недоступен" not in page and "Пересказ ИИ: backup-model" in page


def test_rejected_key_skips_its_provider_and_only_all_links_down_stop_the_ai(cfg, sources, fake_ai):
    cfg.ai.fallback_models = ["backup-model"]
    cfg.ai.fallback_providers = [{"base_url": "https://other.example/v1", "models": ["other-model"], "api_key": "k2"}]
    fake_ai.per_model = {"test-model": "badkey_list"}
    _two_cards(sources)
    result = run(cfg)
    assert result["ai"]["ok"] is True and result["ai"]["by_model"] == {"other-model": 2}
    assert fake_ai.models.count("test-model") == 1
    assert "backup-model" not in fake_ai.models  # same provider and key as the rejected link
    summaries = {c["card_id"]: c["summary"] for c in read_issue(cfg)["cards"]}

    # later the same day every link is down: the AI stops, earlier summaries stay, the page says so
    fake_ai.per_model, fake_ai.mode = {}, "down"
    new = make_item(
        "reddit",
        "post",
        "https://www.reddit.com/r/ButcherHero_HooknChew/comments/ee5555/chest_map/",
        title="Butcher Hero chest map",
        text="Where is the chest on island 3?",
    )
    sources.set("reddit", [new])
    result = run(cfg, now=NOW + timedelta(hours=2))
    assert result["ai"]["ok"] is False
    assert all(m in result["ai"]["error"] for m in ("test-model", "backup-model", "other-model"))
    issue = read_issue(cfg)
    assert {c["card_id"]: c["summary"] for c in issue["cards"] if c["card_id"] in summaries} == summaries
    assert [c["ai_status"] for c in issue["cards"]].count("pending") == 1
    assert "ИИ недоступен" in (cfg.site_dir / "index.html").read_text("utf-8")

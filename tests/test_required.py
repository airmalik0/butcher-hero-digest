"""The four checks the assignment asks for."""

from __future__ import annotations

from datetime import timedelta

from conftest import NOW, count, make_item, read_issue, run

ANNOUNCE = (
    "Update 2 is live! Boss Tower gets 20 new floors, the Blacksmith can now reforge mythic items, "
    "and daily chests drop more gems. Thank you for playing Butcher Hero!"
)


def official_post():
    return make_item(
        "x",
        "post",
        "https://x.com/multicast_games/status/2130000000000000001",
        text=ANNOUNCE,
        author="@multicast_games",
        handle="multicast_games",
        days_ago=2,
    )


def test_official_post_is_excluded(cfg, sources, fake_ai):
    off_reddit = make_item(
        "reddit",
        "post",
        "https://www.reddit.com/r/ButcherHeroOfficial/comments/aa1111/update_2/",
        title="Update 2 patch notes",
        text=ANNOUNCE,
        subreddit="ButcherHeroOfficial",
    )
    off_site = make_item(
        "news",
        "article",
        "https://multicastgames.com/news/butcher-hero-update-2",
        title="Butcher Hero Update 2",
        text=ANNOUNCE,
        author="Multicast Games",
    )
    sources.set("x", [official_post()])
    sources.set("reddit", [off_reddit])
    sources.set("news", [off_site])
    result = run(cfg)

    issue = read_issue(cfg)
    assert issue["cards"] == []
    assert result["excluded"].get("official") == 3
    assert issue["excluded"]["official"] == 3
    page = (cfg.site_dir / "index.html").read_text("utf-8")
    assert "multicast_games/status" not in page and "multicastgames.com/news" not in page


def test_mirror_of_official_post_is_excluded(cfg, sources, fake_ai):
    repost = make_item(
        "reddit",
        "post",
        "https://www.reddit.com/r/ButcherHero_HooknChew/comments/bb2222/update_2_is_live/",
        title="Update 2 is live!",
        text=ANNOUNCE,
        author="fan_reposter",
    )
    sources.set("x", [official_post()])
    sources.set("reddit", [repost])
    run(cfg)
    assert read_issue(cfg)["cards"] == []
    assert read_issue(cfg)["excluded"].get("mirror") == 1


def test_independent_review_of_same_event_is_kept(cfg, sources, fake_ai):
    review = make_item(
        "youtube",
        "video",
        "https://www.youtube.com/watch?v=abcdefghijk",
        title="Butcher Hero Update 2 honest review: Boss Tower is harder, reforge is a gem sink",
        text=ANNOUNCE + " I tested all 20 new floors: from floor 14 the bosses one-shot a level 60 build. "
        "Reforging a mythic costs 300 gems, so free players will wait weeks. My verdict: grind first, then climb.",
        author="Game Hydro",
        channel_id="UC_thirdparty",
        days_ago=1,
    )
    sources.set("x", [official_post()])
    sources.set("youtube", [review])
    run(cfg)

    cards = read_issue(cfg)["cards"]
    assert len(cards) == 1
    card = cards[0]
    assert card["items"][0]["url"] == "https://www.youtube.com/watch?v=abcdefghijk"
    assert card["reacts_to"]["url"].startswith("https://x.com/multicast_games/status/")
    added = " ".join(card["items"][0]["added_by_author"])
    assert "floor 14" in added and "300 gems" in added
    page = (cfg.site_dir / "index.html").read_text("utf-8")
    assert "Что добавил автор" in page and "реакция на пост студии" in page


def test_rerun_creates_no_duplicates(cfg, sources, fake_ai):
    thread = make_item(
        "reddit",
        "post",
        "https://www.reddit.com/r/ButcherHero_HooknChew/comments/cc3333/boss_tower/",
        title="Why is Boss Tower floor 14 so hard?",
        text="Stuck for days, my build is 60.",
    )
    reply = make_item(
        "reddit",
        "comment",
        "https://www.reddit.com/r/ButcherHero_HooknChew/comments/cc3333/boss_tower/kk1/",
        text="Upgrade the hook first, damage scales from it.",
        thread_url=thread.url,
        days_ago=0,
    )
    video = make_item(
        "youtube",
        "video",
        "https://youtu.be/zzzzzzzzzzz?si=share",
        title="Butcher Hero gems guide",
        text="Where to farm gems without paying.",
        author="ViRoMax",
    )
    sources.set("reddit", [thread, reply])
    sources.set("youtube", [video])
    first = run(cfg)
    items, cards = count(cfg, "items"), count(cfg, "cards")
    issue_cards = len(read_issue(cfg)["cards"])

    # same answers again, plus the same video under another URL form
    sources.set(
        "youtube",
        [
            video,
            make_item(
                "youtube",
                "video",
                "https://www.youtube.com/watch?v=zzzzzzzzzzz&t=5",
                title="Butcher Hero gems guide",
                author="ViRoMax",
            ),
        ],
    )
    second = run(cfg, now=NOW + timedelta(hours=2))

    assert first["new_items"] == 3 and second["new_items"] == 0
    assert second["new_cards"] == 0 and second["updated_cards"] == 0
    assert count(cfg, "items") == items and count(cfg, "cards") == cards
    assert len(read_issue(cfg)["cards"]) == issue_cards
    assert fake_ai.calls == cards  # nothing was summarized twice


def test_ai_quota_exhausted_keeps_old_data_and_shows_unchecked_sources(cfg, sources, fake_ai):
    old = make_item(
        "youtube",
        "video",
        "https://www.youtube.com/watch?v=aaaaaaaaaaa",
        title="Butcher Hero beginner guide",
        text="Tips for the first islands.",
        author="Game Hydro",
    )
    sources.set("youtube", [old])
    run(cfg)
    assert read_issue(cfg)["cards"][0]["ai_status"] == "done"
    summary_before = read_issue(cfg)["cards"][0]["summary"]

    fake_ai.mode = "quota"
    new = make_item(
        "reddit",
        "post",
        "https://www.reddit.com/r/ButcherHero_HooknChew/comments/dd4444/gems_glitch/",
        title="Butcher Hero gems disappeared after update",
        text="Lost 500 gems after restart, anyone else?",
    )
    sources.set("reddit", [new])
    sources.fail("news", "HTTP 503 from news.google.com")
    later = NOW + timedelta(hours=3)
    result = run(cfg, now=later)

    assert result["ai"]["ok"] is False and "квота" in result["ai"]["error"]
    issue = read_issue(cfg)
    by_url = {c["items"][0]["url"]: c for c in issue["cards"]}
    assert by_url[old.url]["summary"] == summary_before  # earlier summary intact
    pending = by_url[new.url]
    assert pending["ai_status"] == "pending" and pending["summary"] is None
    assert [s["name"] for s in issue["unverified"]] == ["news"]
    assert issue["no_news"] is False
    page = (cfg.site_dir / "index.html").read_text("utf-8")
    assert "ИИ недоступен" in page and "Не проверено сегодня" in page and "Игровые сайты и блоги" in page
    assert "Lost 500 gems" in page  # original text shown instead of the missing summary

    # quota back: the pending card is summarized on the next run, nothing else is redone
    fake_ai.mode = "ok"
    calls = fake_ai.calls
    sources.set("news", [])
    run(cfg, now=later + timedelta(hours=1))
    assert fake_ai.calls == calls + 1
    assert all(c["ai_status"] == "done" for c in read_issue(cfg)["cards"])

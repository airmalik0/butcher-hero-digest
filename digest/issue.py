"""Builds the issue of a day (data/issues/YYYY-MM-DD.json) from the state: what changed today and what was checked."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from .config import Config
from .models import Item
from .store import Store, iso
from .summarize import validate
from .textutil import clip

SOURCE_TITLES = {
    "reddit": "Reddit",
    "youtube": "YouTube",
    "news": "Игровые сайты и блоги",
    "steam": "Steam",
    "x": "X (Twitter)",
}
KIND_TYPE = {
    "video": "ролик",
    "article": "статья",
    "review": "обзор",
    "discussion": "обсуждение",
    "post": "обсуждение",
    "comment": "обсуждение",
}
KIND_LABEL = {
    "video": "ролик",
    "article": "статья",
    "review": "обзор Steam",
    "discussion": "тема",
    "post": "пост",
    "comment": "комментарий",
}


def score_items(items: list[Item]) -> float:
    """How much a topic deserves a place on the page: reach across platforms, new messages, discussion size."""
    platforms = {i.platform for i in items}
    comments = sum(1 for i in items if i.kind == "comment")
    substantial = sum(1 for i in items if i.kind in ("video", "article", "review") and not i.only_title)
    reddit_comments = max((int(i.extra.get("num_comments") or 0) for i in items), default=0)
    views = max((int(i.extra.get("views") or 0) for i in items), default=0)
    replies = max((int(i.extra.get("replies") or 0) for i in items), default=0)
    return (
        3 * (len(platforms) - 1)
        + min(comments, 12) * 0.75
        + 2 * substantial
        + min(reddit_comments, 20) / 4
        + min(replies, 20) / 4
        + (2 if views >= 10_000 else 1 if views >= 1_000 else 0)
        + (1.5 if any(i.is_thread_update for i in items) else 0)
    )


def main_source(items: list[Item]) -> str:
    main = next((i for i in items if i.kind != "comment"), items[0] if items else None)
    return main.source if main else ""


def prioritize(cards: list, items_of, per_source: int = 4) -> list:
    """Order topics for the page and the AI quota: the best few of every source first, then the rest by score.
    Without it a busy subreddit would take every slot and articles or Steam threads would never get a summary."""
    scored = sorted(cards, key=lambda c: -score_items(items_of(c)))
    taken: dict[str, int] = {}
    head, tail = [], []
    for c in scored:
        src = main_source(items_of(c))
        if taken.get(src, 0) < per_source:
            taken[src] = taken.get(src, 0) + 1
            head.append(c)
        else:
            tail.append(c)
    return head + tail


def day_bounds(now: datetime) -> tuple[str, str, str]:
    day = now.astimezone(UTC).date()
    start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    return day.isoformat(), iso(start), iso(start + timedelta(days=1))


def _item_view(n: int, it: Item, day_start: str, store: Store) -> dict:
    reacts = store.item_by_id(it.reacts_to) if it.reacts_to else None
    return {
        "n": n,
        "kind": it.kind,
        "kind_label": KIND_LABEL.get(it.kind, it.kind),
        "source": it.source,
        "platform": it.platform,
        "author": it.author,
        "date": it.published_at.date().isoformat() if it.published_at else None,
        "url": it.url,
        "title": it.title,
        "excerpt": clip(it.text, 280),
        "only_title": it.only_title,
        "is_thread_update": it.is_thread_update,
        "new_today": (it.extra.get("first_seen_at") or "") >= day_start,
        "duplicate": bool(it.extra.get("duplicate_of")),
        "reacts_to": {"url": reacts.url, "title": reacts.title or clip(reacts.text, 90)} if reacts else None,
        "added_by_author": it.extra.get("added_by_author") or [],
    }


def card_view(row, store: Store, day_start: str) -> dict:
    items = store.card_items(row["card_id"])
    summary = json.loads(row["summary"]) if row["summary"] else None
    if summary:
        order = summary.get("item_order")
        model = clip(str(summary.get("model") or ""), 80)
        summary = {**validate(summary, len(order or []) or 99), "item_order": order, "model": model}
    order = (summary or {}).get("item_order") or []
    ordered = sorted(
        items,
        key=lambda i: (
            order.index(i.item_id) if i.item_id in order else len(order) + 1,
            i.published_at or datetime.min.replace(tzinfo=UTC),
        ),
    )
    views = [_item_view(n, it, day_start, store) for n, it in enumerate(ordered, 1)]
    by_ref = {n: v for n, v in enumerate(views, 1)}
    dates = [v["date"] for v in views if v["date"]]
    main = next((it for it in ordered if it.kind != "comment"), ordered[0] if ordered else None)
    fallback_type = KIND_TYPE.get(main.kind, "материал") if main else "материал"
    card = {
        "card_id": row["card_id"],
        "headline": (summary or {}).get("headline") or row["title"],
        "type": (summary or {}).get("type") or fallback_type,
        "summary": (summary or {}).get("summary"),
        "debate": (summary or {}).get("debate"),
        "facts": (summary or {}).get("facts") or [],
        "opinions": (summary or {}).get("opinions") or [],
        "bugs": (summary or {}).get("bugs") or [],
        "added_by_author": (summary or {}).get("added_by_author"),
        "key_refs": [r for r in (summary or {}).get("key_refs") or [] if r in by_ref],
        "ai_status": "done" if summary and row["ai_status"] == "done" else row["ai_status"],
        "ai_model": (summary or {}).get("model") or "",
        "ai_error": row["ai_error"] or "",
        "stale_summary": bool(summary) and row["ai_status"] != "done",
        "is_update": row["created_at"] < day_start,
        "only_title": all(v["only_title"] for v in views) if views else False,
        "platforms": sorted({v["platform"] for v in views if v["platform"]}),
        "first_date": min(dates) if dates else None,
        "last_date": max(dates) if dates else None,
        "items": views,
        "new_items": sum(1 for v in views if v["new_today"]),
        "thread_updates": sum(1 for v in views if v["is_thread_update"] and v["new_today"]),
        "reacts_to": next((v["reacts_to"] for v in views if v["reacts_to"]), None),
        "score": round(score_items(items), 2),
    }
    if not card["added_by_author"]:
        added = next((v["added_by_author"] for v in views if v["added_by_author"]), [])
        card["added_by_author_raw"] = added[:3]
    return card


def build_issue(cfg: Config, store: Store, now: datetime) -> dict:
    date, start, end = day_bounds(now)
    runs = store.runs_between(start, end)
    sources: dict[str, dict] = {}
    ai = {}
    excluded: dict[str, int] = {}
    for r in runs:  # later runs of the day override earlier statuses
        for name, st in json.loads(r["sources"] or "{}").items():
            prev = sources.get(name, {})
            sources[name] = {
                **st,
                "title": SOURCE_TITLES.get(name, name),
                "checked_ok_earlier": prev.get("ok") or prev.get("checked_ok_earlier", False),
            }
        ai = json.loads(r["ai"] or "{}") or ai
        for status, count in store.status_counts(r["run_id"]).items():
            excluded[status] = excluded.get(status, 0) + count
    cards = [card_view(row, store, start) for row in store.cards_updated_between(start, end)]
    cards = prioritize(cards, lambda c: store.card_items(c["card_id"]))
    cards.sort(key=lambda c: c["summary"] is None and c["ai_status"] == "skipped")  # stable: keeps priority order
    limit = int(cfg.raw.get("issue", {}).get("max_cards", 30))
    more = [
        {
            "card_id": c["card_id"],
            "headline": c["headline"],
            "url": c["items"][0]["url"] if c["items"] else "",
            "platforms": c["platforms"],
            "date": c["last_date"],
            "count": len(c["items"]),
            "type": c["type"],
        }
        for c in cards[limit:]
    ]
    cards = cards[:limit]
    failed = [{"name": k, **v} for k, v in sources.items() if not v.get("ok")]
    delayed = [{"name": k, **v} for k, v in sources.items() if v.get("ok") and v.get("fresh_until")]
    dates = [d for c in cards for d in (c["first_date"],) if d] + [m["date"] for m in more if m["date"]]
    first_issue = not store.has_runs_before(start)
    accumulated_since = min(dates) if first_issue and dates and min(dates) < date else None
    issue = {
        "date": date,
        "generated_at": iso(now),
        "runs": len(runs),
        "mode": runs[-1]["mode"] if runs else cfg.fetch_mode,
        "sources": sources,
        "unverified": failed,
        "delayed": delayed,
        "all_checked": bool(sources) and not failed and not delayed,
        "first_issue": first_issue,
        "accumulated_since": accumulated_since,
        "ai": ai,
        "cards": cards,
        "more": more,
        "no_news": bool(sources) and not failed and not delayed and not cards,
        "excluded": {k: v for k, v in excluded.items() if k != "kept"},
    }
    out = cfg.data_dir / "issues"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{date}.json").write_text(json.dumps(issue, ensure_ascii=False, indent=1), "utf-8")
    return issue

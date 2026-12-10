"""One run: collect -> classify -> dedup -> cluster -> summarize -> issue JSON -> site."""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime

from .ai import AIClient
from .cluster import Clusterer
from .config import Config
from .fetcher import Fetcher
from .filters import Classifier, near_duplicate
from .issue import build_issue, day_bounds, prioritize
from .models import SourceResult
from .sources import SourceContext, all_sources
from .store import Store, iso
from .summarize import AIBadAnswer, AIUnavailable, summarize_card
from .textutil import is_web_url, sha1

log = logging.getLogger("digest")
MAX_ITEMS_FOR_AI = 24


def select_for_ai(items):
    main = [i for i in items if i.kind != "comment"][:8]
    comments = sorted(
        (i for i in items if i.kind == "comment"),
        key=lambda i: i.published_at or datetime.min.replace(tzinfo=UTC),
        reverse=True,
    )
    return main + sorted(
        comments[: MAX_ITEMS_FOR_AI - len(main)], key=lambda i: i.published_at or datetime.min.replace(tzinfo=UTC)
    )


def collect(cfg: Config, fetcher: Fetcher, store: Store, now: datetime, only: list[str] | None = None):
    ctx = SourceContext(cfg=cfg, fetcher=fetcher, now=now, known_urls=store.known_urls())
    results: list[SourceResult] = []
    for name, fetch in all_sources().items():
        if only and name not in only:
            continue
        if not cfg.source(name).get("enabled", True):
            continue
        log.info("source %s ...", name)
        try:
            res = fetch(ctx)
        except Exception as exc:  # one broken adapter must not stop the others
            log.exception("source %s crashed", name)
            res = SourceResult(name, False, error=f"{type(exc).__name__}: {exc}")
        log.info("source %s: ok=%s items=%d %s", name, res.ok, len(res.items), res.error or res.note)
        results.append(res)
    return results


def ingest(cfg: Config, store: Store, results: list[SourceResult], run_id: int, now: datetime) -> list:
    classifier = Classifier(cfg, store.official_items(), now)
    new_items = []
    batch = [it for r in results if r.ok for it in r.items]
    # official posts first, so mirrors and reactions found in the same run can be matched to them
    batch.sort(
        key=lambda it: (
            not classifier.is_official(it),
            it.kind == "comment",
            it.published_at or datetime.min.replace(tzinfo=UTC),
        )
    )
    recent_kept = store.kept_items_since(now.replace(year=now.year - 1))
    seen = set()
    for it in batch:
        if not is_web_url(it.url):
            continue  # never store links the page could not safely render (javascript:, data:, relative)
        it.item_id = sha1(it.canonical_url)
        if it.canonical_url in seen or store.has(it.canonical_url):
            continue
        seen.add(it.canonical_url)
        classifier.classify(it)
        dup_of = ""
        if it.status == "kept":
            dup = near_duplicate(it, recent_kept)
            if dup is not None:
                it.status, it.status_reason = "duplicate", f"тот же текст, что {dup.url}"
                dup_of = dup.item_id
                it.extra["duplicate_of"] = dup.item_id
        if store.insert_item(it, run_id, now, duplicate_of=dup_of):
            if it.status == "official":
                classifier.remember_official(it)
            if it.status in ("kept", "duplicate"):
                new_items.append(it)
            if it.status == "kept":
                recent_kept.append(it)
    store.commit()
    return new_items


def cluster(cfg: Config, store: Store, new_items: list, run_id: int, now: datetime) -> Clusterer:
    cl = Clusterer(cfg, store, run_id, now)
    order = sorted(
        new_items,
        key=lambda i: (
            i.kind == "comment",
            i.status == "duplicate",
            i.published_at or datetime.min.replace(tzinfo=UTC),
        ),
    )
    for it in order:
        cl.assign(it)
    store.commit()
    return cl


def _count_done(status: dict, summary: dict) -> None:
    status["done"] += 1
    model = summary.get("model") or "?"
    status["by_model"][model] = status["by_model"].get(model, 0) + 1


def _summarize_spare(
    cfg: Config, store: Store, client, official: dict, now: datetime, budget: int, status: dict
) -> str:
    """Quota left after new cards goes to today's topics that did not fit the limit earlier in the day."""
    _, start, end = day_bounds(now)
    rows = [r for r in store.cards_updated_between(start, end) if r["ai_status"] == "skipped"]
    items = {r["card_id"]: store.card_items(r["card_id"]) for r in rows}
    for row in prioritize(rows, lambda r: items[r["card_id"]])[:budget]:
        chosen = select_for_ai(items[row["card_id"]])
        if not chosen:
            continue
        try:
            summary = summarize_card(client, row["card_id"], chosen, official, cfg.ai.max_input_chars)
            store.save_summary(row["card_id"], summary, "done")
            _count_done(status, summary)
        except AIUnavailable as exc:
            store.save_summary(row["card_id"], None, "skipped", str(exc))
            log.warning("AI stopped: %s", exc)
            return str(exc)
        except AIBadAnswer as exc:
            store.save_summary(row["card_id"], None, "failed", str(exc))
            status["failed"] += 1
    return ""


def summarize(cfg: Config, store: Store, record: bool, now: datetime | None = None) -> dict:
    client = AIClient(cfg.ai, cfg.fixtures_dir, record=record)
    official = {o.item_id: o for o in store.official_items()}
    status = {
        "provider": cfg.ai.base_url.split("/")[2] if "//" in cfg.ai.base_url else cfg.ai.base_url,
        "model": cfg.ai.model,
        "mode": "replay" if cfg.ai.replay else "live",
        "ok": True,
        "error": "",
        "done": 0,
        "by_model": {},
        "failed": 0,
        "pending": 0,
    }
    pending = [(row, store.card_items(row["card_id"])) for row in store.pending_cards()]
    cached = dict(pending)
    pending = [(row, cached[row]) for row in prioritize([r for r, _ in pending], lambda r: cached[r])]
    budget = cfg.ai.max_cards_per_run
    stopped = ""
    for row, card_items in pending:
        if stopped:
            store.save_summary(row["card_id"], None, "pending", stopped)
            continue
        if budget <= 0:
            store.save_summary(row["card_id"], None, "skipped", "вне лимита пересказов на прогон")
            continue
        items = select_for_ai(card_items)
        if not items:
            continue
        budget -= 1
        try:
            summary = summarize_card(client, row["card_id"], items, official, cfg.ai.max_input_chars)
            store.save_summary(row["card_id"], summary, "done")
            _count_done(status, summary)
        except AIUnavailable as exc:
            stopped = str(exc)
            store.save_summary(row["card_id"], None, "pending", stopped)
            log.warning("AI stopped: %s", exc)
        except AIBadAnswer as exc:
            store.save_summary(row["card_id"], None, "failed", str(exc))
            status["failed"] += 1
    if now and budget > 0 and not stopped and cfg.ai.enabled and not cfg.ai.replay:
        stopped = _summarize_spare(cfg, store, client, official, now, budget, status)
    status["pending"] = sum(1 for r in store.pending_cards() if r["ai_status"] == "pending")
    if stopped:
        status.update(ok=False, error=stopped)
    elif not cfg.ai.enabled:
        status.update(ok=False, error="ключ ИИ не задан (AI_API_KEY)")
    return status


def run(cfg: Config, now: datetime | None = None, only: list[str] | None = None, render_site: bool = True) -> dict:
    now = now or datetime.now(UTC)
    store = Store(cfg.db_path)
    fetcher = Fetcher(cfg.fetch_mode, cfg.fixtures_dir)
    run_id = store.start_run(cfg.fetch_mode, now)
    try:
        results = collect(cfg, fetcher, store, now, only)
        new_items = ingest(cfg, store, results, run_id, now)
        cl = cluster(cfg, store, new_items, run_id, now)
        record_ai = cfg.fetch_mode == "record" or bool(os.environ.get("DIGEST_RECORD_AI"))
        ai_status = summarize(cfg, store, record=record_ai, now=now)
        sources = {
            r.name: {
                "ok": r.ok,
                "error": r.error,
                "note": r.note,
                "backend": r.backend,
                "found": len(r.items),
                "fresh_until": iso(r.fresh_until),
            }
            for r in results
        }
        store.finish_run(
            run_id,
            finished_at=iso(datetime.now(UTC)),
            sources=sources,
            ai=ai_status,
            new_items=len(new_items),
            new_cards=len(cl.created),
            updated_cards=len(cl.updated - cl.created),
        )
        summary = {
            "run_id": run_id,
            "new_items": len(new_items),
            "new_cards": len(cl.created),
            "updated_cards": len(cl.updated - cl.created),
            "sources": sources,
            "ai": ai_status,
            "excluded": store.status_counts(run_id),
        }
        issue = build_issue(cfg, store, now)
        if render_site:
            from .render import render_all

            render_all(cfg)
        summary["issue"] = issue["date"]
        log.info("run %s: %s", run_id, json.dumps({k: summary[k] for k in ("new_items", "new_cards")}))
        return summary
    finally:
        fetcher.close()
        store.close()


def resummarize(cfg: Config, now: datetime | None = None, render_site: bool = True) -> dict:
    """Only the AI step: finish cards left pending (quota ran out, provider was down) without collecting again."""
    now = now or datetime.now(UTC)
    store = Store(cfg.db_path)
    run_id = store.start_run(f"{cfg.fetch_mode}:summarize", now)
    try:
        ai_status = summarize(cfg, store, record=cfg.fetch_mode == "record", now=now)
        store.finish_run(run_id, finished_at=iso(datetime.now(UTC)), sources={}, ai=ai_status)
        issue = build_issue(cfg, store, now)
        if render_site:
            from .render import render_all

            render_all(cfg)
        return {"run_id": run_id, "ai": ai_status, "issue": issue["date"]}
    finally:
        store.close()

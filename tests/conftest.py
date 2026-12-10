"""Test helpers. Tests never touch the network: sources are replaced by functions returning Items, and the AI
provider by a fake HTTP endpoint that answers like an OpenAI-compatible API (or with 429 when the quota is gone)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from digest import pipeline
from digest.config import load_config
from digest.models import Item, SourceResult
from digest.textutil import canonical_url

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)


def make_item(
    source="reddit", kind="post", url="", title="", text="", author="someone", days_ago=1, thread_url="", **extra
) -> Item:
    platform = {
        "reddit": f"r/{extra.get('subreddit', 'ButcherHero_HooknChew')}",
        "youtube": "YouTube",
        "news": "GameSite",
        "steam": "Steam Community",
        "x": "X",
    }[source]
    it = Item(
        source=source,
        kind=kind,
        url=url,
        title=title,
        text=text,
        author=author,
        platform=platform,
        published_at=NOW - timedelta(days=days_ago),
        thread_url=thread_url,
        extra=dict(extra),
    )
    if source == "reddit":
        it.extra.setdefault("subreddit", "ButcherHero_HooknChew")
    it.canonical_url = canonical_url(url)
    return it


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_API_KEY", "test-key")
    monkeypatch.setenv("AI_BASE_URL", "https://ai.example/v1")
    monkeypatch.setenv("AI_MODEL", "test-model")
    monkeypatch.setenv("AI_MIN_INTERVAL", "0")
    for name in ("YOUTUBE_API_KEY", "REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET", "X_BEARER_TOKEN", "GROQ_API_KEY"):
        monkeypatch.delenv(name, raising=False)  # tests never reach real services, whatever the shell has
    return load_config(
        ROOT / "config.toml",
        data_dir=tmp_path / "data",
        site_dir=tmp_path / "site",
        fixtures_dir=tmp_path / "fixtures",
        fetch_mode="live",
    )


class Sources:
    """Replaces the real adapters: `sources.set("reddit", [items])` or `sources.fail("news", "HTTP 503")`."""

    def __init__(self):
        self.results: dict[str, SourceResult] = {}

    def set(self, name: str, items: list[Item]) -> None:
        self.results[name] = SourceResult(name, True, items, backend="test")

    def fail(self, name: str, error: str) -> None:
        self.results[name] = SourceResult(name, False, error=error)

    def table(self):
        def make(name):
            def fetch(ctx):
                res = self.results[name]
                # adapters return fresh objects every run
                items = [Item(**{k: getattr(i, k) for k in i.__dataclass_fields__}) for i in res.items]
                for i in items:
                    i.extra = dict(i.extra)
                return SourceResult(res.name, res.ok, items, res.error, res.note, res.backend, res.fresh_until)

            return fetch

        return {name: make(name) for name in self.results}


@pytest.fixture
def sources(monkeypatch):
    s = Sources()
    for name in ("reddit", "youtube", "news", "steam", "x"):
        s.set(name, [])
    monkeypatch.setattr(pipeline, "all_sources", s.table)
    return s


class FakeAI:
    """OpenAI-compatible endpoint. mode: 'ok' | 'quota' | 'badkey' | 'badkey_list' | 'down' (503) | 'timeout';
    `per_model` sets the mode of one model, the rest follow `mode`."""

    def __init__(self):
        self.mode = "ok"
        self.per_model: dict[str, str] = {}
        self.calls = 0
        self.models: list[str] = []  # model of every request, in order

    def post(self, url, json=None, timeout=None, headers=None):  # noqa: A002 - mirrors httpx.post
        self.calls += 1
        self.models.append(json["model"])
        request = httpx.Request("POST", url)
        mode = self.per_model.get(json["model"], self.mode)
        if mode == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        if mode == "down":  # what Gemini Free answers under load
            body = [
                {
                    "error": {
                        "code": 503,
                        "message": "This model is currently experiencing high demand.",
                        "status": "UNAVAILABLE",
                    }
                }
            ]
            return httpx.Response(503, json=body, request=request)
        if mode == "quota":
            return httpx.Response(
                429, json={"error": {"status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded"}}, request=request
            )
        if mode == "badkey_list":  # what Gemini's OpenAI endpoint answers to a wrong key since late 2026
            body = [{"error": {"code": 400, "message": "Please pass a valid API key", "status": "INVALID_ARGUMENT"}}]
            return httpx.Response(400, json=body, request=request)
        if mode == "badkey":  # what Gemini answered to a wrong key earlier
            body = {
                "error": {
                    "code": 400,
                    "message": "API key not valid. Please pass a valid API key.",
                    "status": "INVALID_ARGUMENT",
                    "details": [{"reason": "API_KEY_INVALID"}],
                }
            }
            return httpx.Response(400, json=body, request=request)
        prompt = json["messages"][1]["content"]
        first_title = next(
            (line[len("Заголовок: ") :] for line in prompt.splitlines() if line.startswith("Заголовок: ")), "тема"
        )
        answer = {
            "headline": f"Тема: {first_title[:60]}",
            "type": "обсуждение",
            "summary": "Игроки обсуждают тему; пересказ для теста.",
            "debate": None,
            "facts": [{"text": "факт", "refs": [1]}],
            "opinions": [],
            "bugs": [],
            "added_by_author": None,
            "key_refs": [1],
        }
        content = __import__("json").dumps(answer, ensure_ascii=False)
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]}, request=request)


@pytest.fixture
def fake_ai(monkeypatch):
    ai = FakeAI()
    monkeypatch.setattr("digest.ai.httpx.post", ai.post)
    monkeypatch.setattr("digest.ai.time.sleep", lambda s: None)
    return ai


def run(cfg, now=NOW):
    return pipeline.run(cfg, now=now)


def read_issue(cfg, date="2026-12-10") -> dict:
    return json.loads((cfg.data_dir / "issues" / f"{date}.json").read_text("utf-8"))


def count(cfg, table: str) -> int:
    import sqlite3

    with sqlite3.connect(cfg.db_path) as db:
        return db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

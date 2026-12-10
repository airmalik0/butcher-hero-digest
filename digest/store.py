"""SQLite state: every publication ever seen (dedup key = canonical URL), topic cards, and run log."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from .models import Item

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    item_id TEXT PRIMARY KEY,
    canonical_url TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL,
    kind TEXT NOT NULL,
    url TEXT NOT NULL,
    title TEXT, text TEXT, author TEXT, platform TEXT,
    published_at TEXT,
    thread_url TEXT, thread_published_at TEXT,
    only_title INTEGER DEFAULT 0,
    links TEXT, extra TEXT,
    status TEXT NOT NULL,
    status_reason TEXT,
    reacts_to TEXT,
    is_thread_update INTEGER DEFAULT 0,
    duplicate_of TEXT,
    card_id TEXT,
    first_seen_run INTEGER,
    first_seen_at TEXT
);
CREATE INDEX IF NOT EXISTS items_card ON items(card_id);
CREATE INDEX IF NOT EXISTS items_status ON items(status);
CREATE TABLE IF NOT EXISTS cards (
    card_id TEXT PRIMARY KEY,
    title TEXT,
    keywords TEXT,
    thread_url TEXT,
    created_run INTEGER, updated_run INTEGER,
    created_at TEXT, updated_at TEXT,
    ai_status TEXT DEFAULT 'pending',
    ai_error TEXT,
    summary TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT, finished_at TEXT,
    mode TEXT,
    sources TEXT,
    ai TEXT,
    new_items INTEGER DEFAULT 0,
    new_cards INTEGER DEFAULT 0,
    updated_cards INTEGER DEFAULT 0
);
"""


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat(timespec="seconds") if dt else None


def parse_dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


class Store:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.commit()
        self.db.close()

    # -- runs -----------------------------------------------------------------------------------------------
    def start_run(self, mode: str, now: datetime) -> int:
        cur = self.db.execute("INSERT INTO runs(started_at, mode) VALUES (?, ?)", (iso(now), mode))
        self.db.commit()
        return cur.lastrowid

    def finish_run(self, run_id: int, **fields) -> None:
        fields = {k: json.dumps(v, ensure_ascii=False) if isinstance(v, dict | list) else v for k, v in fields.items()}
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.db.execute(f"UPDATE runs SET {cols} WHERE run_id = ?", (*fields.values(), run_id))
        self.db.commit()

    def runs_between(self, start: str, end: str) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM runs WHERE started_at >= ? AND started_at < ? AND finished_at IS NOT NULL ORDER BY run_id",
            (start, end),
        ).fetchall()

    def has_runs_before(self, start: str) -> bool:
        row = self.db.execute(
            "SELECT 1 FROM runs WHERE started_at < ? AND finished_at IS NOT NULL LIMIT 1", (start,)
        ).fetchone()
        return row is not None

    # -- items ----------------------------------------------------------------------------------------------
    def known_urls(self) -> set[str]:
        return {r[0] for r in self.db.execute("SELECT canonical_url FROM items")}

    def has(self, canonical: str) -> bool:
        return self.db.execute("SELECT 1 FROM items WHERE canonical_url = ?", (canonical,)).fetchone() is not None

    def insert_item(self, it: Item, run_id: int, now: datetime, duplicate_of: str = "") -> bool:
        cur = self.db.execute(
            """INSERT OR IGNORE INTO items(item_id, canonical_url, source, kind, url, title, text, author, platform,
               published_at, thread_url, thread_published_at, only_title, links, extra, status, status_reason,
               reacts_to, is_thread_update, duplicate_of, card_id, first_seen_run, first_seen_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                it.item_id,
                it.canonical_url,
                it.source,
                it.kind,
                it.url,
                it.title,
                it.text,
                it.author,
                it.platform,
                iso(it.published_at),
                it.thread_url,
                iso(it.thread_published_at),
                int(it.only_title),
                json.dumps(it.links),
                json.dumps(it.extra, ensure_ascii=False, default=str),
                it.status,
                it.status_reason,
                it.reacts_to,
                int(it.is_thread_update),
                duplicate_of,
                None,
                run_id,
                iso(now),
            ),
        )
        return cur.rowcount == 1

    def set_item_card(self, item_id: str, card_id: str) -> None:
        self.db.execute("UPDATE items SET card_id = ? WHERE item_id = ?", (card_id, item_id))

    def items_where(self, where: str, params: tuple = ()) -> list[Item]:
        return [row_to_item(r) for r in self.db.execute(f"SELECT * FROM items WHERE {where}", params)]

    def official_items(self) -> list[Item]:
        return self.items_where("status = 'official'")

    def kept_items_since(self, since: datetime) -> list[Item]:
        return self.items_where("status = 'kept' AND first_seen_at >= ?", (iso(since),))

    def card_items(self, card_id: str) -> list[Item]:
        return self.items_where("card_id = ? ORDER BY published_at", (card_id,))

    def item_by_id(self, item_id: str) -> Item | None:
        found = self.items_where("item_id = ?", (item_id,))
        return found[0] if found else None

    def status_counts(self, run_id: int) -> dict[str, int]:
        rows = self.db.execute(
            "SELECT status, COUNT(*) FROM items WHERE first_seen_run = ? GROUP BY status", (run_id,)
        ).fetchall()
        return {r[0]: r[1] for r in rows}

    # -- cards ----------------------------------------------------------------------------------------------
    def card_for_thread(self, thread_canonical: str) -> str | None:
        row = self.db.execute("SELECT card_id FROM cards WHERE thread_url = ?", (thread_canonical,)).fetchone()
        if row:
            return row[0]
        row = self.db.execute(
            "SELECT card_id FROM items WHERE canonical_url = ? AND card_id IS NOT NULL", (thread_canonical,)
        ).fetchone()
        return row[0] if row else None

    def create_card(
        self, card_id: str, title: str, keywords: set[str], thread_url: str, run_id: int, now: datetime
    ) -> None:
        self.db.execute(
            """INSERT INTO cards(card_id, title, keywords, thread_url, created_run, updated_run, created_at,
               updated_at, ai_status) VALUES (?,?,?,?,?,?,?,?, 'pending')""",
            (card_id, title, json.dumps(sorted(keywords)), thread_url, run_id, run_id, iso(now), iso(now)),
        )

    def touch_card(self, card_id: str, run_id: int, now: datetime, keywords: set[str] | None = None) -> None:
        self.db.execute(
            "UPDATE cards SET updated_run = ?, updated_at = ?, ai_status = 'pending' WHERE card_id = ?",
            (run_id, iso(now), card_id),
        )
        if keywords is not None:
            self.db.execute("UPDATE cards SET keywords = ? WHERE card_id = ?", (json.dumps(sorted(keywords)), card_id))

    def recent_cards(self, since: datetime) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM cards WHERE updated_at >= ?", (iso(since),)).fetchall()

    def pending_cards(self) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM cards WHERE ai_status IN ('pending', 'failed') ORDER BY updated_at DESC"
        ).fetchall()

    def save_summary(self, card_id: str, summary: dict | None, status: str, error: str = "") -> None:
        self.db.execute(
            "UPDATE cards SET summary = COALESCE(?, summary), ai_status = ?, ai_error = ? WHERE card_id = ?",
            (json.dumps(summary, ensure_ascii=False) if summary is not None else None, status, error, card_id),
        )
        self.db.commit()

    def cards_updated_between(self, start: str, end: str) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM cards WHERE updated_at >= ? AND updated_at < ? ORDER BY updated_at DESC", (start, end)
        ).fetchall()

    def commit(self) -> None:
        self.db.commit()


def row_to_item(r: sqlite3.Row) -> Item:
    it = Item(
        source=r["source"],
        kind=r["kind"],
        url=r["url"],
        title=r["title"] or "",
        text=r["text"] or "",
        author=r["author"] or "",
        platform=r["platform"] or "",
        published_at=parse_dt(r["published_at"]),
        thread_url=r["thread_url"] or "",
        thread_published_at=parse_dt(r["thread_published_at"]),
        only_title=bool(r["only_title"]),
        links=json.loads(r["links"] or "[]"),
        extra=json.loads(r["extra"] or "{}"),
    )
    it.canonical_url = r["canonical_url"]
    it.item_id = r["item_id"]
    it.status = r["status"]
    it.status_reason = r["status_reason"] or ""
    it.reacts_to = r["reacts_to"] or ""
    it.is_thread_update = bool(r["is_thread_update"])
    it.extra["card_id"] = r["card_id"]
    it.extra["duplicate_of"] = r["duplicate_of"] or ""
    it.extra["first_seen_at"] = r["first_seen_at"]
    return it

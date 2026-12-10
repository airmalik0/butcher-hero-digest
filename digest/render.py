"""Static site from data/issues/*.json: index (latest issue), one page per issue, archive."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

from jinja2 import Environment, PackageLoader, select_autoescape

from .config import Config
from .textutil import safe_url

MONTHS = [
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
]
STATUS_LABELS = {
    "official": "каналы студии",
    "mirror": "перепосты студии",
    "homonym": "омонимы и не про игру",
    "duplicate": "дубли",
    "stale": "старше окна поиска",
}


def human_date(value: str | None) -> str:
    if not value:
        return ""
    d = date.fromisoformat(value[:10])
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _env() -> Environment:
    env = Environment(loader=PackageLoader("digest", "templates"), autoescape=select_autoescape(["j2", "html"]))
    env.filters["plural"] = plural
    env.filters["safe_url"] = safe_url
    return env


def load_issues(data_dir: Path) -> list[dict]:
    issues = []
    for path in sorted((data_dir / "issues").glob("*.json"), reverse=True):
        issues.append(json.loads(path.read_text("utf-8")))
    return issues


def _prepare(issue: dict) -> dict:
    issue["date_human"] = human_date(issue["date"])
    issue["new_cards"] = sum(1 for c in issue["cards"] if not c["is_update"])
    issue["updated_cards"] = sum(1 for c in issue["cards"] if c["is_update"])
    issue["delayed"] = [{**d, "fresh_human": human_date(d["fresh_until"][:10])} for d in issue.get("delayed") or []]
    since = issue.get("accumulated_since")
    issue["accumulated_human"] = human_date(since) if since else ""
    for c in issue["cards"]:
        first, last = c.get("first_date"), c.get("last_date")
        c["date_human"] = (
            human_date(last) if first == last or not first else f"{human_date(first)} — {human_date(last)}"
        )
    return issue


def render_issue_html(issue: dict, root: str = "") -> str:
    tpl = _env().get_template("issue.html.j2")
    return tpl.render(
        issue=_prepare(dict(issue)), root=root, status_labels=STATUS_LABELS, generated=_stamp(issue.get("generated_at"))
    )


def _stamp(value: str | None) -> str:
    if not value:
        return ""
    dt = datetime.fromisoformat(value).astimezone(UTC)
    return f"{human_date(dt.date().isoformat())}, {dt:%H:%M} UTC"


def render_all(cfg: Config) -> Path:
    site = cfg.site_dir
    (site / "issues").mkdir(parents=True, exist_ok=True)
    issues = load_issues(cfg.data_dir)
    for issue in issues:
        (site / "issues" / f"{issue['date']}.html").write_text(render_issue_html(issue, root="../"), "utf-8")
    if issues:
        (site / "index.html").write_text(render_issue_html(issues[0], root=""), "utf-8")
    else:
        (site / "index.html").write_text("<!doctype html><meta charset=utf-8><p>Выпусков пока нет.</p>", "utf-8")
    rows = [
        {
            "date": i["date"],
            "date_human": human_date(i["date"]),
            "cards": len(i["cards"]),
            "no_news": i.get("no_news"),
            "unverified": [u["title"] for u in i.get("unverified", [])],
            "ai_ok": (i.get("ai") or {}).get("ok", True),
        }
        for i in issues
    ]
    archive = (
        _env()
        .get_template("archive.html.j2")
        .render(issues=rows, root="", generated=_stamp(issues[0]["generated_at"]) if issues else "")
    )
    (site / "archive.html").write_text(archive, "utf-8")
    (site / ".nojekyll").write_text("", "utf-8")
    return site

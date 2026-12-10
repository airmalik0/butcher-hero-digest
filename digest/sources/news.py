"""Game sites and blogs: Google News RSS and Bing News RSS search, plus the article page text when reachable."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus

from ..fetcher import BROWSER_UA, FetchError
from ..models import Item, SourceResult
from ..textutil import canonical_url, clip, domain_of, strip_html, unwrap_redirect
from . import SourceContext

FEEDS = {
    "google": "https://news.google.com/rss/search?q={q}&hl={hl}&gl={gl}&ceid={gl}:{lang}",
    "bing": "https://www.bing.com/news/search?q={q}&format=rss&setlang={lang}",
}
LOCALES = [("en-US", "US", "en"), ("ru", "RU", "ru")]


def _date(text: str | None):
    try:
        return parsedate_to_datetime(text) if text else None
    except (TypeError, ValueError):
        return None


def _sanitize(body: str) -> str:
    """Bing's RSS sometimes carries raw '&' and control characters that a strict XML parser rejects."""
    body = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", body)
    return re.sub(r"&(?!#?\w+;)", "&amp;", body)


def _parse_rss(body: str, engine: str) -> list[Item]:
    root = ET.fromstring(_sanitize(body))
    items = []
    for node in root.iter("item"):
        title = (node.findtext("title") or "").strip()
        link = (node.findtext("link") or "").strip()
        source_name = ""
        src = node.find("source")
        if src is not None and src.text:
            source_name = src.text.strip()
        if engine == "google" and " - " in title and source_name and title.endswith(source_name):
            title = title[: -len(source_name) - 3].strip()
        if engine == "bing":
            link = unwrap_redirect(link)
            for child in node:
                if child.tag.endswith("}Source"):
                    source_name = (child.text or "").strip()
        description = strip_html(node.findtext("description") or "")
        if engine == "google" or description.strip() == title:
            description = ""  # Google News descriptions repeat the headline only
        items.append(
            Item(
                source="news",
                kind="article",
                url=link,
                title=title,
                text=description,
                author=source_name,
                platform=source_name or domain_of(link),
                published_at=_date(node.findtext("pubDate")),
                only_title=True,
                extra={"engine": engine, "snippet": description},
            )
        )
    return items


def _article_text(html_text: str) -> str:
    body = re.search(r"(?is)<article[^>]*>(.*?)</article>", html_text)
    scope = body.group(1) if body else html_text
    paras = [strip_html(p) for p in re.findall(r"(?is)<p[^>]*>(.*?)</p>", scope)]
    paras = [p for p in paras if len(p) > 60 and "cookie" not in p.lower()]
    return "\n".join(paras)


def fetch(ctx: SourceContext) -> SourceResult:
    conf = ctx.cfg.source("news")
    found: dict[str, Item] = {}
    errors, attempts = [], 0
    for q in conf.get("queries", []):
        for engine, template in FEEDS.items():
            locales = LOCALES if engine == "google" else LOCALES[:1]
            for hl, gl, lang in locales:
                attempts += 1
                url = template.format(q=quote_plus(q), hl=hl, gl=gl, lang=lang)
                try:
                    body = ctx.fetcher.get("news", url, headers={"User-Agent": BROWSER_UA}).text
                    for it in _parse_rss(body, engine):
                        it.canonical_url = canonical_url(it.url)
                        found.setdefault(it.canonical_url, it)
                except (FetchError, ET.ParseError) as exc:
                    errors.append(f"{engine} «{q}»: {exc}")
    if attempts and len(errors) == attempts:
        return SourceResult("news", False, error="; ".join(errors[:3]))

    if conf.get("fetch_articles", True):
        for it in found.values():
            if it.canonical_url in ctx.known_urls or "news.google.com" in it.url:
                continue  # Google News links are opaque redirects: only the headline is available
            try:
                page = ctx.fetcher.get("articles", it.url, headers={"User-Agent": BROWSER_UA}, retries=0).text
                text = _article_text(page)
            except FetchError:
                text = ""
            if len(text) > 200:
                it.text = clip(text, 12000)
                it.only_title = False
            elif it.extra.get("snippet"):
                it.text = it.extra["snippet"]
                it.only_title = False
                it.extra["snippet_only"] = True
    return SourceResult("news", True, list(found.values()), note="; ".join(errors[:3]), backend="google+bing rss")

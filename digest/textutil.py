"""URL canonicalisation and fuzzy text comparison used by dedup, clustering and the official filter."""

from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from urllib.parse import parse_qs, parse_qsl, unquote, urlencode, urlsplit, urlunsplit

TRACKING_PARAMS = {"fbclid", "gclid", "igshid", "si", "feature", "ref", "ref_src", "ref_url", "s", "t", "share_id"}
STOPWORDS = set(
    [
        "a",
        "an",
        "the",
        "and",
        "or",
        "of",
        "to",
        "in",
        "on",
        "for",
        "with",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "it",
        "this",
        "that",
        "these",
        "those",
        "i",
        "you",
        "he",
        "she",
        "we",
        "they",
        "my",
        "your",
        "our",
        "their",
        "me",
        "him",
        "her",
        "us",
        "them",
        "at",
        "by",
        "from",
        "as",
        "but",
        "not",
        "no",
        "so",
        "if",
        "then",
        "than",
        "too",
        "very",
        "can",
        "could",
        "would",
        "should",
        "will",
        "just",
        "about",
        "into",
        "over",
        "after",
        "before",
        "up",
        "down",
        "out",
        "how",
        "what",
        "why",
        "when",
        "where",
        "which",
        "who",
        "whom",
        "all",
        "any",
        "some",
        "more",
        "most",
        "new",
        "get",
        "got",
        "have",
        "has",
        "had",
        "do",
        "does",
        "did",
        "im",
        "its",
        "it's",
        "don't",
        "dont",
        "also",
        "there",
        "here",
        "one",
        "two",
        "и",
        "в",
        "на",
        "не",
        "что",
        "с",
        "по",
        "как",
        "это",
        "а",
        "но",
        "к",
        "у",
        "же",
        "за",
        "из",
        "о",
        "от",
        "для",
        "ты",
        "мы",
        "вы",
        "он",
        "она",
        "они",
        "я",
        "так",
        "то",
        "бы",
        "ли",
        "все",
        "же",
        "или",
    ]
)


def sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def strip_html(text: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text or "")
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def unwrap_redirect(url: str) -> str:
    """Bing/Google/Reddit-out redirect links carry the real URL in a query parameter."""
    parts = urlsplit(url)
    host = parts.netloc.lower()
    qs = parse_qs(parts.query)
    if ("bing.com" in host and "apiclick" in parts.path) or (host.endswith("google.com") and parts.path == "/url"):
        for key in ("url", "q"):
            if qs.get(key):
                return unquote(qs[key][0])
    return url


def canonical_url(url: str) -> str:
    """One publication = one canonical URL, whatever tracking or mirror form the link came in."""
    url = unwrap_redirect((url or "").strip())
    parts = urlsplit(url)
    scheme = "https"
    host = parts.netloc.lower().removeprefix("www.").removeprefix("m.").removeprefix("old.")
    path = re.sub(r"/+$", "", parts.path) or "/"
    query = [(k, v) for k, v in parse_qsl(parts.query) if k.lower() not in TRACKING_PARAMS and not k.startswith("utm_")]

    if host in {"youtu.be"}:
        return f"https://youtube.com/watch?v={path.strip('/')}"
    if host.endswith("youtube.com"):
        if path.startswith("/shorts/") or path.startswith("/live/"):
            return f"https://youtube.com/watch?v={path.split('/')[2]}"
        if path == "/watch":
            vid = dict(query).get("v", "")
            return f"https://youtube.com/watch?v={vid}"
    if host in {"twitter.com", "x.com", "mobile.twitter.com", "fxtwitter.com", "vxtwitter.com", "nitter.net"}:
        m = re.match(r"/([^/]+)/status(?:es)?/(\d+)", path)
        if m:
            return f"https://x.com/{m.group(1).lower()}/status/{m.group(2)}"
        host = "x.com"
    if host.endswith("reddit.com") or host == "redd.it":
        m = re.match(r"(?:/r/[^/]+)?/comments/([a-z0-9]+)(?:/[^/]*)?(?:/([a-z0-9]+))?", path)
        if m:
            post_id, comment_id = m.group(1), m.group(2)
            if comment_id:
                return f"https://reddit.com/comments/{post_id}/_/{comment_id}"
            return f"https://reddit.com/comments/{post_id}"
        if host == "redd.it":
            return f"https://reddit.com/comments/{path.strip('/')}"
        host = "reddit.com"
    if host == "steamcommunity.com":
        query = []
    return urlunsplit((scheme, host, path, urlencode(sorted(query)), ""))


def is_web_url(url: str) -> bool:
    """Only absolute http(s) links may reach the page: no javascript:, data:, relative or protocol-less links."""
    try:
        parts = urlsplit((url or "").strip())
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and bool(parts.netloc)


def safe_url(url: str) -> str:
    return url.strip() if is_web_url(url) else "#"


def domain_of(url: str) -> str:
    return urlsplit(unwrap_redirect(url)).netloc.lower().removeprefix("www.")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = text.replace("’", "'").replace("‘", "'").replace("`", "'")
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"[^\w'\s]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def phrase_in(phrase: str, text_norm: str) -> bool:
    """Phrase match tolerant to apostrophes and spacing: "hook'n'chew" ~ "hook n chew" ~ "hookn chew"."""
    p = normalize(phrase)
    if not p:
        return False
    loose = re.sub(r"[' ]+", "", p)
    return p in text_norm or loose in re.sub(r"[' ]+", "", text_norm)


def tokens(text: str) -> list[str]:
    return [t for t in normalize(text).replace("'", " ").split() if len(t) > 2 and t not in STOPWORDS]


def keywords(text: str, drop: set[str] | None = None) -> set[str]:
    drop = drop or set()
    return {t for t in tokens(text) if t not in drop and not t.isdigit()}


def shingles(text: str, size: int = 3) -> set[str]:
    words = normalize(text).split()
    if len(words) < size:
        return {" ".join(words)} if words else set()
    return {" ".join(words[i : i + size]) for i in range(len(words) - size + 1)}


def jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def containment(a: set, b: set) -> float:
    """Share of a's elements that are also in b."""
    if not a:
        return 0.0
    return len(a & b) / len(a)


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?…])\s+|\n+", text or "")
    return [p.strip() for p in parts if len(p.strip()) > 3]


def new_material(text: str, reference: str) -> list[str]:
    """Sentences of `text` that are not (nearly) present in `reference`: what the author added."""
    ref = shingles(reference)
    added = []
    for sent in sentences(text):
        sh = shingles(sent)
        if sh and containment(sh, ref) < 0.5:
            added.append(sent)
    return added


def extract_links(text: str) -> list[str]:
    return list(dict.fromkeys(re.findall(r"https?://[^\s)\]>\"']+", text or "")))


def clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"

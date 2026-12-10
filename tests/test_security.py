"""Links come from third-party pages: they must not reach internal addresses or inject script into the page."""

from __future__ import annotations

import dataclasses

import httpx
import pytest
from conftest import make_item, read_issue, run

from digest import fetcher as fetcher_mod
from digest.fetcher import Fetcher, FetchError, check_public_url
from digest.render import render_issue_html
from digest.textutil import safe_url


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/admin",
        "http://localhost:8000/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[64:ff9b::7f00:1]/",
        "http://[::7f00:1]/",
        "http://[::ffff:169.254.169.254]/",
        "http://100.64.0.1/",
        "file:///etc/passwd",
        "ftp://example.com/x",
        "javascript:alert(1)",
    ],
)
def test_untrusted_fetch_rejects_internal_and_non_http_urls(url):
    with pytest.raises(FetchError):
        check_public_url(url)


@pytest.mark.parametrize(
    "addr", ["::ffff:127.0.0.1", "64:ff9b::7f00:1", "2002:7f00:1::1", "::ffff:10.0.0.1", "::7f00:1"]
)
def test_ipv6_wrapped_private_ipv4_is_rejected(monkeypatch, addr):
    monkeypatch.setattr(fetcher_mod, "resolve_host", lambda host, port: [addr])
    with pytest.raises(FetchError, match="non-public"):
        check_public_url("https://innocent.example.com/")


def test_public_addresses_pass(monkeypatch):
    monkeypatch.setattr(fetcher_mod, "resolve_host", lambda host, port: ["93.184.215.14", "2606:2800:21f:cb07::1"])
    assert check_public_url("https://news.example.com/a").host == "news.example.com"


def _public_dns(monkeypatch):
    def fake_resolve(host, port):
        return ["127.0.0.1"] if host in ("localhost", "127.0.0.1") else ["93.184.215.14"]

    monkeypatch.setattr(fetcher_mod, "resolve_host", fake_resolve)


def test_redirect_to_internal_address_is_refused(monkeypatch):
    _public_dns(monkeypatch)
    hops = []

    def handler(request: httpx.Request) -> httpx.Response:
        hops.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://127.0.0.1:8080/secret"})

    f = Fetcher("live", transport=httpx.MockTransport(handler))
    with pytest.raises(FetchError, match="non-public"):
        f.get_untrusted("articles", "https://news.example.com/article")
    assert hops == ["https://news.example.com/article"]  # the internal hop was never requested


def test_untrusted_response_is_size_capped(monkeypatch):
    _public_dns(monkeypatch)
    big = b"<p>" + b"a" * 5_000_000 + b"</p>"
    f = Fetcher("live", transport=httpx.MockTransport(lambda r: httpx.Response(200, content=big)))
    resp = f.get_untrusted("articles", "https://news.example.com/huge", max_bytes=1_000_000)
    assert len(resp.text) <= 1_000_000


def test_page_links_allow_only_http_and_https():
    assert safe_url("javascript:alert(document.cookie)") == "#"
    assert safe_url(" JaVaScRiPt:alert(1)") == "#"
    assert safe_url("data:text/html,<script>alert(1)</script>") == "#"
    assert safe_url("//evil.example/x") == "#"
    assert safe_url("https://www.reddit.com/r/x/comments/1/") == "https://www.reddit.com/r/x/comments/1/"

    issue = {
        "date": "2026-12-10",
        "generated_at": "2026-12-10T06:00:00+00:00",
        "mode": "live",
        "sources": {},
        "unverified": [],
        "ai": {"ok": True},
        "no_news": False,
        "excluded": {},
        "cards": [
            {
                "card_id": "c1",
                "headline": "h",
                "type": "обсуждение",
                "summary": "s",
                "debate": None,
                "facts": [],
                "opinions": [],
                "bugs": [],
                "added_by_author": "a",
                "key_refs": [],
                "ai_status": "done",
                "ai_error": "",
                "stale_summary": False,
                "is_update": False,
                "only_title": False,
                "platforms": ["X"],
                "first_date": "2026-12-10",
                "last_date": "2026-12-10",
                "new_items": 1,
                "thread_updates": 0,
                "reacts_to": {"url": "javascript:alert(2)", "title": "studio"},
                "items": [
                    {
                        "n": 1,
                        "kind": "post",
                        "kind_label": "пост",
                        "source": "x",
                        "platform": "X",
                        "author": "a",
                        "date": "2026-12-10",
                        "url": "javascript:alert(1)",
                        "title": "t",
                        "excerpt": "e",
                        "only_title": False,
                        "is_thread_update": False,
                        "new_today": True,
                        "duplicate": False,
                        "reacts_to": None,
                        "added_by_author": [],
                    }
                ],
            }
        ],
    }
    html = render_issue_html(issue)
    assert "javascript:" not in html.lower()
    assert 'href="#"' in html


def test_items_with_script_links_are_not_stored(cfg, sources, fake_ai):
    sources.set("news", [make_item("news", "article", "javascript:alert(1)", title="Butcher Hero codes", author="Bad")])
    run(cfg)
    assert read_issue(cfg)["cards"] == []


def test_provider_error_body_is_not_copied_to_the_page():
    from digest.ai import error_label

    request = httpx.Request("POST", "https://ai.example/v1/chat/completions")
    quota = httpx.Response(429, json={"error": {"code": 429, "status": "RESOURCE_EXHAUSTED"}}, request=request)
    assert error_label(quota) == " (RESOURCE_EXHAUSTED)"
    echo = httpx.Response(400, json={"error": {"code": "bad_request", "message": "echo"}}, request=request)
    assert error_label(echo) == " (ошибка провайдера)"
    assert error_label(httpx.Response(502, text="<html>gateway</html>", request=request)) == ""


def test_key_echoed_by_the_provider_never_reaches_the_error_text(cfg, monkeypatch):
    """A gateway that puts the key itself into every error field: the key must not reach the page or the state."""
    from digest import ai
    from digest.ai import AIBadAnswer, AIClient

    key = "AIzaSyD-" + "x" * 31  # 39 characters, the shape of a Gemini key; not a real one
    monkeypatch.setenv("AI_API_KEY", key)
    body = {"error": {"status": key, "code": key, "type": key, "message": key}}
    monkeypatch.setattr(
        ai.httpx, "post", lambda *a, **kw: httpx.Response(418, json=body, request=httpx.Request("POST", "https://x"))
    )
    settings = dataclasses.replace(cfg.ai, api_key=key, min_interval_seconds=0, replay=False)
    client = AIClient(settings, cfg.fixtures_dir)
    with pytest.raises(AIBadAnswer) as exc:
        client.complete_json("system", "user", "k")
    assert key not in str(exc.value) and "x" * 31 not in str(exc.value)

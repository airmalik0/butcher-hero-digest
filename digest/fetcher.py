"""All network access goes through Fetcher, so a run can be recorded once and replayed without network.

Modes:
  live    - real requests;
  record  - real requests, every response is also saved to the fixtures directory;
  replay  - responses come only from the fixtures directory (demo mode, tests); a missing fixture is a source failure.
"""

from __future__ import annotations

import ipaddress
import json
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from .textutil import sha1

USER_AGENT = "butcher-hero-digest/0.1 (+https://github.com/airmalik0/butcher-hero-digest)"
BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)


MAX_UNTRUSTED_BYTES = 2_000_000
MAX_REDIRECTS = 5


class FetchError(Exception):
    """A source could not be reached or answered with an error."""


def resolve_host(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


NAT64 = ipaddress.ip_network("64:ff9b::/96")


def embedded_ipv4(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """IPv4 address hidden inside an IPv6 one (mapped, 6to4, Teredo client, NAT64)."""
    if ip.version != 6:
        return None
    if ip.ipv4_mapped:
        return ip.ipv4_mapped
    if ip.sixtofour:
        return ip.sixtofour
    if ip.teredo:
        return ip.teredo[1]
    if ip in NAT64:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


IPV4_COMPATIBLE = ipaddress.ip_network("::/8")


def _blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        not ip.is_global
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Allowlist: only globally routable addresses, including any IPv4 embedded in an IPv6 address."""
    if ip.version == 6 and ip in IPV4_COMPATIBLE:
        return False  # ::/8 holds IPv4-compatible (::7f00:1) and other legacy forms: never fetch from it
    if _blocked(ip):
        return False
    inner = embedded_ipv4(ip)
    return inner is None or not _blocked(inner)


def check_public_url(url: str) -> httpx.URL:
    """Links taken from third-party pages may point anywhere: allow only http(s) to public addresses."""
    try:
        parsed = httpx.URL(url)
    except (httpx.InvalidURL, TypeError) as exc:
        raise FetchError(f"bad url: {url[:80]}") from exc
    if parsed.scheme not in ("http", "https") or not parsed.host:
        raise FetchError(f"blocked url scheme: {url[:80]}")
    try:
        addresses = resolve_host(parsed.host, parsed.port or (443 if parsed.scheme == "https" else 80))
    except (socket.gaierror, UnicodeError) as exc:
        raise FetchError(f"cannot resolve {parsed.host}") from exc
    for addr in addresses:
        ip = ipaddress.ip_address(addr.split("%")[0])
        if not is_public_ip(ip):
            raise FetchError(f"blocked non-public address {ip} for {parsed.host}")
    return parsed


@dataclass
class Response:
    url: str
    status: int
    text: str
    headers: dict

    def json(self) -> Any:
        return json.loads(self.text)


class Fetcher:
    def __init__(
        self,
        mode: str = "live",
        fixtures_dir: Path | str = "fixtures",
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ):
        if mode not in {"live", "record", "replay"}:
            raise ValueError(f"unknown fetch mode {mode}")
        self.mode = mode
        self.fixtures_dir = Path(fixtures_dir)
        self.timeout = timeout
        self.transport = transport
        self._client: httpx.Client | None = None
        self._untrusted: httpx.Client | None = None

    # -- fixtures -------------------------------------------------------------------------------------------
    def _fixture_path(self, namespace: str, key: str) -> Path:
        return self.fixtures_dir / namespace / f"{sha1(key)[:16]}.json"

    def _load(self, namespace: str, key: str) -> dict:
        path = self._fixture_path(namespace, key)
        if not path.exists():
            raise FetchError(f"no saved response for {key}")
        return json.loads(path.read_text("utf-8"))

    def _save(self, namespace: str, key: str, payload: dict) -> None:
        path = self._fixture_path(namespace, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"key": key, "captured_at": datetime.now(UTC).isoformat(timespec="seconds"), **payload}
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), "utf-8")

    # -- http -----------------------------------------------------------------------------------------------
    @property
    def client(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=self.timeout, follow_redirects=True, transport=self.transport)
        return self._client

    @property
    def untrusted_client(self) -> httpx.Client:
        """For links from third-party data: no redirects followed automatically, no proxy/netrc from the env."""
        if self._untrusted is None:
            self._untrusted = httpx.Client(
                timeout=self.timeout, follow_redirects=False, trust_env=False, transport=self.transport
            )
        return self._untrusted

    def get(
        self,
        namespace: str,
        url: str,
        params: dict | None = None,
        headers: dict | None = None,
        retries: int = 2,
        ok_statuses: tuple[int, ...] = (200,),
        timeout: float | None = None,
    ) -> Response:
        key = str(httpx.URL(url, params=params)) if params else url
        if self.mode == "replay":
            data = self._load(namespace, key)
            resp = Response(key, data["status"], data["body"], data.get("headers", {}))
        else:
            resp = self._live_get(key, headers, retries, timeout)
            if self.mode == "record" and resp.status in ok_statuses:
                ct = resp.headers.get("content-type", "")
                self._save(namespace, key, {"status": resp.status, "headers": {"content-type": ct}, "body": resp.text})
        if resp.status not in ok_statuses:
            raise FetchError(f"HTTP {resp.status} from {key[:120]}")
        return resp

    def get_untrusted(
        self, namespace: str, url: str, headers: dict | None = None, max_bytes: int = MAX_UNTRUSTED_BYTES
    ) -> Response:
        """GET a URL that came from third-party data: public http(s) only, every redirect re-checked, size-capped."""
        if self.mode == "replay":
            data = self._load(namespace, url)
            return Response(url, data["status"], data["body"], data.get("headers", {}))
        hdrs = {"User-Agent": USER_AGENT, **(headers or {})}
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            check_public_url(current)
            try:
                with self.untrusted_client.stream("GET", current, headers=hdrs) as r:
                    if r.is_redirect and "location" in r.headers:
                        current = str(r.url.join(r.headers["location"]))
                        continue
                    body = bytearray()
                    for chunk in r.iter_bytes():
                        body.extend(chunk)
                        if len(body) >= max_bytes:
                            break
                    text = bytes(body[:max_bytes]).decode(r.encoding or "utf-8", errors="replace")
                    resp = Response(
                        str(r.url), r.status_code, text, {"content-type": r.headers.get("content-type", "")}
                    )
            except httpx.HTTPError as exc:
                raise FetchError(f"{type(exc).__name__}: {exc}") from exc
            if self.mode == "record" and resp.status == 200:
                self._save(namespace, url, {"status": 200, "headers": resp.headers, "body": resp.text})
            if resp.status != 200:
                raise FetchError(f"HTTP {resp.status} from {current[:120]}")
            return resp
        raise FetchError(f"too many redirects from {url[:120]}")

    def _live_get(self, url: str, headers: dict | None, retries: int, timeout: float | None = None) -> Response:
        hdrs = {"User-Agent": USER_AGENT, **(headers or {})}
        last: Exception | None = None
        for attempt in range(retries + 1):
            try:
                r = self.client.get(url, headers=hdrs, timeout=timeout or self.timeout)
                if r.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                    time.sleep(2 * (attempt + 1))
                    continue
                return Response(str(r.url), r.status_code, r.text, dict(r.headers))
            except httpx.HTTPError as exc:  # network error, timeout
                last = exc
                if attempt < retries:
                    time.sleep(2 * (attempt + 1))
        raise FetchError(f"{type(last).__name__}: {last}") from last

    # -- arbitrary callables (yt-dlp) ---------------------------------------------------------------------
    def call(self, namespace: str, key: str, fn: Callable[[], Any]) -> Any:
        if self.mode == "replay":
            return self._load(namespace, key)["result"]
        try:
            result = fn()
        except FetchError:
            raise
        except Exception as exc:  # yt-dlp raises its own error types
            raise FetchError(f"{type(exc).__name__}: {str(exc)[:200]}") from exc
        if self.mode == "record":
            self._save(namespace, key, {"result": result})
        return result

    def close(self) -> None:
        for client in (self._client, self._untrusted):
            if client is not None:
                client.close()

"""All network access goes through Fetcher, so a run can be recorded once and replayed without network.

Modes:
  live    - real requests;
  record  - real requests, every response is also saved to the fixtures directory;
  replay  - responses come only from the fixtures directory (demo mode, tests); a missing fixture is a source failure.
"""

from __future__ import annotations

import json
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


class FetchError(Exception):
    """A source could not be reached or answered with an error."""


@dataclass
class Response:
    url: str
    status: int
    text: str
    headers: dict

    def json(self) -> Any:
        return json.loads(self.text)


class Fetcher:
    def __init__(self, mode: str = "live", fixtures_dir: Path | str = "fixtures", timeout: float = 30.0):
        if mode not in {"live", "record", "replay"}:
            raise ValueError(f"unknown fetch mode {mode}")
        self.mode = mode
        self.fixtures_dir = Path(fixtures_dir)
        self.timeout = timeout
        self._client: httpx.Client | None = None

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
            self._client = httpx.Client(timeout=self.timeout, follow_redirects=True)
        return self._client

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
        if self._client is not None:
            self._client.close()

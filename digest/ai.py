"""One client for any OpenAI-compatible chat API (Gemini, Groq, OpenRouter, Qwen, Ollama...)."""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from .config import AISettings

log = logging.getLogger("digest")


class AIUnavailable(Exception):
    """Every link of the chain refused (quota, key, provider down): stop calling the AI for the rest of the run."""


class AIBadAnswer(Exception):
    """The model answered, but not with usable JSON. Only this card is affected."""


class LinkDown(Exception):
    """One link refused; the card goes to the next link of the chain."""

    def __init__(self, reason: str, key_rejected: bool = False):
        super().__init__(reason)
        self.key_rejected = key_rejected


@dataclass(frozen=True)
class Link:
    """One link of the fallback chain: a model at an OpenAI-compatible endpoint."""

    base_url: str
    model: str
    api_key: str = field(repr=False)


def build_chain(s: AISettings) -> list[Link]:
    """Main model, then other models of the same provider and key, then other providers whose key is set."""
    links = [Link(s.base_url, m, s.api_key) for m in (s.model, *s.fallback_models)] if s.api_key else []
    for p in s.fallback_providers:
        if p["api_key"]:
            links += [Link(p["base_url"], m, p["api_key"]) for m in p["models"]]
    unique: dict[tuple[str, str], Link] = {}
    for link in links:
        unique.setdefault((link.base_url, link.model), link)
    return list(unique.values())


KEY_MARKERS = (
    "api key not valid",
    "valid api key",  # Gemini's OpenAI endpoint, late 2026: [{"error": {"message": "Please pass a valid API key"}}]
    "api key expired",
    "api_key_invalid",
    "invalid api key",
    "invalid_api_key",
    "unauthorized",
)
QUOTA_MARKERS = ("resource_exhausted", "quota", "rate limit", "rate_limit", "exceeded", "insufficient")


class AIClient:
    def __init__(self, settings: AISettings, fixtures_dir: Path, record: bool = False):
        self.s = settings
        self.fixtures_dir = Path(fixtures_dir) / "ai"
        self.record = record
        self._last_call = 0.0
        self.calls = 0
        self.chain = build_chain(settings)
        self._link = 0  # links before this one refused earlier in the run and are not asked again
        self._rejected_keys: set[tuple[str, str]] = set()
        self._refusals: list[str] = []
        self.last_model = ""  # the model that wrote the last answer, shown on the card

    def _fixture(self, key: str) -> Path:
        return self.fixtures_dir / f"{key}.json"

    def _current_link(self) -> Link | None:
        while self._link < len(self.chain):
            link = self.chain[self._link]
            if (link.base_url, link.api_key) not in self._rejected_keys:
                return link
            self._link += 1  # same provider and key as a rejected link: asking it again is pointless
        return None

    def _post_with_retries(self, link: Link, body: dict) -> httpx.Response:
        """5xx and timeouts are retried twice, a per-minute 429 once; then the link is reported down."""
        server_errors = 0
        rate_limited = False
        while True:
            try:
                r = httpx.post(
                    f"{link.base_url}/chat/completions",
                    json={"model": link.model, **body},
                    timeout=60,
                    headers={"Authorization": f"Bearer {link.api_key}"},
                )
            except httpx.HTTPError as exc:
                server_errors += 1
                if server_errors > 2:
                    raise LinkDown(f"провайдер ИИ недоступен: {type(exc).__name__}") from exc
                time.sleep(5 * server_errors)
                continue
            text = r.text.lower()
            if r.status_code in (401, 403) or (r.status_code == 400 and any(m in text for m in KEY_MARKERS)):
                raise LinkDown(f"ключ ИИ отклонён (HTTP {r.status_code})", key_rejected=True)
            if r.status_code == 429 or (r.status_code >= 400 and any(m in text for m in QUOTA_MARKERS)):
                wait = retry_delay(r, 20.0)
                if rate_limited or wait > 90 or "per day" in text or "perday" in text:
                    raise LinkDown(f"квота ИИ исчерпана (HTTP {r.status_code})")
                rate_limited = True
                time.sleep(wait)
                continue
            if r.status_code >= 500:
                server_errors += 1
                if server_errors > 2:
                    raise LinkDown(f"провайдер ИИ вернул HTTP {r.status_code}")
                time.sleep(5 * server_errors)
                continue
            if r.status_code == 404:
                raise LinkDown("модель не найдена (HTTP 404)")
            return r

    def _post(self, body: dict) -> httpx.Response:
        """The current link answers; a refusal moves this and all later cards of the run down the chain."""
        while (link := self._current_link()) is not None:
            try:
                r = self._post_with_retries(link, body)
            except LinkDown as exc:
                self._refusals.append(f"{link.model}: {exc}")
                if exc.key_rejected:
                    self._rejected_keys.add((link.base_url, link.api_key))
                self._link += 1
                log.warning("AI link %s refused (%s), next link", link.model, exc)
                continue
            self.last_model = link.model
            return r
        raise AIUnavailable("; ".join(self._refusals) or "ключ ИИ не задан (AI_API_KEY)")

    def complete_json(self, system: str, user: str, key: str) -> dict:
        if self.s.replay:
            path = self._fixture(key)
            if not path.exists():
                raise AIBadAnswer("нет сохранённого ответа ИИ для этой карточки")
            saved = json.loads(path.read_text("utf-8"))
            self.last_model = str(saved.get("model") or "")
            return saved["answer"]
        if not self.chain:
            raise AIUnavailable("ключ ИИ не задан (AI_API_KEY)")
        wait = self.s.min_interval_seconds - (time.monotonic() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        self._last_call = time.monotonic()
        self.calls += 1
        body = {
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
        }
        r = self._post(body)
        if r.status_code != 200:
            raise AIBadAnswer(f"HTTP {r.status_code}{error_label(r)}")
        payload = r.json()
        payload = payload[0] if isinstance(payload, list) else payload
        try:
            content = payload["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise AIBadAnswer(f"неожиданный ответ: {str(payload)[:200]}") from exc
        answer = parse_json(content)
        if self.record:
            self.fixtures_dir.mkdir(parents=True, exist_ok=True)
            self._fixture(key).write_text(
                json.dumps({"model": self.last_model, "answer": answer}, ensure_ascii=False, indent=1), "utf-8"
            )
        return answer


# Error codes OpenAI-compatible providers (Gemini, Groq, OpenRouter, OpenAI, Ollama) put in error.status/code/type.
KNOWN_ERROR_CODES = {
    "RESOURCE_EXHAUSTED",
    "INVALID_ARGUMENT",
    "PERMISSION_DENIED",
    "UNAUTHENTICATED",
    "FAILED_PRECONDITION",
    "NOT_FOUND",
    "UNAVAILABLE",
    "INTERNAL",
    "DEADLINE_EXCEEDED",
    "rate_limit_exceeded",
    "invalid_request_error",
    "insufficient_quota",
    "invalid_api_key",
    "authentication_error",
    "permission_error",
    "model_not_found",
    "context_length_exceeded",
    "server_error",
    "service_unavailable",
}


def error_label(r: httpx.Response) -> str:
    """Only a known provider error code goes to the page and the committed state, never the raw body or any other
    string from it: a custom AI_BASE_URL (a proxy, a self-hosted gateway) may echo anything back, the key included."""
    try:
        body = r.json()
        body = body[0] if isinstance(body, list) and body else body  # Gemini wraps errors in a list
        err = body.get("error") or {}
    except (ValueError, AttributeError):
        return ""
    if not isinstance(err, dict):
        return ""
    for name in ("status", "code", "type"):
        value = err.get(name)
        if isinstance(value, str) and value in KNOWN_ERROR_CODES:
            return f" ({value})"
        if isinstance(value, int) and not isinstance(value, bool) and 400 <= value <= 599:
            return f" ({value})"
    return " (ошибка провайдера)"


def retry_delay(r: httpx.Response, default: float) -> float:
    """Gemini puts the wait into error.details[].retryDelay ("23s"); other providers into Retry-After."""
    if r.headers.get("retry-after", "").isdigit():
        return float(r.headers["retry-after"])
    m = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', r.text)
    return float(m.group(1)) if m else default


def parse_json(content: str) -> dict:
    content = content.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", content, re.S)
    if fenced:
        content = fenced.group(1)
    start, end = content.find("{"), content.rfind("}")
    if start < 0 or end < start:
        raise AIBadAnswer("в ответе нет JSON")
    try:
        return json.loads(content[start : end + 1])
    except json.JSONDecodeError as exc:
        raise AIBadAnswer(f"битый JSON: {exc}") from exc

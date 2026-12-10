"""One client for any OpenAI-compatible chat API (Gemini, Groq, OpenRouter, Qwen, Ollama...)."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import httpx

from .config import AISettings


class AIUnavailable(Exception):
    """Quota exhausted, key rejected or provider down: stop calling the AI for the rest of the run."""


class AIBadAnswer(Exception):
    """The model answered, but not with usable JSON. Only this card is affected."""


KEY_MARKERS = ("api key not valid", "api_key_invalid", "invalid api key", "invalid_api_key", "unauthorized")
QUOTA_MARKERS = ("resource_exhausted", "quota", "rate limit", "rate_limit", "exceeded", "insufficient")


class AIClient:
    def __init__(self, settings: AISettings, fixtures_dir: Path, record: bool = False):
        self.s = settings
        self.fixtures_dir = Path(fixtures_dir) / "ai"
        self.record = record
        self._last_call = 0.0
        self.calls = 0

    def _fixture(self, key: str) -> Path:
        return self.fixtures_dir / f"{key}.json"

    def complete_json(self, system: str, user: str, key: str) -> dict:
        if self.s.replay:
            path = self._fixture(key)
            if not path.exists():
                raise AIBadAnswer("нет сохранённого ответа ИИ для этой карточки")
            return json.loads(path.read_text("utf-8"))["answer"]
        if not self.s.api_key:
            raise AIUnavailable("ключ ИИ не задан (AI_API_KEY)")
        wait = self.s.min_interval_seconds - (time.monotonic() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        self._last_call = time.monotonic()
        self.calls += 1
        body = {
            "model": self.s.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
        }
        try:
            r = httpx.post(
                f"{self.s.base_url}/chat/completions",
                json=body,
                timeout=120,
                headers={"Authorization": f"Bearer {self.s.api_key}"},
            )
        except httpx.HTTPError as exc:
            raise AIUnavailable(f"провайдер ИИ недоступен: {type(exc).__name__}") from exc
        if r.status_code == 429 or (r.status_code >= 400 and any(m in r.text.lower() for m in QUOTA_MARKERS)):
            raise AIUnavailable(f"квота ИИ исчерпана (HTTP {r.status_code})")
        if r.status_code in (401, 403) or (r.status_code == 400 and any(m in r.text.lower() for m in KEY_MARKERS)):
            raise AIUnavailable(f"ключ ИИ отклонён (HTTP {r.status_code})")
        if r.status_code >= 500:
            raise AIUnavailable(f"провайдер ИИ вернул HTTP {r.status_code}")
        if r.status_code != 200:
            raise AIBadAnswer(f"HTTP {r.status_code}: {r.text[:200]}")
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
                json.dumps({"model": self.s.model, "answer": answer}, ensure_ascii=False, indent=1), "utf-8"
            )
        return answer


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

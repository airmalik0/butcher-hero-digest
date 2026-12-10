from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class AISettings:
    base_url: str
    model: str
    api_key: str
    max_cards_per_run: int = 30
    min_interval_seconds: float = 4.5
    max_input_chars: int = 6000
    replay: bool = False  # demo mode: answers come from saved responses

    @property
    def enabled(self) -> bool:
        return bool(self.api_key) or self.replay


@dataclass
class Config:
    raw: dict
    root: Path
    data_dir: Path
    site_dir: Path
    fixtures_dir: Path
    fetch_mode: str = "live"
    ai: AISettings = field(default_factory=lambda: AISettings("", "", ""))

    @property
    def game(self) -> dict:
        return self.raw["game"]

    @property
    def search(self) -> dict:
        return self.raw["search"]

    @property
    def official(self) -> dict:
        return self.raw["official"]

    def source(self, name: str) -> dict:
        return self.raw.get("sources", {}).get(name, {})

    @property
    def db_path(self) -> Path:
        return self.data_dir / "digest.sqlite"


def load_config(
    path: str | Path = "config.toml",
    *,
    data_dir: str | Path | None = None,
    site_dir: str | Path | None = None,
    fixtures_dir: str | Path | None = None,
    fetch_mode: str | None = None,
) -> Config:
    path = Path(path).resolve()
    raw = tomllib.loads(path.read_text("utf-8"))
    root = path.parent
    ai_raw = raw.get("ai", {})
    mode = fetch_mode or os.environ.get("DIGEST_FETCH_MODE", "live")
    ai = AISettings(
        base_url=os.environ.get("AI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai").rstrip("/"),
        model=os.environ.get("AI_MODEL", "gemini-3.5-flash-lite"),
        api_key=os.environ.get("AI_API_KEY", ""),
        max_cards_per_run=int(ai_raw.get("max_cards_per_run", 30)),
        min_interval_seconds=float(os.environ.get("AI_MIN_INTERVAL", ai_raw.get("min_interval_seconds", 4.5))),
        max_input_chars=int(ai_raw.get("max_input_chars", 6000)),
        replay=mode == "replay" and not os.environ.get("AI_API_KEY"),
    )
    return Config(
        raw=raw,
        root=root,
        data_dir=Path(data_dir or os.environ.get("DIGEST_DATA_DIR") or root / "data"),
        site_dir=Path(site_dir or os.environ.get("DIGEST_SITE_DIR") or root / "site"),
        fixtures_dir=Path(fixtures_dir or os.environ.get("DIGEST_FIXTURES_DIR") or root / "fixtures"),
        fetch_mode=mode,
        ai=ai,
    )

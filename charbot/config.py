"""Environment-based configuration. Error messages never contain values."""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PERSONA_FILE = "persona.example.md"

_REQUIRED = {
    "blog_name": "TUMBLR_BLOG",
    "consumer_key": "TUMBLR_CONSUMER_KEY",
    "consumer_secret": "TUMBLR_CONSUMER_SECRET",
    "oauth_token": "TUMBLR_OAUTH_TOKEN",
    "oauth_secret": "TUMBLR_OAUTH_SECRET",
}


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    blog_name: str
    consumer_key: str
    consumer_secret: str
    oauth_token: str
    oauth_secret: str
    persona: str
    model: str = "claude-opus-5-5"
    daily_limit: int = 30
    per_blog_limit: int = 3
    state_path: Path = Path("state.json")


def _int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be an integer") from None


def _persona(env: Mapping[str, str]) -> str:
    if env.get("PERSONA"):
        return env["PERSONA"]
    if env.get("GITHUB_ACTIONS") == "true":
        raise ConfigError("PERSONA secret is missing or empty")
    path = env.get("PERSONA_FILE") or DEFAULT_PERSONA_FILE
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError:
        raise ConfigError(f"persona file could not be read (from PERSONA_FILE or {DEFAULT_PERSONA_FILE})") from None


def normalise_blog_name(raw: str) -> str:
    name = raw.strip().lower()
    if name.endswith(".tumblr.com"):
        name = name[: -len(".tumblr.com")]
    return name


def load_config(env: Mapping[str, str] | None = None) -> Config:
    env = os.environ if env is None else env
    missing = [var for var in _REQUIRED.values() if not env.get(var)]
    if missing:
        raise ConfigError("missing required environment variables: " + ", ".join(missing))
    values = {field: env[var] for field, var in _REQUIRED.items()}
    values["blog_name"] = normalise_blog_name(values["blog_name"])
    if not values["blog_name"]:
        raise ConfigError("TUMBLR_BLOG is empty")
    return Config(
        **values,
        persona=_persona(env),
        model=env.get("MODEL") or Config.model,
        daily_limit=_int(env, "DAILY_LIMIT", Config.daily_limit),
        per_blog_limit=_int(env, "PER_BLOG_LIMIT", Config.per_blog_limit),
        state_path=Path(env.get("STATE_PATH") or Config.state_path),
    )

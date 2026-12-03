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


# Default model per LLM provider, used when MODEL is unset.
# gemini-3.8-flash: stable Flash model on the Gemini API free tier (checked 2026-12-02 at
# https://ai.google.dev/gemini-api/docs/models and .../pricing).
DEFAULT_MODELS = {"gemini": "gemini-3.8-flash", "claude": "claude-opus-5-5"}
# API key environment variable per provider.
API_KEY_VARS = {"gemini": "GEMINI_API_KEY", "claude": "ANTHROPIC_API_KEY"}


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
    provider: str = "gemini"
    model: str = ""  # "" means the provider's default model
    gemini_api_key: str = ""
    anthropic_api_key: str = ""
    daily_limit: int = 30
    per_blog_limit: int = 3
    # Liked posts answered per run (0 = no cap); the rest wait for the next runs, so
    # replies trickle out instead of arriving in a burst.
    likes_per_run: int = 2
    # Tags added to every reblog (e.g. a signature tag), and a hashtag that calls the
    # bot in like a mention does. Both come from repo variables, never from code.
    reblog_tags: tuple[str, ...] = ()
    # Signature tags for the bot's own posts and for ask answers; empty = reblog_tags.
    original_tags: tuple[str, ...] = ()
    ask_tags: tuple[str, ...] = ()
    trigger_tag: str = ""
    # Own (non-reblog) posts per day; 0 turns them off.
    original_posts_per_day: int = 0
    state_path: Path = Path("state.json")

    def __post_init__(self) -> None:
        if not self.model:
            object.__setattr__(self, "model", DEFAULT_MODELS[self.provider])

    def api_key(self) -> str:
        """The API key of the selected provider ("" when unset)."""
        return self.gemini_api_key if self.provider == "gemini" else self.anthropic_api_key


def _int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be an integer") from None


def clean_tag(raw: str) -> str:
    """A Tumblr tag: no leading '#', no commas (the API separator), single spaces."""
    tag = " ".join(raw.replace(",", " ").split()).lstrip("#").strip()
    return tag[:40]


def _tags(raw: str | None) -> tuple[str, ...]:
    tags = []
    for part in (raw or "").split(","):
        tag = clean_tag(part)
        if tag and tag.lower() not in (t.lower() for t in tags):
            tags.append(tag)
    return tuple(tags)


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


def _provider(env: Mapping[str, str]) -> str:
    provider = (env.get("PROVIDER") or "gemini").strip().lower() or "gemini"
    if provider not in DEFAULT_MODELS:
        raise ConfigError("PROVIDER must be one of: " + ", ".join(DEFAULT_MODELS))
    return provider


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
    provider = _provider(env)
    cfg = Config(
        **values,
        persona=_persona(env),
        provider=provider,
        model=env.get("MODEL") or "",
        gemini_api_key=env.get("GEMINI_API_KEY") or "",
        anthropic_api_key=env.get("ANTHROPIC_API_KEY") or "",
        daily_limit=_int(env, "DAILY_LIMIT", Config.daily_limit),
        per_blog_limit=_int(env, "PER_BLOG_LIMIT", Config.per_blog_limit),
        likes_per_run=_int(env, "LIKES_PER_RUN", Config.likes_per_run),
        reblog_tags=_tags(env.get("REBLOG_TAGS")),
        original_tags=_tags(env.get("ORIGINAL_TAGS")),
        ask_tags=_tags(env.get("ASK_TAGS")),
        trigger_tag=clean_tag(env.get("TRIGGER_TAG") or "").lower(),
        original_posts_per_day=_int(env, "ORIGINAL_POSTS_PER_DAY", Config.original_posts_per_day),
        state_path=Path(env.get("STATE_PATH") or Config.state_path),
    )
    # Locally the key is only needed once the LLM is used (see require_api_key); in
    # Actions every run uses it, so fail fast.
    if env.get("GITHUB_ACTIONS") == "true":
        require_api_key(cfg)
    return cfg


def require_api_key(cfg: Config) -> str:
    """Return the selected provider's API key, or raise ConfigError naming its variable."""
    key = cfg.api_key()
    if not key:
        raise ConfigError("missing required environment variables: " + API_KEY_VARS[cfg.provider])
    return key

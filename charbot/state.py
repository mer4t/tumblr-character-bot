"""Persistent bot state. Only hashed keys are stored (the file is public)."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path


def key_hash(secret: str, *parts: str) -> str:
    msg = "\x1f".join(parts).encode("utf-8")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()[:16]


@dataclass
class State:
    handled: dict[str, int] = field(default_factory=dict)
    notifications_since: int | None = None
    likes_since: int | None = None
    day: str = ""
    published_today: int = 0
    per_blog_today: dict[str, int] = field(default_factory=dict)
    secret: str = field(default="", repr=False, compare=False)

    def key(self, *parts: str) -> str:
        return key_hash(self.secret, *parts)

    def is_handled(self, key: str) -> bool:
        return key in self.handled

    def mark_handled(self, key: str, now: int) -> None:
        self.handled[key] = now

    def roll_day(self, today: str) -> None:
        if self.day != today:
            self.day = today
            self.published_today = 0
            self.per_blog_today = {}

    def can_publish(self, daily_limit: int) -> bool:
        return self.published_today < daily_limit

    def blog_allowed(self, blog_name: str, per_blog_limit: int) -> bool:
        return self.per_blog_today.get(self.key("blog", blog_name), 0) < per_blog_limit

    def record_publish(self, blog_name: str | None) -> None:
        self.published_today += 1
        if blog_name is not None:
            k = self.key("blog", blog_name)
            self.per_blog_today[k] = self.per_blog_today.get(k, 0) + 1

    def prune(self, now: int, max_age_days: int = 30) -> None:
        cutoff = now - max_age_days * 86400
        self.handled = {k: t for k, t in self.handled.items() if t >= cutoff}


def load_state(path: Path, secret: str) -> State:
    path = Path(path)
    if not path.exists():
        return State(secret=secret)
    data = json.loads(path.read_text(encoding="utf-8") or "{}")
    return State(
        handled=dict(data.get("handled", {})),
        notifications_since=data.get("notifications_since"),
        likes_since=data.get("likes_since"),
        day=data.get("day", ""),
        published_today=int(data.get("published_today", 0)),
        per_blog_today=dict(data.get("per_blog_today", {})),
        secret=secret,
    )


def save_state(state: State, path: Path) -> None:
    path = Path(path)
    data = asdict(state)
    data.pop("secret", None)
    text = json.dumps(data, sort_keys=True, indent=2) + "\n"
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise

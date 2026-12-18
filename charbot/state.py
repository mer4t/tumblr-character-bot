"""Persistent bot state. Only hashed keys are stored (the file is public)."""
from __future__ import annotations

import base64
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


def _stream(secret: str, nonce: bytes, n: int) -> bytes:
    out = b""
    counter = 0
    while len(out) < n:
        out += hmac.new(secret.encode("utf-8"), b"seal" + nonce + counter.to_bytes(4, "big"),
                        hashlib.sha256).digest()
        counter += 1
    return out[:n]


def seal(secret: str, text: str) -> str:
    """`text` encrypted and authenticated with the secret, for the public state file
    (a riddle's answer until it is revealed). Only the secret's holder can read it."""
    data = text.encode("utf-8")
    nonce = os.urandom(12)
    body = bytes(a ^ b for a, b in zip(data, _stream(secret, nonce, len(data))))
    tag = hmac.new(secret.encode("utf-8"), b"tag" + nonce + body, hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(nonce + tag + body).decode("ascii")


def unseal(secret: str, token: str) -> str | None:
    """The text seal() hid, or None if the token is damaged or from another secret."""
    try:
        raw = base64.urlsafe_b64decode(token.encode("ascii"))
    except (ValueError, AttributeError):
        return None
    nonce, tag, body = raw[:12], raw[12:28], raw[28:]
    want = hmac.new(secret.encode("utf-8"), b"tag" + nonce + body, hashlib.sha256).digest()[:16]
    if len(raw) < 28 or not hmac.compare_digest(tag, want):
        return None
    data = bytes(a ^ b for a, b in zip(body, _stream(secret, nonce, len(body))))
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


@dataclass
class State:
    handled: dict[str, int] = field(default_factory=dict)
    notifications_since: int | None = None
    likes_since: int | None = None
    tagged_since: int | None = None
    conversations_since: int | None = None
    comments_since: int | None = None
    last_original_at: int | None = None
    originals_today: int = 0
    day: str = ""
    published_today: int = 0
    per_blog_today: dict[str, int] = field(default_factory=dict)
    claude_calls_today: int = 0
    attempts_per_blog_today: dict[str, int] = field(default_factory=dict)
    # Failed attempts per unhandled item (notification / like), so a bad item is retried
    # a bounded number of times. Entries leave when the item is marked handled.
    attempts: dict[str, int] = field(default_factory=dict)
    # Comment threads the bot already answered in: hashed (post, person) -> [first
    # comment's reply id, when last used]. Reply ids are public; names are hashed.
    thread_roots: dict[str, list] = field(default_factory=dict)
    # When the bot last answered a liked post of each blog (hashed blog -> Unix time),
    # so several likes of one blog's posts are answered spaced out.
    like_blog_at: dict[str, int] = field(default_factory=dict)
    # When the bot answered each person (hashed name -> Unix times within the last
    # hour), so one person's burst of replies is answered spaced out.
    person_replies: dict[str, list] = field(default_factory=dict)
    # When the bot published anything (Unix times within the last hour), for the
    # blog-wide hourly cap, and when it answered in each reblog chain (hashed chain root
    # -> Unix times within the last hour), so one lively chain does not flood the blog.
    recent_publishes: list = field(default_factory=list)
    chain_replies: dict[str, list] = field(default_factory=dict)
    # Scheduled work on the bot's own posts: {"kind", "post" (own post id), "due" (Unix
    # time)}. Only the bot's own public post ids are kept: no names, no text.
    pending: list[dict] = field(default_factory=list)
    # The weekly story: the latest episode's own post id and its number.
    series: dict = field(default_factory=dict)
    # Since when the LLM provider has refused every call (Unix time; None when it works),
    # and the local day the owner was last told about it.
    llm_down_since: int | None = None
    llm_alert_day: str = ""
    secret: str = field(default="", repr=False, compare=False)

    def key(self, *parts: str) -> str:
        return key_hash(self.secret, *parts)

    def is_handled(self, key: str) -> bool:
        return key in self.handled

    def mark_handled(self, key: str, now: int) -> None:
        self.handled[key] = now
        self.attempts.pop(key, None)

    def record_failure(self, key: str) -> int:
        """Count a failed attempt on an item; returns the total so far."""
        self.attempts[key] = self.attempts.get(key, 0) + 1
        return self.attempts[key]

    def roll_day(self, today: str) -> None:
        if self.day != today:
            self.day = today
            self.published_today = 0
            self.per_blog_today = {}
            self.claude_calls_today = 0
            self.attempts_per_blog_today = {}
            self.originals_today = 0

    def can_publish(self, daily_limit: int) -> bool:
        return self.published_today < daily_limit

    def blog_allowed(self, blog_name: str, per_blog_limit: int) -> bool:
        return self.per_blog_today.get(self.key("blog", blog_name), 0) < per_blog_limit

    def record_publish(self, blog_name: str | None, now: int | None = None) -> None:
        self.published_today += 1
        if now is not None:
            self.recent_publishes.append(now)
        if blog_name is not None:
            k = self.key("blog", blog_name)
            self.per_blog_today[k] = self.per_blog_today.get(k, 0) + 1

    def refund_publish(self, blog_name: str | None) -> None:
        """Undo record_publish when Tumblr clearly rejected the post."""
        self.published_today = max(0, self.published_today - 1)
        if self.recent_publishes:
            self.recent_publishes.pop()
        if blog_name is not None:
            k = self.key("blog", blog_name)
            left = self.per_blog_today.get(k, 0) - 1
            if left > 0:
                self.per_blog_today[k] = left
            else:
                self.per_blog_today.pop(k, None)

    def claude_budget_left(self, budget: int) -> bool:
        return self.claude_calls_today < budget

    def tagger_budget_left(self, blog_name: str, budget: int) -> bool:
        return self.attempts_per_blog_today.get(self.key("blog", blog_name), 0) < budget

    def record_claude_call(self, tagger: str | None) -> None:
        self.claude_calls_today += 1
        if tagger is not None:
            k = self.key("blog", tagger)
            self.attempts_per_blog_today[k] = self.attempts_per_blog_today.get(k, 0) + 1

    def refund_claude_call(self, tagger: str | None) -> None:
        """Undo record_claude_call when the provider could not serve the call at all."""
        self.claude_calls_today = max(0, self.claude_calls_today - 1)
        if tagger is not None:
            k = self.key("blog", tagger)
            left = self.attempts_per_blog_today.get(k, 0) - 1
            if left > 0:
                self.attempts_per_blog_today[k] = left
            else:
                self.attempts_per_blog_today.pop(k, None)

    def person_replied(self, who: str, now: int) -> None:
        k = self.key("person", who.lower())
        self.person_replies[k] = [*self.person_replies.get(k, []), now]

    def person_reply_times(self, who: str, now: int) -> list[int]:
        """When the bot answered this person in the last hour."""
        times = self.person_replies.get(self.key("person", who.lower()), [])
        return [t for t in times if isinstance(t, int) and now - 3600 < t <= now]

    def hour_full(self, now: int, limit: int) -> bool:
        """Whether the bot already published `limit` posts in the last hour."""
        recent = [t for t in self.recent_publishes if isinstance(t, int) and now - 3600 < t <= now]
        return limit > 0 and len(recent) >= limit

    def chain_replied(self, root: str, now: int) -> None:
        k = self.key("chain", root)
        self.chain_replies[k] = [*self.chain_replies.get(k, []), now]

    def chain_reply_times(self, root: str, now: int) -> list[int]:
        """When the bot answered in this reblog chain in the last hour."""
        times = self.chain_replies.get(self.key("chain", root), [])
        return [t for t in times if isinstance(t, int) and now - 3600 < t <= now]

    def add_pending(self, kind: str, post_id: str, due: int, sealed: str | None = None) -> None:
        item = {"kind": kind, "post": str(post_id), "due": int(due)}
        if sealed:
            item["sealed"] = sealed  # see seal(): never plain text
        self.pending.append(item)

    def due_pending(self, now: int) -> list[dict]:
        return sorted((p for p in self.pending if isinstance(p, dict)
                       and isinstance(p.get("due"), int) and p["due"] <= now),
                      key=lambda p: p["due"])

    def drop_pending(self, item: dict) -> None:
        self.pending = [p for p in self.pending if p is not item and p != item]

    def prune(self, now: int, max_age_days: int = 30) -> None:
        cutoff = now - max_age_days * 86400
        self.handled = {k: t for k, t in self.handled.items() if t >= cutoff}
        self.attempts = {k: n for k, n in self.attempts.items() if k not in self.handled}
        self.thread_roots = {k: v for k, v in self.thread_roots.items()
                             if isinstance(v, list) and len(v) == 2 and v[1] >= cutoff}
        self.like_blog_at = {k: t for k, t in self.like_blog_at.items()
                             if isinstance(t, int) and t >= now - 86400}
        recent = {k: [t for t in v if isinstance(t, int) and t > now - 3600]
                  for k, v in self.person_replies.items() if isinstance(v, list)}
        self.person_replies = {k: v for k, v in recent.items() if v}
        chains = {k: [t for t in v if isinstance(t, int) and t > now - 3600]
                  for k, v in self.chain_replies.items() if isinstance(v, list)}
        self.chain_replies = {k: v for k, v in chains.items() if v}
        self.recent_publishes = [t for t in self.recent_publishes
                                 if isinstance(t, int) and t > now - 3600]
        # Work overdue by more than a week is no longer worth doing.
        self.pending = [p for p in self.pending if isinstance(p, dict)
                        and isinstance(p.get("due"), int) and p["due"] > now - 7 * 86400]


def load_state(path: Path, secret: str) -> State:
    path = Path(path)
    if not path.exists():
        return State(secret=secret)
    data = json.loads(path.read_text(encoding="utf-8") or "{}")
    return State(
        handled=dict(data.get("handled", {})),
        notifications_since=data.get("notifications_since"),
        likes_since=data.get("likes_since"),
        tagged_since=data.get("tagged_since"),
        conversations_since=data.get("conversations_since"),
        comments_since=data.get("comments_since"),
        last_original_at=data.get("last_original_at"),
        originals_today=int(data.get("originals_today", 0)),
        day=data.get("day", ""),
        published_today=int(data.get("published_today", 0)),
        per_blog_today=dict(data.get("per_blog_today", {})),
        claude_calls_today=int(data.get("claude_calls_today", 0)),
        attempts_per_blog_today=dict(data.get("attempts_per_blog_today", {})),
        attempts=dict(data.get("attempts", {})),
        thread_roots=dict(data.get("thread_roots", {})),
        like_blog_at=dict(data.get("like_blog_at", {})),
        person_replies=dict(data.get("person_replies", {})),
        recent_publishes=list(data.get("recent_publishes", [])),
        chain_replies=dict(data.get("chain_replies", {})),
        pending=list(data.get("pending", [])),
        series=dict(data.get("series", {})),
        llm_down_since=data.get("llm_down_since"),
        llm_alert_day=data.get("llm_alert_day", ""),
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

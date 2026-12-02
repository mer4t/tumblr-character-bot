"""Mention, like and link handlers. Pull work from Tumblr, call act(), move cursors."""
from __future__ import annotations

from dataclasses import dataclass

from .actions import RunStats, StopRun, act, is_own_blog
from .config import Config
from .npf import Mention
from .posts import PostRef, parse_post_url, post_context_from_api
from .state import State
from .tumblr_client import TumblrError

MENTION_TYPES = ["mention_in_post", "mention_in_reply"]
_DAILY_LIMIT_SUBCODE = 8023
# Must match State.prune's default max_age_days: handled keys older than this are
# forgotten, so older notifications must be ignored or they could be answered twice.
HANDLED_WINDOW_DAYS = 30


@dataclass(frozen=True)
class MentionTarget:
    post: PostRef
    tagger: str
    reply_text: str | None


def mention_target(notification: dict) -> MentionTarget | None:
    """Best-guess field mapping; adjust here (and in fixtures) if the real shape differs."""
    tagger = notification.get("from_tumblelog_name")
    if not tagger:
        return None
    kind = notification.get("type")
    if kind == "mention_in_post":
        post_id = notification.get("post_id")
        if not post_id:
            return None
        return MentionTarget(PostRef(tagger, str(post_id)), tagger, None)
    if kind == "mention_in_reply":
        blog = notification.get("target_tumblelog_name") or tagger
        post_id = notification.get("target_post_id") or notification.get("post_id")
        if not post_id:
            return None
        return MentionTarget(
            PostRef(blog, str(post_id)), tagger, notification.get("reply_text")
        )
    return None


class _Skip(Exception):
    """The item cannot be interacted with; treat as handled."""


class _Retry(Exception):
    """Transient problem; leave the item for a later run."""


def _guard(fn, *args):
    """Run an API call, translating errors into _Skip / _Retry / StopRun."""
    try:
        return fn(*args)
    except TumblrError as e:
        if e.status == 403 and e.subcode == _DAILY_LIMIT_SUBCODE:
            raise StopRun from e
        if e.status in (400, 403, 404):
            raise _Skip from e
        raise _Retry from e
    except (KeyError, TypeError) as e:
        raise _Retry from e


def _context(tumblr, ref: PostRef):
    return _guard(lambda: post_context_from_api(tumblr.get_post(ref.blog, ref.post_id)))


def handle_mentions(tumblr, brain, state: State, cfg: Config, now: int) -> RunStats:
    stats = RunStats()
    if state.notifications_since is None:
        state.notifications_since = now
        return stats
    try:
        notifications = tumblr.notifications(MENTION_TYPES)
    except TumblrError:
        stats.errors += 1
        return stats

    valid = []
    for n in notifications:
        if n.get("id") is None or not isinstance(n.get("timestamp"), int):
            stats.skipped += 1
        else:
            valid.append(n)
    cutoff = max(state.notifications_since, now - HANDLED_WINDOW_DAYS * 86400)
    for notification in sorted(valid, key=lambda n: n["timestamp"]):
        if notification["timestamp"] < cutoff:
            continue
        notif_key = state.key("notif", str(notification["id"]))
        if state.is_handled(notif_key):
            continue
        stats.seen += 1
        try:
            if not _process_mention(tumblr, brain, state, cfg, now, notification, stats):
                continue
        except StopRun:
            stats.stopped = True
            return stats
        state.mark_handled(notif_key, now)
    return stats


def _process_mention(tumblr, brain, state, cfg, now, notification, stats) -> bool:
    """Returns True if the notification should be marked handled."""
    target = mention_target(notification)
    if target is None or is_own_blog(target.tagger, cfg):
        stats.skipped += 1
        return True
    if not state.blog_allowed(target.tagger, cfg.per_blog_limit):
        stats.skipped += 1
        return True
    try:
        ctx = _context(tumblr, target.post)
        mention = None
        trigger = "mention_post"
        if notification.get("type") == "mention_in_reply":
            trigger = "mention_reply"
            info = _guard(tumblr.blog_info, target.tagger)
            mention = _guard(lambda: Mention(info["name"], info["uuid"], info["url"]))
    except _Skip:
        stats.skipped += 1
        return True
    except _Retry:
        stats.errors += 1
        return False
    return act(
        tumblr=tumblr,
        brain=brain,
        state=state,
        cfg=cfg,
        ctx=ctx,
        trigger=trigger,
        stats=stats,
        now=now,
        tagger=target.tagger,
        tagger_is_author=(target.tagger.lower() == ctx.blog_name.lower()),
        reply_text=target.reply_text,
        mention=mention,
    )


def handle_likes(tumblr, brain, state: State, cfg: Config, now: int) -> RunStats:
    stats = RunStats()
    if state.likes_since is None:
        state.likes_since = now
        return stats
    try:
        likes = tumblr.likes(after=state.likes_since)
    except TumblrError:
        stats.errors += 1
        return stats

    valid = []
    for like in likes:
        if isinstance(like.get("liked_timestamp"), int):
            valid.append(like)
        else:
            stats.skipped += 1
    for like in sorted(valid, key=lambda p: p["liked_timestamp"]):
        ts = like["liked_timestamp"]
        if ts <= state.likes_since:
            continue
        stats.seen += 1
        try:
            ctx = _guard(post_context_from_api, like)
            handled = act(
                tumblr=tumblr,
                brain=brain,
                state=state,
                cfg=cfg,
                ctx=ctx,
                trigger="like",
                stats=stats,
                now=now,
            )
        except StopRun:
            stats.stopped = True
            return stats
        except _Skip:
            stats.skipped += 1
            handled = True
        except _Retry:
            stats.errors += 1
            handled = False
        if not handled:
            return stats
        state.likes_since = ts
    return stats


def handle_link(url: str, tumblr, brain, state: State, cfg: Config, now: int) -> RunStats:
    stats = RunStats()
    try:
        ref = parse_post_url(url)
    except ValueError:
        stats.errors += 1
        return stats
    stats.seen += 1
    try:
        ctx = _context(tumblr, ref)
        act(
            tumblr=tumblr,
            brain=brain,
            state=state,
            cfg=cfg,
            ctx=ctx,
            trigger="link",
            stats=stats,
            now=now,
        )
    except StopRun:
        stats.stopped = True
    except _Skip:
        stats.skipped += 1
    except _Retry:
        stats.errors += 1
    return stats

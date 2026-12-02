"""Shared action: turn a Claude decision into publish / draft / skip. Prints nothing."""
from __future__ import annotations

from dataclasses import dataclass

import anthropic

from .brain import Trigger
from .config import Config
from .npf import Mention, build_comment_content
from .posts import PostContext
from .state import State
from .tumblr_client import TumblrError

_MENTION_TRIGGERS = ("mention_post", "mention_reply")
_DAILY_LIMIT_SUBCODE = 8023


@dataclass
class RunStats:
    seen: int = 0
    published: int = 0
    drafted: int = 0
    skipped: int = 0
    errors: int = 0
    stopped: bool = False

    def summary(self, label: str) -> str:
        return (
            f"{label}: seen={self.seen} published={self.published} "
            f"drafted={self.drafted} skipped={self.skipped} errors={self.errors}"
        )


def is_own_blog(name: str | None, cfg: Config) -> bool:
    return (name or "").strip().lower() == cfg.blog_name.lower()


class StopRun(Exception):
    """Tumblr's daily limit (403/8023) or our own daily limit was reached."""


def act(
    *,
    tumblr,
    brain,
    state: State,
    cfg: Config,
    ctx: PostContext,
    trigger: Trigger,
    stats: RunStats,
    now: int,
    tagger: str | None = None,
    tagger_is_author: bool = True,
    reply_text: str | None = None,
    mention: Mention | None = None,
) -> bool:
    """Returns True if the post is now marked handled, False if left for retry."""
    post_key = state.key("post", ctx.blog_name, ctx.post_id)
    if state.is_handled(post_key):
        stats.skipped += 1
        return True
    if is_own_blog(ctx.blog_name, cfg):
        stats.skipped += 1
        state.mark_handled(post_key, now)
        return True
    if trigger != "link" and not state.can_publish(cfg.daily_limit):
        raise StopRun

    try:
        decision = brain.decide(
            ctx,
            trigger=trigger,
            tagger=tagger,
            tagger_is_author=tagger_is_author,
            reply_text=reply_text,
        )
        if decision.action == "skip":
            if trigger == "link":
                url = f"https://www.tumblr.com/{ctx.blog_name}/{ctx.post_id}"
                tumblr.create_draft_note(f"yorum yazılmadı ({decision.reason}): {url}")
                stats.drafted += 1
            else:
                stats.skipped += 1
        else:
            content = build_comment_content(decision.comment, mention)
            publish = decision.action == "reply" and trigger != "link"
            tumblr.reblog(ctx, content, "published" if publish else "draft")
            if publish:
                state.record_publish(tagger if trigger in _MENTION_TRIGGERS else None)
                stats.published += 1
            else:
                stats.drafted += 1
    except TumblrError as e:
        if e.status == 403 and e.subcode == _DAILY_LIMIT_SUBCODE:
            raise StopRun from e
        if e.status in (400, 403, 404):
            stats.skipped += 1
        else:
            stats.errors += 1
            return False
    except (anthropic.APIError, KeyError, TypeError):
        stats.errors += 1
        return False

    state.mark_handled(post_key, now)
    return True

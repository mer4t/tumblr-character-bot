"""Shared action: turn an LLM decision into publish / draft / skip. Prints nothing."""
from __future__ import annotations

from dataclasses import dataclass, field

from .brain import LLMError, LLMUnavailable, Trigger
from .config import Config
from .npf import Mention, build_comment_content
from .posts import PostContext, is_adult_text
from .state import State
from .tumblr_client import TumblrError

# Triggers started by another blog: they count against that blog's daily limits.
_MENTION_TRIGGERS = ("mention_post", "mention_reply", "conversation")
DAILY_LIMIT_SUBCODE = 8023


@dataclass
class RunStats:
    seen: int = 0
    published: int = 0
    drafted: int = 0
    skipped: int = 0
    errors: int = 0
    stopped: bool = False
    # HTTP statuses of calls Tumblr refused, for the log (numbers only).
    refused: list[int] = field(default_factory=list)

    def summary(self, label: str) -> str:
        line = (
            f"{label}: seen={self.seen} published={self.published} "
            f"drafted={self.drafted} skipped={self.skipped} errors={self.errors}"
        )
        if self.refused:
            line += " refused=" + ",".join(str(s) for s in self.refused)
        return line


def is_own_blog(name: str | None, cfg: Config) -> bool:
    return (name or "").strip().lower() == cfg.blog_name.lower()


class StopRun(Exception):
    """Stop acting for this run, leaving the current item for a later run.

    Raised for Tumblr's daily limit (403/8023), an unavailable LLM provider (quota,
    rate limit, rejected key or model) and, as OwnDailyLimit, our own cap.
    """


class OwnDailyLimit(StopRun):
    """Our own daily publish cap or LLM call budget is used up (not Tumblr's)."""


# LLM calls per day, as a multiple of the publish limits. Skips and drafts also cost
# a call, so these bound API spend even when little gets published.
CLAUDE_BUDGET_FACTOR = 3
TAGGER_BUDGET_FACTOR = 2
# At most this many posts in any hour, all kinds together: after a pause the backlog
# goes out spread over the next hours instead of flooding followers' dashboards.
BLOG_HOURLY_MAX = 8


MAX_REBLOG_TAGS = 6


# Topic tags that mark a sad or heavy post: when the model suggests one, none of its
# topic tags are used, so people browsing those topics do not find the bot's jokes.
SAD_TAGS = frozenset({
    "ayrılık", "ayrilik", "hüzün", "huzun", "özlem", "ozlem", "yalnızlık", "yalnizlik",
    "ölüm", "olum", "kayıp", "kayip", "yas", "acı", "aci", "keder", "veda", "kırgınlık",
    "kirginlik", "depresyon", "mutsuzluk", "gözyaşı", "gozyasi", "aşk acısı", "ask acisi",
    "sevgi", "aşk", "ask", "kalp kırıklığı", "pişmanlık", "pismanlik", "hasret", "anksiyete",
    "tükenmişlik", "tukenmislik", "sadness", "grief", "loneliness", "heartbreak", "breakup",
    "depression", "loss", "sad",
})


def _topic_tags(suggested: tuple[str, ...]) -> tuple[str, ...]:
    if any(t.strip().lower() in SAD_TAGS for t in suggested):
        return ()
    return suggested


def _reblog_tags(fixed: tuple[str, ...], suggested: tuple[str, ...]) -> tuple[str, ...]:
    """Configured tags first, then the model's topic tags, without duplicates; no
    topic tags at all on a sad post (see SAD_TAGS)."""
    tags: list[str] = []
    for tag in (*fixed, *_topic_tags(suggested)):
        if tag.lower() not in (t.lower() for t in tags):
            tags.append(tag)
    return tuple(tags[:MAX_REBLOG_TAGS])


# Tumblr's limit for a comment (reply note).
MAX_REPLY_LEN = 475


def clip_reply(text: str, limit: int = MAX_REPLY_LEN) -> str:
    """One line of at most `limit` characters, cut after a whole sentence when it
    must be cut (else after a whole word)."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    head = text[:limit]
    cut = max(head.rfind(mark) for mark in (". ", "! ", "? ", "… "))
    if cut > limit // 2:
        return head[:cut + 1]
    space = head.rfind(" ")
    return head[:space] if space > 0 else head


def _post_url(ctx: PostContext) -> str:
    return f"https://www.tumblr.com/{ctx.blog_name}/{ctx.post_id}"


def _submit(send, *, state: State, stats: RunStats, post_key: str, now: int,
            outcome: str, charge: bool = False, charge_blog: str | None = None) -> bool:
    """Send one POST to Tumblr and record the result.

    Once the request may have reached Tumblr, the post is marked handled even on
    failure: a missed reply is better than a duplicate. A publish is charged against
    the daily counters before sending and refunded only when Tumblr clearly said no.
    """
    if charge:
        state.record_publish(charge_blog, now)
    try:
        send()
    except TumblrError as e:
        rejected = 400 <= e.status < 500
        if rejected and charge:
            state.refund_publish(charge_blog)
        if e.status == 403 and e.subcode == DAILY_LIMIT_SUBCODE:
            raise StopRun from e
        if e.status in (400, 403, 404):
            stats.skipped += 1
        elif rejected:
            stats.errors += 1  # rejected outright, so retrying cannot double post
            return False
        else:
            stats.errors += 1  # status 0 / 5xx: the post may exist
    except Exception:  # noqa: BLE001 - e.g. unparseable 2xx body: the post may exist
        stats.errors += 1
    else:
        setattr(stats, outcome, getattr(stats, outcome) + 1)
    state.mark_handled(post_key, now)
    return True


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
    submit = dict(state=state, stats=stats, post_key=post_key, now=now)
    if state.is_handled(post_key):
        if trigger == "link":
            note = f"yorum yazılmadı (already handled): {_post_url(ctx)}"
            return _submit(lambda: tumblr.create_draft_note(note), outcome="drafted", **submit)
        stats.skipped += 1
        return True
    if is_own_blog(ctx.blog_name, cfg):
        stats.skipped += 1
        state.mark_handled(post_key, now)
        return True
    if ctx.adult or is_adult_text(reply_text):
        # Adult content never reaches the model and is not answered.
        if trigger == "link":
            note = f"yorum yazılmadı (yetişkin içerik): {_post_url(ctx)}"
            return _submit(lambda: tumblr.create_draft_note(note), outcome="drafted", **submit)
        stats.skipped += 1
        state.mark_handled(post_key, now)
        return True
    if trigger != "link" and not (
        state.can_publish(cfg.daily_limit)
        and state.claude_budget_left(CLAUDE_BUDGET_FACTOR * cfg.daily_limit)
    ):
        raise OwnDailyLimit

    charge_blog = tagger if trigger in _MENTION_TRIGGERS else None
    state.record_claude_call(charge_blog)
    try:
        decision = brain.decide(
            ctx,
            trigger=trigger,
            tagger=tagger,
            tagger_is_author=tagger_is_author,
            reply_text=reply_text,
        )
    except LLMUnavailable as e:
        # Quota/rate limit or rejected key/model: no more LLM calls this run. The call
        # was not served, so it is refunded; the item retries next run, uncharged.
        state.refund_claude_call(charge_blog)
        stats.errors += 1
        raise StopRun from e
    except LLMError:
        stats.errors += 1
        return False

    if decision.action == "skip":
        if trigger == "link":
            note = f"yorum yazılmadı ({decision.reason}): {_post_url(ctx)}"
            return _submit(lambda: tumblr.create_draft_note(note), outcome="drafted", **submit)
        stats.skipped += 1
        state.mark_handled(post_key, now)
        return True

    if trigger == "like" and not ctx.can_reblog:
        # Its author turned reblogs off: the comment goes under the post instead.
        text = clip_reply(decision.comment)
        if decision.action != "reply":
            note = f"yorum yazılmadı ({decision.reason}): {_post_url(ctx)}\n\n{text}"
            return _submit(lambda: tumblr.create_draft_note(note), outcome="drafted", **submit)
        return _submit(lambda: tumblr.reply(ctx.blog_name, ctx.post_id, ctx.reblog_key, text),
                       outcome="published", charge=True, **submit)

    content = build_comment_content(decision.comment, mention)
    publish = decision.action == "reply" and trigger != "link"
    tags = _reblog_tags(cfg.reblog_tags, decision.tags)
    made: list[str] = []

    def send():
        made.append(tumblr.reblog(ctx, content, "published" if publish else "draft", tags=tags))

    published_before = stats.published
    done = _submit(send, outcome="published" if publish else "drafted", charge=publish,
                   charge_blog=charge_blog, **submit)
    if publish and stats.published > published_before and decision.follow_up_days and made:
        _schedule_follow_up(state, tagger or ctx.blog_name, made[0],
                            now + decision.follow_up_days * 86400, now)
    return done


# Check-ins asking how someone's upcoming event went: one per person a month (the
# handled window), and only so many waiting at once.
MAX_PENDING_FOLLOW_UPS = 15


def _schedule_follow_up(state: State, person: str, own_post_id, due: int, now: int) -> None:
    key = state.key("followup", person.lower())
    waiting = sum(1 for p in state.pending if isinstance(p, dict) and p.get("kind") == "followup")
    if not own_post_id or state.is_handled(key) or waiting >= MAX_PENDING_FOLLOW_UPS:
        return
    state.mark_handled(key, now)
    state.add_pending("followup", str(own_post_id), due)

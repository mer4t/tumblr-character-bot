"""Mention, like and link handlers. Pull work from Tumblr, call act(), move cursors."""
from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from datetime import datetime

from .actions import (
    BLOG_HOURLY_MAX,
    CLAUDE_BUDGET_FACTOR,
    DAILY_LIMIT_SUBCODE,
    TAGGER_BUDGET_FACTOR,
    OwnDailyLimit,
    RunStats,
    StopRun,
    _reblog_tags,
    act,
    clip_reply,
    is_own_blog,
)
from .brain import TR_TZ, LLMError, LLMUnavailable
from .config import Config
from .npf import Mention
from .posts import (
    OLD_POST,
    PostRef,
    ask_context,
    is_adult_text,
    parse_post_url,
    post_context_from_api,
)
from .state import State
from .tumblr_client import TumblrError

# "note_mention" is what Tumblr actually sends (seen live, 2026-12); the older names are
# kept in case the API still uses them for some mentions.
MENTION_TYPES = ["note_mention", "mention_in_post", "mention_in_reply"]
# Someone reblogging a bot post with added text is a reply to the bot.
CONVERSATION_TYPES = ["reblog"]
# Someone commenting under one of the bot's posts. A comment that @mentions the bot
# also arrives as a "note_mention" (the mention handler skips it: the post is ours);
# only the "reply" one is answered, so it is never answered twice.
COMMENT_TYPES = ["reply"]
# Longest comment Tumblr takes as a reply.
MAX_REPLY_LEN = 475
# Tumblr reply ids: (milliseconds since 1e12 ms) << 20 | worker << 14 | sequence. The
# notes give a comment's time to the microsecond but not its id, so the id is found by
# trying the workers seen in live ids (8-15, sequence 0, rarely 1): a wrong id is refused
# with 404 and nothing is posted.
REPLY_ID_EPOCH_MS = 1_000_000_000_000
REPLY_ID_WORKERS = range(8, 16)
REPLY_ID_SEQUENCES = (0, 1)
# Bot answers per person per thread; the exchange then ends.
MAX_THREAD_REPLIES = 3
# At most this many answers per hour in one reblog chain (everyone in it together):
# each answer is a new reblog of the whole chain on the bot's blog.
CHAIN_HOURLY_MAX = 3
# The weekly roundup is the day's last own post on this weekday (Sunday); ask-box
# invitations close the first own post on these weekdays (Tuesday, Saturday).
ROUNDUP_WEEKDAY = 6
INVITE_WEEKDAYS = (1, 5)
# From this day of December the invitations ask for New Year predictions.
NEW_YEAR_INVITES_FROM = 15
# Own posts go out between these local (Turkey) hours.
ORIGINAL_START_HOUR = 10
ORIGINAL_END_HOUR = 23
# Each own post waits up to this long past its slot (a different wait each day and each
# post), so they do not go out at the same minute every day.
ORIGINAL_JITTER = 25 * 60
# Failed attempts on one notification or like before it is given up (marked handled).
MAX_ATTEMPTS = 3
# Must match State.prune's default max_age_days: handled keys older than this are
# forgotten, so older notifications must be ignored or they could be answered twice.
HANDLED_WINDOW_DAYS = 30
# Night hours in Turkey (start inclusive, end exclusive) when the character sleeps: no
# answers, likes or posts; what arrives meanwhile is answered from the morning on.
QUIET_START_HOUR = 1
QUIET_END_HOUR = 8


def is_quiet_hour(now: int) -> bool:
    hour = datetime.fromtimestamp(now, TR_TZ).hour
    return QUIET_START_HOUR <= hour < QUIET_END_HOUR

# Pacing per person for things others start (mentions, tags, conversation replies,
# comments): at least PERSON_GAP between two answers to the same person and at most
# PERSON_HOURLY_MAX in an hour. Held-back items wait for a later run; one older than
# PERSON_STALE is dropped if that person got answers in the last hour, so a burst does
# not get answered hours later.
PERSON_GAP = 4 * 60
PERSON_HOURLY_MAX = 6
PERSON_STALE = 60 * 60


@dataclass(frozen=True)
class MentionTarget:
    post: PostRef
    tagger: str
    reply_text: str | None
    is_reply: bool = False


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
            PostRef(blog, str(post_id)), tagger, notification.get("reply_text"), True
        )
    if kind == "note_mention":
        return _note_mention_target(notification, tagger)
    return None


def _note_mention_target(notification: dict, tagger: str) -> MentionTarget | None:
    """A mention inside a post arrives with reply_text holding only the mention itself;
    a mention inside a reply carries the whole reply. Text left after removing the
    mention spans marks a reply."""
    blog = notification.get("target_tumblelog_name")
    post_id = notification.get("target_post_id")
    if not blog or not post_id:
        return None
    text = notification.get("reply_text")
    text = text if isinstance(text, str) else ""
    rest = text
    spans = notification.get("formatting")
    if isinstance(spans, list):
        for span in sorted(
            (f for f in spans if isinstance(f, dict) and f.get("type") == "mention"
             and isinstance(f.get("start"), int) and isinstance(f.get("end"), int)),
            key=lambda f: f["start"], reverse=True,
        ):
            rest = rest[: span["start"]] + rest[span["end"]:]
    rest = re.sub(r"@[\w-]+", "", rest)
    if rest.strip(" \t\n.,!?:;"):
        return MentionTarget(PostRef(blog, str(post_id)), tagger, text, True)
    return MentionTarget(PostRef(blog, str(post_id)), tagger, None, False)


class _Skip(Exception):
    """The item cannot be interacted with; treat as handled."""


class _Retry(Exception):
    """Transient problem; leave the item for a later run."""


def _guard(fn, *args):
    """Run an API call, translating errors into _Skip / _Retry / StopRun."""
    try:
        return fn(*args)
    except TumblrError as e:
        if e.status == 403 and e.subcode == DAILY_LIMIT_SUBCODE:
            raise StopRun from e
        if e.status in (400, 403, 404):
            raise _Skip from e
        raise _Retry from e
    except (KeyError, TypeError) as e:
        raise _Retry from e


def _context(tumblr, ref: PostRef):
    return _guard(lambda: post_context_from_api(tumblr.get_post(ref.blog, ref.post_id)))


def _give_up_after_failure(state: State, key: str, now: int) -> bool:
    """Count a failed attempt; after MAX_ATTEMPTS mark the item handled. True if given up."""
    if state.record_failure(key) >= MAX_ATTEMPTS:
        state.mark_handled(key, now)
        return True
    return False


def handle_mentions(tumblr, brain, state: State, cfg: Config, now: int) -> RunStats:
    stats = RunStats()
    if state.notifications_since is None:
        state.notifications_since = now
        return stats
    try:
        notifications = tumblr.notifications(MENTION_TYPES, since=state.notifications_since)
    except TumblrError:
        stats.errors += 1
        return stats

    valid = []
    for n in notifications:
        if not isinstance(n, dict) or n.get("id") is None or not isinstance(n.get("timestamp"), int):
            stats.skipped += 1
        else:
            valid.append(n)
    cutoff = max(state.notifications_since, now - HANDLED_WINDOW_DAYS * 86400)
    items = [
        (state.key("notif", str(n["id"])), n)
        for n in sorted(valid, key=lambda n: n["timestamp"])
        if n["timestamp"] >= cutoff
    ]
    _drain(items, lambda n: _process_mention(tumblr, brain, state, cfg, now, n, stats),
           state, now, stats, pace=_mention_pace)
    return stats


def person_busy(state: State, who: str, now: int) -> bool:
    """Whether this person was answered too recently or too often to answer again now."""
    times = state.person_reply_times(who, now)
    return len(times) >= PERSON_HOURLY_MAX or any(now - t < PERSON_GAP for t in times)


def _drain(items, process, state: State, now: int, stats: RunStats,
           drop_on_cap: bool = True, pace=None) -> None:
    """Shared loop for mention-like items: (key, item) pairs, oldest first.
    process returns True (handled), False (failed, retry) or None (leave for later).
    drop_on_cap: once our own daily cap is hit, drop the rest (mentions) instead of
    leaving them for another day (asks).
    pace: item -> (person, Unix time of the item), for per-person pacing."""
    own_cap = False
    for key, item in items:
        if state.is_handled(key):
            continue
        who, at = pace(item) if pace else (None, now)
        if who and now - at > PERSON_STALE and state.person_reply_times(who, now):
            # Over an hour old while this person got other answers: it waited behind
            # them too long, so let it go rather than answer it late.
            stats.seen += 1
            stats.skipped += 1
            state.mark_handled(key, now)
            continue
        if who and person_busy(state, who, now):
            continue  # answered this person recently: try again in a later run
        if state.hour_full(now, BLOG_HOURLY_MAX):
            return  # enough posts this hour: the rest waits for a later run
        stats.seen += 1
        before = stats.published
        if own_cap:
            # Our own cap is reached: mentions are dropped, never carried to the next day.
            stats.skipped += 1
            state.mark_handled(key, now)
            continue
        try:
            handled = process(item)
        except OwnDailyLimit:
            stats.stopped = True
            if not drop_on_cap:
                return
            own_cap = True
            stats.skipped += 1
            handled = True
        except StopRun:
            stats.stopped = True
            return
        except Exception:  # noqa: BLE001 - one bad item must not end the run
            stats.errors += 1
            handled = False
        if who and stats.published > before:
            state.person_replied(who, now)
        if handled is None:
            continue
        if handled:
            state.mark_handled(key, now)
        else:
            _give_up_after_failure(state, key, now)


def _mention_pace(n: dict) -> tuple[str | None, int]:
    target = mention_target(n)
    return (target.tagger if target else None), n["timestamp"]


def _tagged_ref(post) -> tuple[PostRef, int] | None:
    if not isinstance(post, dict):
        return None
    blog, ts = post.get("blog_name"), post.get("timestamp")
    post_id = post.get("id_string") or post.get("id")
    if not isinstance(blog, str) or not blog or not isinstance(ts, int):
        return None
    if not isinstance(post_id, (str, int)) or post_id == "":
        return None
    return PostRef(blog, str(post_id)), ts


def handle_tagged(tumblr, brain, state: State, cfg: Config, now: int) -> RunStats:
    """Posts carrying the trigger hashtag are treated like a mention by their author.
    A fallback for accounts whose @mentions Tumblr does not notify."""
    stats = RunStats()
    if not cfg.trigger_tag:
        return stats
    if state.tagged_since is None:
        state.tagged_since = now
        return stats
    try:
        posts = tumblr.tagged(cfg.trigger_tag)
    except TumblrError:
        stats.errors += 1
        return stats
    cutoff = max(state.tagged_since, now - HANDLED_WINDOW_DAYS * 86400)
    refs = []
    for post in posts:
        got = _tagged_ref(post)
        if got is None:
            stats.skipped += 1
        elif is_own_blog(got[0].blog, cfg):
            continue  # the bot's own posts may carry the tag too
        elif got[1] >= cutoff:
            refs.append(got)
    items = [
        (state.key("tagged", ref.blog, ref.post_id), (MentionTarget(ref, ref.blog, None, False), ts))
        for ref, ts in sorted(refs, key=lambda r: r[1])
    ]
    _drain(items, lambda t: _process_target(tumblr, brain, state, cfg, now, t[0], stats),
           state, now, stats, pace=lambda t: (t[0].tagger, t[1]))
    return stats


def _process_mention(tumblr, brain, state, cfg, now, notification, stats) -> bool:
    """Returns True if the notification should be marked handled."""
    return _process_target(tumblr, brain, state, cfg, now, mention_target(notification), stats)


def _conversation(notification, cfg: Config) -> tuple[MentionTarget, str] | None:
    """A reblog of one of our posts with text added: someone answering the bot.
    Returns the target (their reblog) and the thread root id."""
    if notification.get("type") != "reblog":
        return None
    blog, post_id = notification.get("from_tumblelog_name"), notification.get("post_id")
    added = notification.get("added_text")
    if not isinstance(blog, str) or not blog or not post_id or is_own_blog(blog, cfg):
        return None
    if not is_own_blog(notification.get("target_tumblelog_name"), cfg):
        return None
    if not isinstance(added, str) or not added.strip():
        return None  # a plain reblog says nothing to answer
    root = notification.get("target_root_post_id") or notification.get("target_post_id")
    return MentionTarget(PostRef(blog, str(post_id)), blog, None, False), str(root or post_id)


def handle_conversations(tumblr, brain, state: State, cfg: Config, now: int) -> RunStats:
    """Answer people who reblogged one of the bot's posts with a reply, at most
    MAX_THREAD_REPLIES times per person per thread so no exchange runs forever."""
    stats = RunStats()
    if state.conversations_since is None:
        state.conversations_since = now
        return stats
    try:
        notifications = tumblr.notifications(CONVERSATION_TYPES, since=state.conversations_since)
    except TumblrError:
        stats.errors += 1
        return stats
    cutoff = max(state.conversations_since, now - HANDLED_WINDOW_DAYS * 86400)
    items = []
    for n in notifications:
        if not isinstance(n, dict) or n.get("id") is None or not isinstance(n.get("timestamp"), int):
            continue
        if n["timestamp"] < cutoff:
            continue
        found = _conversation(n, cfg)
        if found is not None:
            items.append((n["timestamp"], state.key("conv", str(n["id"])), found))
    items.sort(key=lambda i: i[0])

    def process(item):
        _, (target, root) = item
        slots = [state.key("thread", root, target.tagger.lower(), str(i))
                 for i in range(MAX_THREAD_REPLIES)]
        free = [k for k in slots if not state.is_handled(k)]
        if not free:
            stats.skipped += 1
            return True
        if len(state.chain_reply_times(root, now)) >= CHAIN_HOURLY_MAX:
            return None  # this chain had its share this hour: answer it later
        before = stats.published + stats.drafted
        handled = _process_target(tumblr, brain, state, cfg, now, target, stats,
                                  trigger="conversation")
        if stats.published + stats.drafted > before:
            state.mark_handled(free[0], now)
            state.chain_replied(root, now)
        return handled

    _drain([(key, (ts, found)) for ts, key, found in items], process, state, now, stats,
           pace=lambda item: (item[1][0].tagger, item[0]))
    return stats


def reply_id_candidates(timestamp: float) -> list[str]:
    """Possible reply ids of a comment made at `timestamp` (seconds, from the notes)."""
    high = (math.floor(timestamp * 1000) - REPLY_ID_EPOCH_MS) << 20
    return [str(high | (w << 14) | s) for s in REPLY_ID_SEQUENCES for w in REPLY_ID_WORKERS]


@dataclass(frozen=True)
class Comment:
    post: PostRef
    reblog_key: str
    author: str
    author_uuid: str
    text: str
    timestamp: int


def _comment(notification, cfg: Config) -> Comment | None:
    """A comment under one of our own posts (not in a community, not by us)."""
    n = notification
    if n.get("type") != "reply" or n.get("community"):
        return None
    author, post_id, key, text = (n.get("from_tumblelog_name"), n.get("target_post_id"),
                                  n.get("reblog_key"), n.get("reply_text"))
    if not all(isinstance(v, str) and v.strip() for v in (author, post_id, key, text)):
        return None
    if is_own_blog(author, cfg) or not is_own_blog(n.get("target_tumblelog_name"), cfg):
        return None
    uuid = n.get("from_tumblelog_uuid")
    return Comment(PostRef(cfg.blog_name, post_id), key, author,
                   uuid if isinstance(uuid, str) else "", text.strip(), n["timestamp"])


def handle_comments(tumblr, brain, state: State, cfg: Config, now: int) -> RunStats:
    """Answer comments under the bot's posts, in the comment's own thread, at most
    MAX_THREAD_REPLIES times per person per post."""
    stats = RunStats()
    if state.comments_since is None:
        state.comments_since = now
        return stats
    try:
        notifications = tumblr.notifications(COMMENT_TYPES, since=state.comments_since)
    except TumblrError:
        stats.errors += 1
        return stats
    cutoff = max(state.comments_since, now - HANDLED_WINDOW_DAYS * 86400)
    items = []
    for n in notifications:
        if not isinstance(n, dict) or n.get("id") is None or not isinstance(n.get("timestamp"), int):
            continue
        if n["timestamp"] < cutoff:
            continue
        found = _comment(n, cfg)
        if found is not None:
            items.append((n["timestamp"], state.key("comment", str(n["id"])), found))
    items.sort(key=lambda i: i[0])
    _drain([(key, c) for _, key, c in items],
           lambda c: _process_comment(tumblr, brain, state, cfg, now, c, stats), state, now, stats,
           pace=lambda c: (c.author, c.timestamp))
    return stats


# A laugh in any common spelling ("haha", "ahahah", "sjsjsj", "lol", "jdjdj"...).
_LAUGH = re.compile(r"(?:a?h+a+h*)+|(?:h+e+)+h*|(?:h+i+)+h*|[sşjkdfgh]{3,}|l+o+l+|"
                    r"x+d+|a+s+d+[fg]*|lm+a+o+|ah+a+|ay+")


def is_bare_reaction(text: str) -> bool:
    """Only laughter, emoji and punctuation: a comment that needs no answer."""
    words = re.findall(r"[^\W\d_]+", text)
    return all(_LAUGH.fullmatch(w.lower()) for w in words)


def _said_here(tumblr, cfg: Config, post: PostRef) -> list[str]:
    """The bot's own replies already under one of its posts, oldest first; [] if the
    notes cannot be read."""
    try:
        notes = tumblr.reply_notes(post.blog, post.post_id)
    except TumblrError:
        return []
    return [n["reply_text"].strip() for n in reversed(notes)
            if is_own_blog(n.get("blog_name"), cfg) and isinstance(n.get("reply_text"), str)
            and n["reply_text"].strip()]


def _process_comment(tumblr, brain, state, cfg, now, c: Comment, stats) -> bool:
    who = c.author
    if not state.blog_allowed(who, cfg.per_blog_limit) or not state.tagger_budget_left(
        who, TAGGER_BUDGET_FACTOR * cfg.per_blog_limit
    ):
        stats.skipped += 1
        return True
    slots = [state.key("cthread", c.post.post_id, who.lower(), str(i))
             for i in range(MAX_THREAD_REPLIES)]
    free = [k for k in slots if not state.is_handled(k)]
    if not free:
        stats.skipped += 1
        return True
    if is_bare_reaction(c.text):
        stats.skipped += 1  # only a laugh or emoji: nothing to answer, no model call
        return True
    if not (state.can_publish(cfg.daily_limit)
            and state.claude_budget_left(CLAUDE_BUDGET_FACTOR * cfg.daily_limit)):
        raise OwnDailyLimit
    try:
        ctx = _context(tumblr, c.post)
    except _Skip:
        stats.skipped += 1
        return True
    except _Retry:
        stats.errors += 1
        return False
    if ctx.adult or is_adult_text(c.text):
        stats.skipped += 1
        return True
    said_here = _said_here(tumblr, cfg, c.post)
    state.record_claude_call(who)
    try:
        decision = brain.decide(ctx, trigger="comment", tagger=who, tagger_is_author=False,
                                reply_text=c.text, said_here=said_here)
    except LLMUnavailable as e:
        state.refund_claude_call(who)
        stats.errors += 1
        raise StopRun from e
    except LLMError:
        stats.errors += 1
        return False
    if decision.action == "skip":
        stats.skipped += 1
        return True
    if decision.action == "sensitive":
        note = f"yoruma önerilen cevap ({c.text[:200]}): {decision.comment}"
        try:
            tumblr.create_draft_note(note)
            stats.drafted += 1
        except TumblrError:
            stats.errors += 1
        return True
    state.record_publish(who, now)
    try:
        _post_reply(tumblr, state, c, clip_reply(decision.comment, MAX_REPLY_LEN), now)
    except TumblrError as e:
        stats.refused.append(e.status)
        if 400 <= e.status < 500:
            state.refund_publish(who)
        if e.status == 403 and e.subcode == DAILY_LIMIT_SUBCODE:
            raise StopRun from e
        stats.errors += 1
        # Tumblr refused it (4xx): nothing was posted, so try again in a later run, up
        # to MAX_ATTEMPTS times; except 403, which means the bot may not comment on this
        # post at all (seen live: the original poster's settings). Anything else might
        # have been posted: never repeat it.
        return e.status == 403 or not (400 <= e.status < 500)
    state.mark_handled(free[0], now)
    stats.published += 1
    return True


def _post_reply(tumblr, state: State, c: Comment, text: str, now: int) -> None:
    """Under the person's thread if the bot answered them on this post before, else
    under their comment (its id found from its time), else as a plain comment that
    @mentions them."""
    post = (c.post.blog, c.post.post_id, c.reblog_key)
    root_key = state.key("root", c.post.post_id, c.author.lower())
    known = state.thread_roots.get(root_key)
    roots = [known[0]] if isinstance(known, list) and known else []
    if not roots:
        for note in tumblr.reply_notes(c.post.blog, c.post.post_id):
            ts = note.get("timestamp")
            if (isinstance(ts, (int, float)) and abs(ts - c.timestamp) < 2
                    and str(note.get("blog_name", "")).lower() == c.author.lower()):
                roots = reply_id_candidates(ts)
                break
    for root in roots:
        try:
            tumblr.reply(*post, text, parent_reply_id=root)
        except TumblrError as e:
            if e.status == 403 and e.subcode == DAILY_LIMIT_SUBCODE or e.status >= 429:
                raise
            if 400 <= e.status < 500:
                continue  # not this id (404) or refused under it; nothing was posted
            raise
        state.thread_roots[root_key] = [root, now]
        return
    mention = f"@{c.author}"
    plain = f"{mention} {text}"[:MAX_REPLY_LEN]
    if c.author_uuid:
        formatting = [{"type": "mention", "start": 0, "end": len(mention),
                       "blog": {"uuid": c.author_uuid}}]
        try:
            tumblr.reply(*post, plain, formatting=formatting)
            return
        except TumblrError as e:
            if e.status != 400:
                raise
            # refused (nothing posted): send it once more without the mention link
    tumblr.reply(*post, plain)


def _is_ask(post) -> bool:
    return isinstance(post, dict) and bool(post.get("id_string")) and any(
        isinstance(i, dict) and i.get("type") == "ask" for i in post.get("layout") or []
    )


def handle_asks(tumblr, brain, state: State, cfg: Config, now: int) -> RunStats:
    """Answer asks waiting in the inbox. Answered asks leave the inbox; the ones the
    bot leaves alone stay there for the owner, remembered by key."""
    stats = RunStats()
    try:
        inbox = tumblr.asks()
    except TumblrError:
        stats.errors += 1
        return stats
    asks = [p for p in inbox if _is_ask(p)]
    asks.sort(key=lambda p: p.get("timestamp") if isinstance(p.get("timestamp"), int) else 0)
    items = [(state.key("ask", p["id_string"]), p) for p in asks]
    _drain(items, lambda p: _process_ask(tumblr, brain, state, cfg, now, p, stats),
           state, now, stats, drop_on_cap=False)
    return stats


def _process_ask(tumblr, brain, state, cfg, now, ask, stats) -> bool | None:
    """True if the ask should be marked handled, None to leave it for another day."""
    # Anonymous asks carry the name "Anonymous" but no URL.
    asker = ask.get("asking_name") if ask.get("asking_url") else None
    asker = asker if isinstance(asker, str) and asker else None
    if asker is not None:
        if not state.blog_allowed(asker, cfg.per_blog_limit) or not state.tagger_budget_left(
            asker, TAGGER_BUDGET_FACTOR * cfg.per_blog_limit
        ):
            stats.skipped += 1
            return None  # their daily share is used up; the ask waits in the inbox
    if not (state.can_publish(cfg.daily_limit)
            and state.claude_budget_left(CLAUDE_BUDGET_FACTOR * cfg.daily_limit)):
        raise OwnDailyLimit
    try:
        ctx = ask_context(ask, asker)
    except (KeyError, TypeError):
        stats.skipped += 1
        return True
    if ctx.adult:  # never sent to the model, never answered
        stats.skipped += 1
        return True
    state.record_claude_call(asker)
    try:
        decision = brain.decide(ctx, trigger="ask", tagger=asker, tagger_is_author=True)
    except LLMUnavailable as e:
        state.refund_claude_call(asker)
        stats.errors += 1
        raise StopRun from e
    except LLMError:
        stats.errors += 1
        return False
    if decision.action == "skip":
        stats.skipped += 1
        return True
    if decision.action == "sensitive":
        # Not answered publicly: the owner gets the suggestion as a draft and decides.
        note = f"soruya önerilen cevap ({ctx.text[:200]}): {decision.comment}"
        try:
            tumblr.create_draft_note(note)
            stats.drafted += 1
        except TumblrError:
            stats.errors += 1
        return True
    state.record_publish(asker, now)
    try:
        tumblr.answer_ask(ask, decision.comment,
                          _reblog_tags(cfg.ask_tags or cfg.reblog_tags, decision.tags))
    except TumblrError as e:
        if 400 <= e.status < 500:
            state.refund_publish(asker)
        if e.status == 403 and e.subcode == DAILY_LIMIT_SUBCODE:
            raise StopRun from e
        stats.errors += 1
        return True  # never risk answering twice
    stats.published += 1
    return True


def invitation(local: datetime) -> str:
    """Which ask-box invitation an invite day carries: New Year predictions in late
    December, coffee-cup readings on Saturdays, plain questions otherwise."""
    if local.month == 12 and local.day >= NEW_YEAR_INVITES_FROM:
        return "newyear"
    return "fal" if local.weekday() == 5 else "asks"


def original_delay(local: datetime, n: int) -> int:
    """Seconds (0 to ORIGINAL_JITTER) the day's post number n waits past its slot."""
    if ORIGINAL_JITTER <= 0:
        return 0
    digest = hashlib.sha256(f"{local:%Y-%m-%d}/{n}".encode()).digest()
    return int.from_bytes(digest[:4], "big") % (ORIGINAL_JITTER + 1)


def handle_original(tumblr, brain, state: State, cfg: Config, now: int) -> RunStats:
    """Publish a post of the bot's own, ORIGINAL_POSTS_PER_DAY times a day, spread
    evenly over the local daytime window."""
    stats = RunStats()
    per_day = cfg.original_posts_per_day
    if per_day <= 0 or state.originals_today >= per_day:
        return stats
    local = datetime.fromtimestamp(now, TR_TZ)
    if not ORIGINAL_START_HOUR <= local.hour < ORIGINAL_END_HOUR:
        return stats
    delay = original_delay(local, state.originals_today)
    start = local.replace(hour=ORIGINAL_START_HOUR, minute=0, second=0, microsecond=0)
    if now < start.timestamp() + delay:
        return stats
    gap = (ORIGINAL_END_HOUR - ORIGINAL_START_HOUR) * 3600 // per_day - ORIGINAL_JITTER // 2
    if state.last_original_at is not None and now - state.last_original_at < gap + delay:
        return stats
    if not (state.can_publish(cfg.daily_limit)
            and state.claude_budget_left(CLAUDE_BUDGET_FACTOR * cfg.daily_limit)):
        return stats
    if state.hour_full(now, BLOG_HOURLY_MAX):
        return stats
    stats.seen += 1
    state.record_claude_call(None)
    try:
        # The day's first own post marks a special day, if today is one; on Sundays the
        # last one looks back on the week; some days the first one invites questions.
        local = datetime.fromtimestamp(now, TR_TZ)
        weekday = local.weekday()
        first = state.originals_today == 0
        decision = brain.write_original(
            occasion=first,
            roundup=weekday == ROUNDUP_WEEKDAY and state.originals_today == per_day - 1,
            invite_asks=invitation(local) if first and weekday in INVITE_WEEKDAYS else False,
        )
    except LLMUnavailable:
        state.refund_claude_call(None)
        stats.errors += 1
        stats.stopped = True
        return stats
    except LLMError:
        stats.errors += 1
        return stats
    # Even a skip waits a full gap, so a reluctant model is not asked every run.
    state.last_original_at = now
    if decision.action != "reply":
        stats.skipped += 1
        return stats
    tags = _reblog_tags(cfg.original_tags or cfg.reblog_tags, decision.tags)
    state.record_publish(None, now)
    try:
        tumblr.create_post(decision.comment, tags)
    except TumblrError as e:
        if 400 <= e.status < 500:
            state.refund_publish(None)
        stats.errors += 1
        stats.stopped = e.status == 403 and e.subcode == DAILY_LIMIT_SUBCODE
        return stats
    state.originals_today += 1
    stats.published += 1
    return stats


def _process_target(tumblr, brain, state, cfg, now, target, stats, trigger=None) -> bool:
    """Returns True if the item should be marked handled."""
    if target is None or is_own_blog(target.tagger, cfg):
        stats.skipped += 1
        return True
    if not state.blog_allowed(target.tagger, cfg.per_blog_limit):
        stats.skipped += 1
        return True
    if not state.tagger_budget_left(target.tagger, TAGGER_BUDGET_FACTOR * cfg.per_blog_limit):
        stats.skipped += 1
        return True
    try:
        ctx = _context(tumblr, target.post)
        mention = None
        trigger = trigger or "mention_post"
        if target.is_reply:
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


def _like_ref(like: dict) -> PostRef | None:
    """Only the blog name and post id are taken from a like; the post is fetched fresh."""
    blog = like.get("blog_name")
    if not isinstance(blog, str) or not blog:
        info = like.get("blog")
        blog = info.get("name") if isinstance(info, dict) else None
    post_id = like.get("id_string") or like.get("id")
    if not isinstance(blog, str) or not blog or not isinstance(post_id, (str, int)) or post_id == "":
        return None
    return PostRef(blog, str(post_id))


# Minimum time between two answers to liked posts of the same blog: liking several
# of one blog's posts does not fill the bot's blog with that blog in a few minutes.
LIKE_BLOG_GAP = 30 * 60


def _like_too_soon(state: State, ref: PostRef | None, now: int) -> bool:
    if ref is None:
        return False
    last = state.like_blog_at.get(state.key("likeblog", ref.blog.lower()))
    return isinstance(last, int) and now - last < LIKE_BLOG_GAP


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
        if isinstance(like, dict) and isinstance(like.get("liked_timestamp"), int):
            valid.append(like)
        else:
            stats.skipped += 1
    # The cursor only moves past likes that are done; once one is left for retry it
    # stays put, but later likes are still processed (their keys stop repeats).
    blocked = False
    for like in sorted(valid, key=lambda p: p["liked_timestamp"]):
        ts = like["liked_timestamp"]
        if ts <= state.likes_since:
            continue
        ref = _like_ref(like)
        like_key = state.key("like", ref.blog, ref.post_id) if ref else None
        if like_key is not None and state.is_handled(like_key):
            handled = True
        elif _like_too_soon(state, ref, now):
            blocked = True  # this blog was answered recently: try again in a later run
            continue
        else:
            if 0 < cfg.likes_per_run <= stats.published + stats.drafted:
                break  # enough answered this run; the cursor keeps the rest for later
            if state.hour_full(now, BLOG_HOURLY_MAX):
                break  # enough posts this hour; the cursor keeps the rest for later
            stats.seen += 1
            answered = stats.published + stats.drafted
            handled = _process_like(tumblr, brain, state, cfg, now, ref, like_key, stats)
            if handled is None:
                return stats
            if ref is not None and stats.published + stats.drafted > answered:
                state.like_blog_at[state.key("likeblog", ref.blog.lower())] = now
        if not handled:
            blocked = True
        elif not blocked:
            state.likes_since = ts
    return stats


# A liked post whose newest part is older than this is not answered: a comment on a
# years-old post reads oddly, and its author has usually moved on.
MAX_LIKED_POST_AGE = 365 * 86400


def _too_old(ctx, now: int) -> bool:
    newest = ctx.timeline[-1][1] if ctx.timeline else None
    return newest is not None and (newest == OLD_POST or now - newest > MAX_LIKED_POST_AGE)


def _process_like(tumblr, brain, state, cfg, now, ref, like_key, stats) -> bool | None:
    """True if the like is done, False if left for retry, None if the run must stop."""
    if ref is None:
        stats.skipped += 1
        return True
    try:
        ctx = _context(tumblr, ref)
        if _too_old(ctx, now):
            raise _Skip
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
        return None
    except _Skip:
        stats.skipped += 1
        handled = True
    except _Retry:
        stats.errors += 1
        handled = False
    except Exception:  # noqa: BLE001 - one bad item must not end the run
        stats.errors += 1
        handled = False
    if handled:
        state.mark_handled(like_key, now)
        return True
    return _give_up_after_failure(state, like_key, now)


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
    except Exception:  # noqa: BLE001 - report as an error count, never a traceback
        stats.errors += 1
    return stats

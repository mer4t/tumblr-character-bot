"""Special posts on a weekly calendar, and scheduled work on the bot's own posts.

Weekly, Turkey time: Monday a poll, with a post on its result the next day; every other
Wednesday an episode of a running story, ending in a poll that the next episode follows;
Tuesday and Friday a riddle, revealed the next day; Sunday night a private report on the week's notes,
saved as a draft. Late December: a call for year-end awards, and on the 31st an award
for everyone who commented. Each series' tags and name come from cfg.special_tags. Pending work also holds
follow-ups that ask someone how their exam, interview or trip went.

Logs carry counts only; state keeps only the bot's own post ids.
"""
from __future__ import annotations

from datetime import datetime

from .actions import (BLOG_HOURLY_MAX, CLAUDE_BUDGET_FACTOR, DAILY_LIMIT_SUBCODE, RunStats,
                      _reblog_tags)
from .brain import TR_TZ, LLMError, LLMUnavailable, riddle_answer
from .config import Config
from .npf import Mention, build_comment_content, poll_block, text_blocks
from .posts import post_context_from_api
from .state import State, seal, unseal
from .tumblr_client import TumblrError

# (slot, kind, weekday, earliest local hour); weekday 0 is Monday. Each slot is tried
# once a week; a kind may have several slots.
WEEKLY = (("poll", "poll", 0, 13), ("riddle_tue", "riddle", 1, 14),
          ("episode", "episode", 2, 20), ("riddle", "riddle", 4, 14))
# Episodes are the least read special: one every other week. The Wednesday slot is
# skipped while the previous episode is younger than this (a day short of two weeks).
EPISODE_EVERY = 13 * 24 * 3600
REPORT_WEEKDAY, REPORT_HOUR = 6, 22
# Late December: (month, day, earliest hour) for the awards call and the awards.
AWARDS_CALL = (12, 27, 12)
AWARDS_DAY = (12, 31, 12)
# Special posts and follow-ups go out only in these local hours.
START_HOUR, END_HOUR = 10, 23

POLL_OPEN = 24 * 3600
EPISODE_POLL_OPEN = 6 * 24 * 3600
REVEAL_AFTER = 24 * 3600
MAX_AWARDEES = 12

# The series each kind of post belongs to (its tags: cfg.special_tags[series]).
SERIES = {"poll": "poll", "poll_result": "poll", "episode": "episode",
          "riddle": "riddle", "riddle_reveal": "riddle",
          "awards_call": "awards", "awards": "awards"}
# Series whose first tag is given to the model as the series' name.
NAMED_SERIES = ("poll", "episode", "awards")
# Kinds written with the series' earlier posts in view, so none is repeated.
WITH_PAST = ("poll", "riddle")
# How the weekly report labels each series' posts.
REPORT_LABELS = {"poll": "anket", "episode": "dizi", "riddle": "bilmece", "awards": "ödüller"}


def series_name(tag: str) -> str:
    """A tag as a title: each word capitalised, Turkish dotted i included."""
    return " ".join(("İ" + w[1:]) if w[:1] == "i" else w[:1].upper() + w[1:]
                    for w in tag.split())


class _Stop(Exception):
    """Tumblr's daily limit or an unavailable LLM: stop for this run."""


def split_poll(text: str) -> tuple[str, str, list[str]] | None:
    """Split a special post into (intro, question, answers): the question is the line
    starting with "?", the answers the lines after it starting with "*" (or "-")."""
    intro: list[str] = []
    question: str | None = None
    answers: list[str] = []
    for line in text.splitlines():
        t = line.strip()
        if t.startswith("?"):
            question = t.lstrip("? ").strip()
        elif question is not None and t[:1] in ("*", "-", "•"):
            answers.append(t.lstrip("*-• ").strip())
        elif question is None:
            intro.append(line)
    answers = [a for a in answers if a]
    if not question or not 2 <= len(answers) <= 4:
        return None
    return "\n".join(intro).strip(), question, answers


def _texts(blocks) -> str:
    return "\n".join(b["text"].strip() for b in blocks or []
                     if isinstance(b, dict) and b.get("type") == "text"
                     and isinstance(b.get("text"), str) and b["text"].strip())


def _poll(post: dict) -> dict | None:
    for b in post.get("content") or []:
        if isinstance(b, dict) and b.get("type") == "poll":
            return b
    return None


def _name(item: dict) -> str:
    blog = item.get("blog") if isinstance(item.get("blog"), dict) else {}
    for value in (item.get("blog_name"), blog.get("name"), item.get("broken_blog_name")):
        if isinstance(value, str) and value:
            return value
    return ""


def _mention(tumblr, name: str) -> Mention | None:
    try:
        info = tumblr.blog_info(name)
        return Mention(info["name"], info["uuid"], info["url"])
    except (TumblrError, KeyError, TypeError):
        return None


class _Run:
    def __init__(self, tumblr, brain, state: State, cfg: Config, now: int, stats: RunStats):
        self.tumblr, self.brain, self.state, self.cfg = tumblr, brain, state, cfg
        self.now, self.stats = now, stats

    # -- shared steps -----------------------------------------------------------------
    def budget_left(self) -> bool:
        return (self.state.can_publish(self.cfg.daily_limit)
                and self.state.claude_budget_left(CLAUDE_BUDGET_FACTOR * self.cfg.daily_limit)
                and not self.state.hour_full(self.now, BLOG_HOURLY_MAX))

    def past(self, kind: str) -> list[str]:
        """The series' earlier posts, newest first, found by its first tag."""
        tags = self.series_tags(kind)
        if kind not in WITH_PAST or not tags:
            return []
        try:
            return self.tumblr.own_series_texts(tags[0])
        except TumblrError:
            return []

    def write(self, kind: str, context: str | None = None):
        past = self.past(kind)
        self.state.record_claude_call(None)
        try:
            decision = self.brain.write_special(kind, context, self.name(kind), past=past)
        except LLMUnavailable as e:
            self.state.refund_claude_call(None)
            self.stats.errors += 1
            raise _Stop from e
        except LLMError:
            self.stats.errors += 1
            return None
        if decision.action != "reply":
            self.stats.skipped += 1
            return None
        return decision

    def publish(self, send) -> str | None:
        """Send one post; returns its id, or None if Tumblr refused it."""
        self.state.record_publish(None, self.now)
        try:
            post_id = send()
        except TumblrError as e:
            if 400 <= e.status < 500:
                self.state.refund_publish(None)
            self.stats.errors += 1
            self.stats.refused.append(e.status)
            if e.status == 403 and e.subcode == DAILY_LIMIT_SUBCODE:
                raise _Stop from e
            return None
        self.stats.published += 1
        return post_id or ""

    def series_tags(self, kind: str) -> tuple[str, ...]:
        return self.cfg.special_tags.get(SERIES.get(kind, ""), ())

    def name(self, kind: str) -> str | None:
        tags = self.series_tags(kind)
        return series_name(tags[0]) if tags and SERIES.get(kind) in NAMED_SERIES else None

    def tags(self, kind: str, suggested=()) -> tuple[str, ...]:
        return _reblog_tags(self.cfg.original_tags or self.cfg.reblog_tags,
                            (*self.series_tags(kind), *suggested))

    def own_post(self, post_id: str) -> dict | None:
        try:
            post = self.tumblr.get_post(self.cfg.blog_name, post_id)
        except TumblrError:
            return None
        return post if isinstance(post, dict) else None

    def reblog_own(self, post: dict, blocks: list[dict], kind: str) -> str | None:
        ctx = post_context_from_api(post)
        return self.publish(lambda: self.tumblr.reblog(ctx, blocks, "published",
                                                       tags=self.tags(kind)))

    def results_text(self, post: dict, post_id: str) -> str:
        """The poll's question and votes per answer, or "" if unavailable."""
        poll = _poll(post)
        if poll is None:
            return ""
        try:
            votes = self.tumblr.poll_results(self.cfg.blog_name, post_id, poll["client_id"])
        except (TumblrError, KeyError):
            return ""
        lines = [f"Question: {poll.get('question', '')}"]
        for a in poll.get("answers") or []:
            if isinstance(a, dict):
                lines.append(f"- {a.get('answer_text', '')}: {votes.get(a.get('client_id'), 0)} votes")
        return "\n".join(lines)

    def comments(self, post_id: str) -> list[tuple[str, str]]:
        """(blog, text) of the comments on one of the bot's posts, oldest first."""
        try:
            notes = self.tumblr.reply_notes(self.cfg.blog_name, post_id)
        except TumblrError:
            return []
        own = self.cfg.blog_name.lower()
        found = [(n.get("blog_name"), n.get("reply_text")) for n in reversed(notes)]
        return [(b, t.strip()[:200]) for b, t in found
                if isinstance(b, str) and b and b.lower() != own and isinstance(t, str) and t.strip()]

    def with_mentions(self, text: str, names: list[str]) -> list[dict]:
        """Blocks for `text`, where each "@name" of a listed blog becomes a mention."""
        mentions = {}
        for name in names:
            if f"@{name.lower()}" in text.lower() and (m := _mention(self.tumblr, name)):
                mentions[name.lower()] = m
        return text_blocks(text, mentions)

    # -- scheduled posts ---------------------------------------------------------------
    def post_poll(self) -> None:
        decision = self.write("poll")
        parts = split_poll(decision.comment) if decision else None
        if parts is None:
            return
        intro, question, answers = parts
        blocks = [*(text_blocks(intro) if intro else []), poll_block(question, answers, POLL_OPEN)]
        post_id = self.publish(lambda: self.tumblr.create_blocks(blocks, self.tags("poll")))
        if post_id:
            self.state.add_pending("poll_result", post_id, self.now + POLL_OPEN + 600)

    def post_episode(self) -> None:
        series = self.state.series if isinstance(self.state.series, dict) else {}
        number = int(series.get("n", 0)) + 1
        context = [f"Episode number: {number}"]
        prev_id = series.get("post")
        prev = self.own_post(str(prev_id)) if prev_id else None
        if prev is not None and isinstance(prev.get("timestamp"), int) \
                and self.now - prev["timestamp"] < EPISODE_EVERY:
            self.stats.skipped += 1  # last episode was this or last week
            return
        if prev is not None:
            context.append("Previous episode:\n" + _texts(prev.get("content")))
            if result := self.results_text(prev, str(prev_id)):
                context.append("Your followers' votes on what you should do next:\n" + result)
        decision = self.write("episode", "\n\n".join(context))
        parts = split_poll(decision.comment) if decision else None
        if parts is None:
            return
        intro, question, answers = parts
        blocks = [*text_blocks(intro), poll_block(question, answers, EPISODE_POLL_OPEN)]
        post_id = self.publish(lambda: self.tumblr.create_blocks(blocks, self.tags("episode")))
        if post_id:
            self.state.series = {"post": str(post_id), "n": number}

    def post_riddle(self) -> None:
        decision = self.write("riddle")
        if decision is None:
            return
        post_id = self.publish(lambda: self.tumblr.create_post(decision.comment,
                                                               self.tags("riddle")))
        if post_id:
            # The answer waits for tomorrow sealed: the state file is public.
            answer = riddle_answer(decision.reason)
            sealed = seal(self.state.secret, answer) if answer and self.state.secret else None
            self.state.add_pending("riddle_reveal", post_id, self.now + REVEAL_AFTER, sealed)

    def post_awards_call(self, due: int) -> None:
        decision = self.write("awards_call")
        if decision is None:
            return
        post_id = self.publish(lambda: self.tumblr.create_post(decision.comment,
                                                               self.tags("awards_call")))
        if post_id:
            self.state.add_pending("awards", post_id, due)

    # -- pending work ------------------------------------------------------------------
    def poll_result(self, post_id: str) -> bool:
        post = self.own_post(post_id)
        result = self.results_text(post, post_id) if post else ""
        if not result:
            return True  # gone or unreadable: nothing to say
        decision = self.write("poll_result", result)
        if decision is not None:
            self.reblog_own(post, build_comment_content(decision.comment, None), "poll_result")
        return True

    def riddle_reveal(self, post_id: str, sealed: str | None = None) -> bool:
        post = self.own_post(post_id)
        if post is None:
            return True
        comments = self.comments(post_id)
        listed = "\n".join(f"- {b}: {t}" for b, t in comments) or "(no comments)"
        context = f"The bilmece:\n{_texts(post.get('content'))}\n\nComments:\n{listed}"
        answer = unseal(self.state.secret, sealed) if sealed else None
        if answer:
            context += f"\n\nThe answer you chose when you posed it: {answer}"
        decision = self.write("riddle_reveal", context)
        if decision is not None:
            names = [b for b, _ in comments]
            self.reblog_own(post, self.with_mentions(decision.comment, names), "riddle_reveal")
        return True

    def awards(self, post_id: str) -> bool:
        post = self.own_post(post_id)
        if post is None:
            return True
        people: dict[str, str] = {}
        for blog, text in self.comments(post_id):
            people.setdefault(blog, text)
        people = dict(list(people.items())[:MAX_AWARDEES])
        if not people:
            return True
        context = "\n".join(f"- {b}: {t}" for b, t in people.items())
        decision = self.write("awards", context)
        if decision is not None:
            self.reblog_own(post, self.with_mentions(decision.comment, list(people)), "awards")
        return True

    def followup(self, post_id: str) -> bool:
        """Ask the person how their event went, reblogging the bot's own comment.
        False leaves it for a later run (the person was answered moments ago)."""
        from .handlers import person_busy  # handlers imports this module's callers

        post = self.own_post(post_id)
        trail = [t for t in (post or {}).get("trail") or [] if isinstance(t, dict)]
        person = _name(trail[-1]) if trail else ""
        if not person or person.lower() == self.cfg.blog_name.lower():
            return True
        if person_busy(self.state, person, self.now):
            return False
        mention = _mention(self.tumblr, person)
        if mention is None:
            return True
        ctx = post_context_from_api(post)
        self.state.record_claude_call(None)
        try:
            decision = self.brain.decide(ctx, trigger="follow_up", tagger=person,
                                         tagger_is_author=True)
        except LLMUnavailable as e:
            self.state.refund_claude_call(None)
            self.stats.errors += 1
            raise _Stop from e
        except LLMError:
            self.stats.errors += 1
            return True
        if decision.action != "reply":
            self.stats.skipped += 1
            return True
        blocks = build_comment_content(decision.comment, mention)
        if self.publish(lambda: self.tumblr.reblog(ctx, blocks, "published",
                                                   tags=_reblog_tags(self.cfg.reblog_tags, ()))):
            self.state.person_replied(person, self.now)
        return True

    # -- weekly report -----------------------------------------------------------------
    def report(self) -> None:
        try:
            posts = list(self.tumblr.own_posts_since(self.now - 7 * 86400))
        except TumblrError:
            self.stats.errors += 1
            return
        text = weekly_report(posts, self.cfg.blog_name, self._followers(),
                             self.cfg.special_tags)
        try:
            self.tumblr.create_draft_note(text)
            self.stats.drafted += 1
        except TumblrError:
            self.stats.errors += 1

    def _followers(self) -> int | None:
        try:
            followers = self.tumblr.blog_info(self.cfg.blog_name).get("followers")
        except (TumblrError, AttributeError):
            return None
        return followers if isinstance(followers, int) else None


def category(post: dict, own: str, special_tags=None) -> str:
    tags = {t.lower() for t in post.get("tags") or [] if isinstance(t, str)}
    for series, label in REPORT_LABELS.items():
        first = (special_tags or {}).get(series, ())[:1]
        if first and first[0].lower() in tags:
            return label
    if any(isinstance(i, dict) and i.get("type") == "ask" for i in post.get("layout") or []):
        return "soru cevabı"
    trail = [t for t in post.get("trail") or [] if isinstance(t, dict)]
    if not trail:
        return "kendi gönderisi"
    if any(_name(t).lower() == own.lower() for t in trail):
        return "konuşma"
    return "yorum"


def weekly_report(posts: list[dict], own: str, followers: int | None,
                  special_tags=None) -> str:
    """A plain-text summary of the week's posts and their notes, for the owner."""
    rows = []
    for p in posts:
        notes = p.get("note_count") if isinstance(p.get("note_count"), int) else 0
        rows.append((category(p, own, special_tags), notes, _texts(p.get("content")).replace("\n", " ")))
    total = sum(n for _, n, _ in rows)
    lines = [f"Haftalık rapor (son 7 gün): {len(rows)} gönderi, toplam {total} not."]
    if followers is not None:
        lines.append(f"Takipçi: {followers}")
    lines.append("")
    lines.append("Türlere göre (gönderi / not / ortalama):")
    by: dict[str, list[int]] = {}
    for cat, n, _ in rows:
        by.setdefault(cat, []).append(n)
    for cat, ns in sorted(by.items(), key=lambda kv: -sum(kv[1])):
        lines.append(f"- {cat}: {len(ns)} / {sum(ns)} / {sum(ns) / len(ns):.1f}")
    lines.append("")
    lines.append("En çok not alan 5 gönderi:")
    for cat, n, text in sorted(rows, key=lambda r: -r[1])[:5]:
        lines.append(f"- {n} not · {cat} · {text[:70]}")
    return "\n".join(lines)


def _slot_key(state: State, kind: str, local: datetime) -> str:
    year, week, _ = local.isocalendar()
    return state.key("special", kind, f"{year}-{week}")


def handle_specials(tumblr, brain, state: State, cfg: Config, now: int) -> RunStats:
    """At most one special step per run: the weekly report, else one piece of due
    pending work, else one scheduled post."""
    stats = RunStats()
    local = datetime.fromtimestamp(now, TR_TZ)
    if not START_HOUR <= local.hour < END_HOUR:
        return stats
    run = _Run(tumblr, brain, state, cfg, now, stats)
    try:
        report_key = _slot_key(state, "report", local)
        if (local.weekday() == REPORT_WEEKDAY and local.hour >= REPORT_HOUR
                and not state.is_handled(report_key)):
            state.mark_handled(report_key, now)
            stats.seen += 1
            run.report()
            return stats
        if not run.budget_left():
            return stats
        for item in state.due_pending(now):
            handler = getattr(run, item.get("kind", ""), None)
            if handler is None or not isinstance(item.get("post"), str):
                state.drop_pending(item)
                continue
            stats.seen += 1
            extra = {"sealed": item["sealed"]} if isinstance(item.get("sealed"), str) else {}
            if handler(item["post"], **extra):
                state.drop_pending(item)
            return stats
        for slot, kind, weekday, hour in WEEKLY:
            key = _slot_key(state, slot, local)
            if local.weekday() == weekday and local.hour >= hour and not state.is_handled(key):
                state.mark_handled(key, now)  # tried once a week, even if it fails
                stats.seen += 1
                getattr(run, f"post_{kind}")()
                return stats
        call_key = state.key("special", "awards_call", str(local.year))
        if ((local.month, local.day) == AWARDS_CALL[:2] and local.hour >= AWARDS_CALL[2]
                and not state.is_handled(call_key)):
            state.mark_handled(call_key, now)
            stats.seen += 1
            due = datetime(local.year, AWARDS_DAY[0], AWARDS_DAY[1], AWARDS_DAY[2],
                           tzinfo=TR_TZ)
            run.post_awards_call(int(due.timestamp()))
    except _Stop:
        stats.stopped = True
    return stats

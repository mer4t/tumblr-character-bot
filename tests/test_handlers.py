import json
from pathlib import Path

import pytest


from charbot.actions import RunStats
from charbot.brain import Decision, LLMError, LLMRateLimited, LLMRejected
from charbot.config import Config
from charbot.handlers import (
    MentionTarget,
    handle_likes,
    handle_link,
    handle_mentions,
    mention_target,
)
from charbot.posts import PostRef
from charbot.state import State
from charbot.tumblr_client import TumblrError

FIX = Path(__file__).parent / "fixtures"
NOW = 1_700_001_000
SINCE = 1_700_000_000
REPLY = Decision("reply", "nice", "ok")


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def make_post(blog="someone", post_id="1"):
    return {
        "id_string": post_id,
        "blog_name": blog,
        "timestamp": SINCE - 100,
        "tumblelog_uuid": "t:u",
        "reblog_key": "rk",
        "tags": [],
        "content": [{"type": "text", "text": "hello"}],
        "trail": [],
    }


class FakeTumblr:
    def __init__(self, notifications=(), likes=(), post_errors=None,
                 reblog_exc=None, list_exc=None):
        self._notifications = list(notifications)
        self._likes = list(likes)
        self.post_errors = post_errors or {}
        self.reblog_exc = reblog_exc
        self.list_exc = list_exc
        self.reblogs = []
        self.notes = []
        self.get_post_calls = []

    def notifications(self, types, since=None):
        if self.list_exc:
            raise self.list_exc
        return self._notifications

    def likes(self, after):
        if self.list_exc:
            raise self.list_exc
        return self._likes

    def get_post(self, blog, post_id):
        self.get_post_calls.append((blog, post_id))
        if (blog, post_id) in self.post_errors:
            raise self.post_errors[(blog, post_id)]
        return make_post(blog, post_id)

    def blog_info(self, blog):
        return {"name": blog, "uuid": f"t:{blog}", "url": f"https://{blog}.tumblr.com/"}

    def reblog(self, parent, content, state, tags=()):
        if self.reblog_exc:
            raise self.reblog_exc
        self.reblogs.append((parent, content, state))
        return "1"

    def create_draft_note(self, text):
        self.notes.append(text)
        return "2"


class FakeBrain:
    def __init__(self, exc=None):
        self.exc = exc
        self.calls = []

    def decide(self, ctx, **kwargs):
        self.calls.append((ctx, kwargs))
        if self.exc:
            raise self.exc
        return REPLY


def cfg(per_blog_limit=3, daily_limit=30):
    return Config(
        blog_name="ownblog", consumer_key="k", consumer_secret="s",
        oauth_token="t", oauth_secret="o", persona="p", per_blog_limit=per_blog_limit,
        daily_limit=daily_limit,
    )


def mstate():
    return State(secret="s", notifications_since=SINCE, likes_since=SINCE)


def notif(i, tagger="mossyfern", ts=SINCE + 10, post_id=None):
    return {
        "id": i, "type": "mention_in_post", "timestamp": ts,
        "from_tumblelog_name": tagger, "post_id": post_id or str(1000 + i),
    }


def test_mention_target_shapes():
    assert mention_target(load("notif_mention_post.json")) == MentionTarget(
        PostRef("mossyfern", "777000111"), "mossyfern", None)
    t = mention_target(load("notif_mention_reply.json"))
    assert t.post == PostRef("mossyfern", "777000222")
    assert t.tagger == "quietpond"
    assert t.reply_text == "what would you say about this one?"
    assert mention_target({"type": "mention_in_post"}) is None


def test_note_mention_in_post_shape():
    # Live shape (2026-12): a mention inside a post arrives as "note_mention" whose
    # reply_text is only the mention itself; the target post is the tagger's post.
    t = mention_target(load("notif_note_mention_post.json"))
    assert t.post == PostRef("quietpond", "777000333")
    assert t.tagger == "quietpond"
    assert t.reply_text is None
    assert t.is_reply is False


def test_note_mention_in_reply_shape():
    t = mention_target(load("notif_note_mention_reply.json"))
    assert t.post == PostRef("mossyfern", "777000222")
    assert t.tagger == "quietpond"
    assert t.reply_text == "@ownblog what would you say about this one?"
    assert t.is_reply is True


def test_note_mention_without_target_is_skipped():
    n = load("notif_note_mention_post.json")
    del n["target_post_id"]
    assert mention_target(n) is None


def test_mention_types_include_note_mention():
    from charbot.handlers import MENTION_TYPES
    assert "note_mention" in MENTION_TYPES


def test_note_mention_in_post_publishes_without_tagger_mention():
    s = mstate()
    b = FakeBrain()
    t = FakeTumblr(notifications=[load("notif_note_mention_post.json")])
    stats = handle_mentions(t, b, s, cfg(), NOW)
    assert (stats.seen, stats.published) == (1, 1)
    assert "formatting" not in t.reblogs[0][1][0]
    assert b.calls[0][1]["trigger"] == "mention_post"
    assert b.calls[0][1]["reply_text"] is None
    assert s.is_handled(s.key("notif", "9003"))


def test_note_mention_in_reply_mentions_tagger():
    s = mstate()
    b = FakeBrain()
    t = FakeTumblr(notifications=[load("notif_note_mention_reply.json")])
    handle_mentions(t, b, s, cfg(), NOW)
    first = t.reblogs[0][1][0]
    assert first["text"].startswith("@quietpond")
    assert b.calls[0][1]["trigger"] == "mention_reply"
    assert b.calls[0][1]["reply_text"] == "@ownblog what would you say about this one?"


def test_first_run_sets_baseline_and_processes_nothing():
    t = FakeTumblr(notifications=[notif(1)], likes=load("likes.json"))
    s = State(secret="s")
    assert handle_mentions(t, FakeBrain(), s, cfg(), NOW) == RunStats()
    assert s.notifications_since == NOW
    s2 = State(secret="s")
    assert handle_likes(t, FakeBrain(), s2, cfg(), NOW) == RunStats()
    assert s2.likes_since == NOW
    assert t.reblogs == []


def test_mention_in_post_publishes_reply():
    s = mstate()
    t = FakeTumblr(notifications=[load("notif_mention_post.json")])
    stats = handle_mentions(t, FakeBrain(), s, cfg(), NOW)
    assert len(t.reblogs) == 1
    assert t.reblogs[0][2] == "published"
    assert (stats.seen, stats.published) == (1, 1)
    assert s.is_handled(s.key("notif", "9001"))


def test_mention_in_reply_includes_tagger_mention_and_reply_text():
    s = mstate()
    b = FakeBrain()
    t = FakeTumblr(notifications=[load("notif_mention_reply.json")])
    handle_mentions(t, b, s, cfg(), NOW)
    first = t.reblogs[0][1][0]
    assert first["text"].startswith("@quietpond")
    assert first["formatting"][0]["type"] == "mention"
    assert b.calls[0][1]["reply_text"] == "what would you say about this one?"
    assert b.calls[0][1]["trigger"] == "mention_reply"
    assert b.calls[0][1]["tagger_is_author"] is False


def test_unknown_mention_shape_is_skipped_not_crash():
    s = mstate()
    t = FakeTumblr(notifications=[{"id": 5, "type": "mention_in_post", "timestamp": SINCE + 1}])
    stats = handle_mentions(t, FakeBrain(), s, cfg(), NOW)
    assert stats.skipped == 1
    assert s.is_handled(s.key("notif", "5"))


def test_own_blog_mention_skipped():
    s = mstate()
    t = FakeTumblr(notifications=[notif(1, tagger="ownblog")])
    stats = handle_mentions(t, FakeBrain(), s, cfg(), NOW)
    assert stats.skipped == 1 and t.reblogs == []
    assert s.is_handled(s.key("notif", "1"))


def test_old_and_handled_notifications_ignored():
    s = mstate()
    s.mark_handled(s.key("notif", "2"), NOW)
    t = FakeTumblr(notifications=[notif(1, ts=SINCE - 5), notif(2)])
    stats = handle_mentions(t, FakeBrain(), s, cfg(), NOW)
    assert stats.seen == 0 and t.reblogs == []


def test_per_blog_limit_skips_fourth_mention():
    s = mstate()
    t = FakeTumblr(notifications=[notif(i, ts=SINCE + i) for i in range(1, 5)])
    stats = handle_mentions(t, FakeBrain(), s, cfg(), NOW)
    assert (stats.published, stats.skipped) == (3, 1)
    assert s.is_handled(s.key("notif", "4"))


def test_same_post_from_two_triggers_replied_once():
    s = mstate()
    like = make_post("mossyfern", "1001")
    like["liked_timestamp"] = SINCE + 20
    t = FakeTumblr(notifications=[notif(1)], likes=[like])
    b = FakeBrain()
    handle_mentions(t, b, s, cfg(), NOW)
    handle_likes(t, b, s, cfg(), NOW)
    assert len(t.reblogs) == 1


def test_llm_error_keeps_notification_for_retry():
    s = mstate()
    err = LLMError("network")
    t = FakeTumblr(notifications=[notif(1)])
    stats = handle_mentions(t, FakeBrain(exc=err), s, cfg(), NOW)
    assert stats.errors == 1
    assert not s.is_handled(s.key("notif", "1"))


def test_uninteractable_post_skipped_and_run_continues():
    s = mstate()
    t = FakeTumblr(
        notifications=[notif(1, ts=SINCE + 1), notif(2, ts=SINCE + 2)],
        post_errors={("mossyfern", "1001"): TumblrError(400, 8002)},
    )
    stats = handle_mentions(t, FakeBrain(), s, cfg(), NOW)
    assert (stats.skipped, stats.published) == (1, 1)
    assert s.is_handled(s.key("notif", "1"))


def test_get_post_server_error_not_handled():
    s = mstate()
    t = FakeTumblr(notifications=[notif(1)], post_errors={("mossyfern", "1001"): TumblrError(500)})
    stats = handle_mentions(t, FakeBrain(), s, cfg(), NOW)
    assert stats.errors == 1
    assert not s.is_handled(s.key("notif", "1"))


def test_daily_limit_error_stops_run():
    s = mstate()
    t = FakeTumblr(
        notifications=[notif(1, ts=SINCE + 1), notif(2, ts=SINCE + 2)],
        reblog_exc=TumblrError(403, 8023),
    )
    stats = handle_mentions(t, FakeBrain(), s, cfg(), NOW)
    assert stats.stopped
    assert not s.is_handled(s.key("notif", "1"))
    assert not s.is_handled(s.key("notif", "2"))
    assert stats.seen == 1


def test_notifications_fetch_error_counts_error():
    stats = handle_mentions(
        FakeTumblr(list_exc=TumblrError(500)), FakeBrain(), mstate(), cfg(), NOW)
    assert stats.errors == 1


def test_likes_processed_oldest_first_and_cursor_advances():
    s = mstate()
    t = FakeTumblr(likes=load("likes.json"))
    stats = handle_likes(t, FakeBrain(), s, cfg(), NOW)
    assert [r[0].post_id for r in t.reblogs] == ["888000001", "888000002"]
    assert stats.seen == 2 and stats.published == 2
    assert s.likes_since == 1700000300


def test_like_equal_to_cursor_not_reprocessed():
    s = State(secret="s", likes_since=1700000200)
    t = FakeTumblr(likes=load("likes.json"))
    handle_likes(t, FakeBrain(), s, cfg(), NOW)
    assert [r[0].post_id for r in t.reblogs] == ["888000002"]


def test_likes_cursor_stays_before_failed_like_but_later_likes_processed():
    s = State(secret="s", likes_since=SINCE)
    t = FakeTumblr(likes=load("likes.json"),
                   post_errors={("quietpond", "888000001"): TumblrError(500)})
    stats = handle_likes(t, FakeBrain(), s, cfg(), NOW)
    assert stats.errors == 1 and stats.published == 1
    assert [r[0].post_id for r in t.reblogs] == ["888000002"]
    assert s.likes_since == SINCE
    t.post_errors = {}
    stats = handle_likes(t, FakeBrain(), s, cfg(), NOW)
    assert [r[0].post_id for r in t.reblogs] == ["888000002", "888000001"]
    assert stats.seen == 1 and stats.published == 1
    assert s.likes_since == 1700000300


def test_likes_fetch_error_advances_nothing():
    s = State(secret="s", likes_since=SINCE)
    stats = handle_likes(FakeTumblr(list_exc=TumblrError(500)), FakeBrain(), s, cfg(), NOW)
    assert stats.errors == 1 and s.likes_since == SINCE


def test_link_bad_url_counts_error():
    stats = handle_link("https://example.com/nope", FakeTumblr(), FakeBrain(), mstate(), cfg(), NOW)
    assert stats.errors == 1


def test_link_creates_draft_reblog():
    t = FakeTumblr()
    stats = handle_link("https://www.tumblr.com/mossyfern/4242", t, FakeBrain(), mstate(), cfg(), NOW)
    assert stats.drafted == 1 and t.reblogs[0][2] == "draft"


def test_notification_older_than_dedup_window_ignored():
    s = State(secret="s", notifications_since=1)
    b = FakeBrain()
    t = FakeTumblr(notifications=[notif(1, ts=NOW - 31 * 86400)])
    stats = handle_mentions(t, b, s, cfg(), NOW)
    assert stats.seen == 0 and t.reblogs == [] and b.calls == []
    assert s.handled == {}


def test_notification_without_id_or_timestamp_skipped_and_run_continues():
    s = mstate()
    bad = [{"type": "mention_in_post", "timestamp": SINCE + 1, "from_tumblelog_name": "a",
            "post_id": "1"},
           {"id": 7, "type": "mention_in_post", "from_tumblelog_name": "a", "post_id": "1"}]
    t = FakeTumblr(notifications=bad + [notif(3)])
    stats = handle_mentions(t, FakeBrain(), s, cfg(), NOW)
    assert stats.skipped == 2 and stats.published == 1
    assert len(s.handled) == 2


def test_notifications_processed_oldest_first():
    s = mstate()
    t = FakeTumblr(notifications=[notif(3, ts=SINCE + 3), notif(2, ts=SINCE + 2),
                                  notif(1, ts=SINCE + 1)])
    handle_mentions(t, FakeBrain(), s, cfg(), NOW)
    assert [r[0].post_id for r in t.reblogs] == ["1001", "1002", "1003"]


def test_like_without_timestamp_skipped_and_cursor_not_moved_back():
    s = State(secret="s", likes_since=SINCE)
    bad = make_post("mossyfern", "5")
    bad["liked_timestamp"] = "oops"
    good = make_post("quietpond", "6")
    good["liked_timestamp"] = SINCE + 50
    t = FakeTumblr(likes=[bad, make_post("x", "7"), good])
    stats = handle_likes(t, FakeBrain(), s, cfg(), NOW)
    assert stats.skipped == 2 and stats.published == 1
    assert s.likes_since == SINCE + 50


def test_own_blog_mention_skipped_case_insensitive():
    s = mstate()
    b = FakeBrain()
    t = FakeTumblr(notifications=[notif(1, tagger="OwnBlog")])
    stats = handle_mentions(t, b, s, cfg(), NOW)
    assert stats.skipped == 1 and t.reblogs == [] and b.calls == []


def test_tagger_is_author_case_insensitive():
    s = mstate()
    b = FakeBrain()
    n = {"id": 1, "type": "mention_in_reply", "timestamp": SINCE + 1,
         "from_tumblelog_name": "MossyFern", "target_tumblelog_name": "mossyfern",
         "target_post_id": "5", "reply_text": "hi"}
    handle_mentions(FakeTumblr(notifications=[n]), b, s, cfg(), NOW)
    assert b.calls[0][1]["tagger_is_author"] is True


API_ERR = LLMError("network")


def test_llm_error_three_runs_gives_up_mention():
    s = mstate()
    t = FakeTumblr(notifications=[notif(1)])
    b = FakeBrain(exc=API_ERR)
    for _ in range(2):
        stats = handle_mentions(t, b, s, cfg(), NOW)
        assert stats.errors == 1
        assert not s.is_handled(s.key("notif", "1"))
    stats = handle_mentions(t, b, s, cfg(), NOW)
    assert stats.errors == 1
    assert s.is_handled(s.key("notif", "1"))
    assert s.attempts == {}
    assert len(b.calls) == 3
    handle_mentions(t, b, s, cfg(), NOW)
    assert len(b.calls) == 3


def test_llm_error_three_runs_gives_up_like_and_moves_cursor():
    s = State(secret="s", likes_since=SINCE)
    like = {"liked_timestamp": SINCE + 5, "blog_name": "mossyfern", "id_string": "5"}
    t = FakeTumblr(likes=[like])
    b = FakeBrain(exc=API_ERR)
    handle_likes(t, b, s, cfg(), NOW)
    handle_likes(t, b, s, cfg(), NOW)
    assert s.likes_since == SINCE
    handle_likes(t, b, s, cfg(), NOW)
    assert s.likes_since == SINCE + 5
    assert len(b.calls) == 3


def test_reblog_server_error_marks_mention_handled():
    s = mstate()
    t = FakeTumblr(notifications=[notif(1)], reblog_exc=TumblrError(503))
    stats = handle_mentions(t, FakeBrain(), s, cfg(), NOW)
    assert stats.errors == 1
    assert s.is_handled(s.key("notif", "1"))
    assert s.published_today == 1


class ExplodingBrain(FakeBrain):
    def decide(self, ctx, **kwargs):
        self.calls.append((ctx, kwargs))
        if len(self.calls) == 1:
            raise RuntimeError("boom")
        return REPLY


def test_unexpected_error_isolated_to_one_mention():
    s = mstate()
    t = FakeTumblr(notifications=[notif(1, ts=SINCE + 1), notif(2, ts=SINCE + 2)])
    stats = handle_mentions(t, ExplodingBrain(), s, cfg(), NOW)
    assert (stats.errors, stats.published) == (1, 1)
    assert not s.is_handled(s.key("notif", "1"))
    assert s.attempts == {s.key("notif", "1"): 1}
    assert s.is_handled(s.key("notif", "2"))


def test_unexpected_error_isolated_to_one_like():
    s = State(secret="s", likes_since=SINCE)
    t = FakeTumblr(likes=load("likes.json"))
    stats = handle_likes(t, ExplodingBrain(), s, cfg(), NOW)
    assert (stats.errors, stats.published) == (1, 1)
    assert s.likes_since == SINCE


def test_unexpected_error_in_link_counts_error():
    stats = handle_link("https://www.tumblr.com/mossyfern/4242", FakeTumblr(),
                        ExplodingBrain(), mstate(), cfg(), NOW)
    assert stats.errors == 1


def test_like_post_fetched_by_blog_and_id():
    s = State(secret="s", likes_since=SINCE)
    like = {"liked_timestamp": SINCE + 5, "blog_name": "mossyfern", "id_string": "5",
            "content": "garbage", "trail": "garbage"}
    t = FakeTumblr(likes=[like])
    stats = handle_likes(t, FakeBrain(), s, cfg(), NOW)
    assert t.get_post_calls == [("mossyfern", "5")]
    assert stats.published == 1
    assert t.reblogs[0][0].text == "mossyfern: hello"


def test_like_without_blog_or_id_skipped_and_cursor_moves():
    s = State(secret="s", likes_since=SINCE)
    t = FakeTumblr(likes=[{"liked_timestamp": SINCE + 5, "blog_name": "mossyfern"}, "junk"])
    stats = handle_likes(t, FakeBrain(), s, cfg(), NOW)
    assert stats.skipped == 2 and t.get_post_calls == []
    assert s.likes_since == SINCE + 5


def test_like_post_gone_is_skipped_and_cursor_moves():
    s = State(secret="s", likes_since=SINCE)
    like = {"liked_timestamp": SINCE + 5, "blog_name": "mossyfern", "id_string": "5"}
    t = FakeTumblr(likes=[like], post_errors={("mossyfern", "5"): TumblrError(404)})
    stats = handle_likes(t, FakeBrain(), s, cfg(), NOW)
    assert stats.skipped == 1 and s.likes_since == SINCE + 5


def test_non_dict_notification_skipped():
    s = mstate()
    t = FakeTumblr(notifications=["junk", None, notif(1)])
    stats = handle_mentions(t, FakeBrain(), s, cfg(), NOW)
    assert stats.skipped == 2 and stats.published == 1


def test_own_daily_cap_skips_remaining_mentions_as_handled():
    s = mstate()
    b = FakeBrain()
    t = FakeTumblr(notifications=[notif(i, tagger=f"t{i}", ts=SINCE + i) for i in range(1, 4)])
    c = Config(blog_name="ownblog", consumer_key="k", consumer_secret="s",
               oauth_token="t", oauth_secret="o", persona="p", daily_limit=1)
    stats = handle_mentions(t, b, s, c, NOW)
    assert (stats.seen, stats.published, stats.skipped) == (3, 1, 2)
    assert stats.stopped
    assert len(b.calls) == 1
    assert all(s.is_handled(s.key("notif", str(i))) for i in range(1, 4))


def test_claude_budget_exhausted_skips_mentions_as_handled():
    s = mstate()
    s.claude_calls_today = 3 * 30
    b = FakeBrain()
    t = FakeTumblr(notifications=[notif(1, ts=SINCE + 1), notif(2, tagger="x", ts=SINCE + 2)])
    stats = handle_mentions(t, b, s, cfg(), NOW)
    assert stats.skipped == 2 and stats.stopped and b.calls == []
    assert s.is_handled(s.key("notif", "1")) and s.is_handled(s.key("notif", "2"))


def test_own_daily_cap_defers_likes():
    s = State(secret="s", likes_since=SINCE, published_today=30)
    b = FakeBrain()
    stats = handle_likes(FakeTumblr(likes=load("likes.json")), b, s, cfg(), NOW)
    assert stats.stopped and b.calls == []
    assert s.likes_since == SINCE


def test_per_tagger_claude_budget_skips_mention():
    s = mstate()
    s.attempts_per_blog_today[s.key("blog", "mossyfern")] = 2 * 3
    b = FakeBrain()
    t = FakeTumblr(notifications=[notif(1)])
    stats = handle_mentions(t, b, s, cfg(), NOW)
    assert stats.skipped == 1 and b.calls == [] and t.get_post_calls == []
    assert s.is_handled(s.key("notif", "1"))


def test_mention_claude_calls_counted_per_tagger():
    s = mstate()
    t = FakeTumblr(notifications=[notif(1)])
    handle_mentions(t, FakeBrain(), s, cfg(), NOW)
    assert s.claude_calls_today == 1
    assert s.attempts_per_blog_today == {s.key("blog", "mossyfern"): 1}


RATE_LIMITED = LLMRateLimited("429")


def test_llm_rate_limit_stops_mentions_and_keeps_them_for_next_run():
    s = mstate()
    t = FakeTumblr(notifications=[notif(1, ts=SINCE + 1), notif(2, ts=SINCE + 2)])
    b = FakeBrain(exc=RATE_LIMITED)
    stats = handle_mentions(t, b, s, cfg(), NOW)
    assert stats.stopped
    assert len(b.calls) == 1  # no further LLM calls this run
    assert not s.is_handled(s.key("notif", "1"))
    assert not s.is_handled(s.key("notif", "2"))
    assert s.attempts == {}  # a rate limit is not a failed attempt
    b.exc = None
    handle_mentions(t, b, s, cfg(), NOW)
    assert s.is_handled(s.key("notif", "1")) and s.is_handled(s.key("notif", "2"))
    assert len(t.reblogs) == 2


def test_llm_rate_limit_stops_likes_without_moving_cursor():
    s = State(secret="s", likes_since=SINCE)
    likes = [
        {"liked_timestamp": SINCE + 5, "blog_name": "mossyfern", "id_string": "5"},
        {"liked_timestamp": SINCE + 6, "blog_name": "mossyfern", "id_string": "6"},
    ]
    t = FakeTumblr(likes=likes)
    b = FakeBrain(exc=RATE_LIMITED)
    stats = handle_likes(t, b, s, cfg(), NOW)
    assert stats.stopped
    assert len(b.calls) == 1
    assert s.likes_since == SINCE
    assert s.attempts == {}


def test_llm_rate_limit_in_link_mode_stops_without_draft():
    t = FakeTumblr()
    stats = handle_link("https://www.tumblr.com/someone/123", t, FakeBrain(exc=RATE_LIMITED),
                        State(secret="s"), cfg(), NOW)
    assert stats.stopped and t.notes == [] and t.reblogs == []


@pytest.mark.parametrize("exc", [LLMRateLimited("429"), LLMRejected("bad key")])
def test_repeated_llm_unavailable_runs_never_drop_mentions_or_spend_budgets(exc):
    # Small limits: tagger budget 2 x 1 = 2 calls, global budget 3 x 1 = 3 calls.
    small = cfg(per_blog_limit=1, daily_limit=1)
    s = mstate()
    t = FakeTumblr(notifications=[notif(1, ts=SINCE + 1), notif(2, ts=SINCE + 2, tagger="other")])
    b = FakeBrain(exc=exc)
    for run in range(8):
        stats = handle_mentions(t, b, s, small, NOW)
        assert stats.stopped
        assert len(b.calls) == run + 1  # one call per run, then stop
        assert not s.is_handled(s.key("notif", "1"))
        assert not s.is_handled(s.key("notif", "2"))
        assert s.claude_calls_today == 0
        assert s.attempts_per_blog_today == {}
        assert s.attempts == {}
    b.exc = None
    handle_mentions(t, b, s, small, NOW)
    assert s.is_handled(s.key("notif", "1")) and s.is_handled(s.key("notif", "2"))
    assert len(t.reblogs) == 1  # daily_limit=1: the second mention hits our own cap


@pytest.mark.parametrize("exc", [LLMRateLimited("429"), LLMRejected("bad key")])
def test_repeated_llm_unavailable_runs_keep_likes_pending(exc):
    s = State(secret="s", likes_since=SINCE)
    like = {"liked_timestamp": SINCE + 5, "blog_name": "mossyfern", "id_string": "5"}
    t = FakeTumblr(likes=[like])
    b = FakeBrain(exc=exc)
    for _ in range(4):
        assert handle_likes(t, b, s, cfg(daily_limit=1), NOW).stopped
    assert s.likes_since == SINCE
    assert s.attempts == {} and s.claude_calls_today == 0
    assert not s.is_handled(s.key("like", "mossyfern", "5"))


def _likes(n):
    return [
        {"blog_name": f"blog{i}", "id_string": str(500 + i), "liked_timestamp": SINCE + 10 + i}
        for i in range(n)
    ]


def test_likes_per_run_spreads_replies_over_runs():
    from dataclasses import replace

    s = mstate()
    t = FakeTumblr(likes=_likes(5))
    c = replace(cfg(), likes_per_run=2)
    stats = handle_likes(t, FakeBrain(), s, c, NOW)
    assert stats.published == 2 and stats.seen == 2
    assert s.likes_since == SINCE + 11
    handle_likes(t, FakeBrain(), s, c, NOW)
    handle_likes(t, FakeBrain(), s, c, NOW)
    assert [r[0].post_id for r in t.reblogs] == ["500", "501", "502", "503", "504"]
    assert s.likes_since == SINCE + 14


def test_likes_per_run_zero_means_no_cap_and_skips_do_not_count():
    from dataclasses import replace

    class SkipFirst(FakeBrain):
        def decide(self, ctx, **kwargs):
            self.calls.append(ctx)
            return Decision("skip", "", "r") if len(self.calls) == 1 else REPLY

    s = mstate()
    t = FakeTumblr(likes=_likes(3))
    handle_likes(t, SkipFirst(), s, replace(cfg(), likes_per_run=1), NOW)
    assert [r[0].post_id for r in t.reblogs] == ["501"]  # the skip did not use the slot
    s2 = mstate()
    t2 = FakeTumblr(likes=_likes(4))
    handle_likes(t2, FakeBrain(), s2, replace(cfg(), likes_per_run=0), NOW)
    assert len(t2.reblogs) == 4


class TaggedTumblr(FakeTumblr):
    def __init__(self, tagged=(), tagged_exc=None, **kw):
        super().__init__(**kw)
        self._tagged = list(tagged)
        self.tagged_exc = tagged_exc
        self.tagged_calls = []

    def tagged(self, tag):
        self.tagged_calls.append(tag)
        if self.tagged_exc:
            raise self.tagged_exc
        return self._tagged


def tcfg(**kw):
    from dataclasses import replace

    return replace(cfg(**kw), trigger_tag="calltag")


def tpost(blog, post_id, ts=SINCE + 10):
    return {"blog_name": blog, "id_string": post_id, "timestamp": ts}


def tstate():
    return State(secret="s", tagged_since=SINCE)


def test_tagged_posts_answered_like_mentions_by_author():
    from charbot.handlers import handle_tagged

    s = tstate()
    t = TaggedTumblr(tagged=[tpost("bee", "2", SINCE + 20), tpost("ant", "1", SINCE + 10)])
    b = FakeBrain()
    stats = handle_tagged(t, b, s, tcfg(), NOW)
    assert t.tagged_calls == ["calltag"]
    assert [r[0].post_id for r in t.reblogs] == ["1", "2"]  # oldest first
    assert stats.seen == 2 and stats.published == 2
    _, kw = b.calls[0]
    assert kw["trigger"] == "mention_post" and kw["tagger"] == "ant" and kw["tagger_is_author"]
    # answered once only
    stats = handle_tagged(t, b, s, tcfg(), NOW)
    assert stats.seen == 0 and len(t.reblogs) == 2


def test_tagged_skips_old_own_and_malformed_and_respects_per_blog_limit():
    from charbot.handlers import handle_tagged

    s = tstate()
    t = TaggedTumblr(tagged=[
        tpost("old", "1", SINCE - 5),
        tpost("ownblog", "2"),
        {"blog_name": "x"}, "junk",
        tpost("spam", "3"), tpost("spam", "4"), tpost("spam", "5"),
    ])
    stats = handle_tagged(t, FakeBrain(), s, tcfg(per_blog_limit=2), NOW)
    assert [r[0].post_id for r in t.reblogs] == ["3", "4"]
    assert stats.skipped == 3  # 2 malformed, third spam post
    assert stats.seen == 3  # only the spam posts are queued; own post ignored


def test_tagged_off_without_tag_and_first_run_only_sets_cursor():
    from charbot.handlers import handle_tagged

    t = TaggedTumblr(tagged=[tpost("ant", "1")])
    s = State(secret="s")
    assert handle_tagged(t, FakeBrain(), s, cfg(), NOW).seen == 0
    assert t.tagged_calls == [] and s.tagged_since is None
    handle_tagged(t, FakeBrain(), s, tcfg(), NOW)
    assert s.tagged_since == NOW and t.tagged_calls == []


def test_tagged_fetch_error_and_llm_stop():
    from charbot.handlers import handle_tagged

    s = tstate()
    stats = handle_tagged(TaggedTumblr(tagged_exc=TumblrError(500)), FakeBrain(), s, tcfg(), NOW)
    assert stats.errors == 1
    t = TaggedTumblr(tagged=[tpost("ant", "1")])
    stats = handle_tagged(t, FakeBrain(exc=LLMRateLimited("q")), s, tcfg(), NOW)
    assert stats.stopped and t.reblogs == []
    stats = handle_tagged(t, FakeBrain(), s, tcfg(), NOW)
    assert [r[0].post_id for r in t.reblogs] == ["1"]


def reb(i, frm="lnefha", added="tamam abla", root="900", ts=SINCE + 10, target="ownblog"):
    return {"id": i, "type": "reblog", "timestamp": ts, "from_tumblelog_name": frm,
            "post_id": str(700 + i), "added_text": added, "target_tumblelog_name": target,
            "target_post_id": "800", "target_root_post_id": root}


def cstate():
    return State(secret="s", conversations_since=SINCE)


def test_conversation_answers_reblog_with_text_by_reblogging_it():
    from charbot.handlers import handle_conversations

    s = cstate()
    t = FakeTumblr(notifications=[reb(2, ts=SINCE + 20, frm="bee"), reb(1)])
    b = FakeBrain()
    stats = handle_conversations(t, b, s, cfg(), NOW)
    assert [(r[0].blog_name, r[0].post_id) for r in t.reblogs] == [("lnefha", "701"), ("bee", "702")]
    assert stats.published == 2
    _, kw = b.calls[0]
    assert kw["trigger"] == "conversation" and kw["tagger"] == "lnefha" and kw["tagger_is_author"]
    assert handle_conversations(t, b, s, cfg(), NOW).seen == 0  # each reblog answered once


def test_conversation_ignores_plain_own_foreign_and_old_reblogs():
    from charbot.handlers import handle_conversations

    s = cstate()
    t = FakeTumblr(notifications=[
        reb(1, added=""), reb(2, added="  "), reb(3, frm="ownblog"),
        reb(4, target="someoneelse"), reb(5, ts=SINCE - 1),
        {"id": 6, "type": "like", "timestamp": SINCE + 10}, "junk",
    ])
    stats = handle_conversations(t, FakeBrain(), s, cfg(), NOW)
    assert t.reblogs == [] and stats.seen == 0


def test_conversation_caps_replies_per_person_per_thread():
    from charbot.handlers import MAX_THREAD_REPLIES, handle_conversations

    s = cstate()
    notes = [reb(i, root="900", ts=SINCE + 10 + i) for i in range(1, 5)]
    notes.append(reb(9, root="901", ts=SINCE + 30))
    t = FakeTumblr(notifications=notes)
    stats = handle_conversations(t, FakeBrain(), s, cfg(per_blog_limit=10), NOW)
    assert len(t.reblogs) == MAX_THREAD_REPLIES + 1  # the cap in thread 900, one in 901
    assert stats.skipped == 4 - MAX_THREAD_REPLIES


def test_conversation_skip_does_not_use_a_thread_slot():
    from charbot.handlers import handle_conversations

    class SkipFirst(FakeBrain):
        def decide(self, ctx, **kwargs):
            self.calls.append(ctx)
            return Decision("skip", "", "r") if len(self.calls) == 1 else REPLY

    s = cstate()
    t = FakeTumblr(notifications=[reb(i, ts=SINCE + 10 + i) for i in range(1, 4)])
    handle_conversations(t, SkipFirst(), s, cfg(per_blog_limit=10), NOW)
    assert [r[0].post_id for r in t.reblogs] == ["702", "703"]


def test_conversation_first_run_sets_cursor_and_errors_counted():
    from charbot.handlers import handle_conversations

    s = State(secret="s")
    t = FakeTumblr(notifications=[reb(1)])
    handle_conversations(t, FakeBrain(), s, cfg(), NOW)
    assert s.conversations_since == NOW and t.reblogs == []
    stats = handle_conversations(FakeTumblr(list_exc=TumblrError(500)), FakeBrain(), cstate(), cfg(), NOW)
    assert stats.errors == 1


def tr_time(hour, minute=0):
    from datetime import datetime, timedelta, timezone

    return int(datetime(2026, 12, 3, hour, minute, tzinfo=timezone(timedelta(hours=3))).timestamp())


class OrigTumblr(FakeTumblr):
    def __init__(self, exc=None):
        super().__init__()
        self.created = []
        self.exc = exc

    def create_post(self, text, tags=()):
        if self.exc:
            raise self.exc
        self.created.append((text, tags))
        return "5"


class OrigBrain:
    def __init__(self, decision=None, exc=None):
        self.decision = decision or Decision("reply", "pencereden bakıyorum", "ok", ("sokak",))
        self.exc = exc
        self.calls = 0
        self.occasion_flags = []
        self.flags = []

    def write_original(self, occasion=False, roundup=False, invite_asks=False):
        self.calls += 1
        self.occasion_flags.append(occasion)
        self.flags.append((occasion, roundup, invite_asks))
        if self.exc:
            raise self.exc
        return self.decision


def ocfg(per_day=2, **kw):
    from dataclasses import replace

    return replace(cfg(**kw), original_posts_per_day=per_day, reblog_tags=("sig",))


def test_original_posts_spread_over_the_day():
    from charbot.handlers import handle_original

    s = State(secret="s")
    t, b = OrigTumblr(), OrigBrain()
    assert handle_original(t, b, s, ocfg(), tr_time(9, 55)).seen == 0  # before the window
    stats = handle_original(t, b, s, ocfg(), tr_time(10, 5))
    assert stats.published == 1 and t.created == [("pencereden bakıyorum", ("sig", "sokak"))]
    assert s.originals_today == 1 and s.published_today == 1 and s.claude_calls_today == 1
    assert handle_original(t, b, s, ocfg(), tr_time(14)).seen == 0  # gap is 6.5 h for 2/day
    assert handle_original(t, b, s, ocfg(), tr_time(16, 40)).published == 1
    assert handle_original(t, b, s, ocfg(), tr_time(22, 59)).seen == 0  # daily count reached
    assert b.calls == 2
    assert b.occasion_flags == [True, False]  # only the day's first post marks a special day


def test_original_off_by_default_and_respects_publish_cap():
    from charbot.handlers import handle_original

    t, b = OrigTumblr(), OrigBrain()
    assert handle_original(t, b, State(secret="s"), cfg(), tr_time(12)).seen == 0
    s = State(secret="s", published_today=30)
    assert handle_original(t, b, s, ocfg(daily_limit=30), tr_time(12)).seen == 0
    assert b.calls == 0


def test_original_skip_waits_a_gap_and_llm_errors():
    from charbot.handlers import handle_original

    s = State(secret="s")
    t = OrigTumblr()
    stats = handle_original(t, OrigBrain(Decision("skip", "", "r")), s, ocfg(), tr_time(11))
    assert stats.skipped == 1 and s.last_original_at == tr_time(11) and t.created == []
    assert handle_original(t, OrigBrain(), s, ocfg(), tr_time(12)).seen == 0
    s2 = State(secret="s")
    stats = handle_original(t, OrigBrain(exc=LLMRateLimited("q")), s2, ocfg(), tr_time(12))
    assert stats.stopped and s2.claude_calls_today == 0 and s2.last_original_at is None
    stats = handle_original(t, OrigBrain(exc=LLMError("x")), s2, ocfg(), tr_time(12))
    assert stats.errors == 1 and not stats.stopped


def test_original_tumblr_rejection_refunds_publish():
    from charbot.handlers import handle_original

    s = State(secret="s")
    stats = handle_original(OrigTumblr(exc=TumblrError(400)), OrigBrain(), s, ocfg(), tr_time(12))
    assert stats.errors == 1 and s.published_today == 0 and s.originals_today == 0
    s2 = State(secret="s")
    stats = handle_original(OrigTumblr(exc=TumblrError(403, 8023)), OrigBrain(), s2, ocfg(), tr_time(12))
    assert stats.stopped


def ask(i, text="keyfim yok", name="Anonymous", url=None, ts=SINCE + 10):
    return {"id_string": str(600 + i), "timestamp": ts, "asking_name": name, "asking_url": url,
            "content": [{"type": "text", "text": text}], "layout": [{"type": "ask", "blocks": [0]}]}


class AskTumblr(FakeTumblr):
    def __init__(self, inbox=(), answer_exc=None, **kw):
        super().__init__(**kw)
        self.inbox = list(inbox)
        self.answers = []
        self.answer_exc = answer_exc

    def asks(self):
        if self.list_exc:
            raise self.list_exc
        return self.inbox

    def answer_ask(self, a, text, tags=()):
        if self.answer_exc:
            raise self.answer_exc
        self.answers.append((a["id_string"], text, tags))
        self.inbox.remove(a)


class AskBrain(FakeBrain):
    def __init__(self, decision=REPLY, **kw):
        super().__init__(**kw)
        self.decision = decision

    def decide(self, ctx, **kwargs):
        self.calls.append((ctx, kwargs))
        if self.exc:
            raise self.exc
        return self.decision


def test_asks_answered_oldest_first_with_asker_label():
    from charbot.handlers import handle_asks

    s = State(secret="s")
    t = AskTumblr(inbox=[ask(2, "ikinci", ts=SINCE + 20),
                         ask(1, "birinci", name="bee", url="https://bee.tumblr.com/")])
    b = AskBrain()
    stats = handle_asks(t, b, s, cfg(), NOW)
    assert [a[0] for a in t.answers] == ["601", "602"] and stats.published == 2
    ctx, kw = b.calls[0]
    assert ctx.text == "bee: birinci" and kw["trigger"] == "ask" and kw["tagger"] == "bee"
    ctx, kw = b.calls[1]
    assert ctx.text == "anonim: ikinci" and kw["tagger"] is None
    assert s.published_today == 2 and s.claude_calls_today == 2


def test_ask_skip_stays_in_inbox_once_and_sensitive_becomes_draft_note():
    from charbot.handlers import handle_asks

    s = State(secret="s")
    t = AskTumblr(inbox=[ask(1)])
    handle_asks(t, AskBrain(Decision("skip", "", "r")), s, cfg(), NOW)
    b = AskBrain()
    assert handle_asks(t, b, s, cfg(), NOW).seen == 0 and b.calls == []  # not asked again
    t2 = AskTumblr(inbox=[ask(2, "çok kötüyüm")])
    stats = handle_asks(t2, AskBrain(Decision("sensitive", "ay kuzum", "heavy")), State(secret="s"), cfg(), NOW)
    assert stats.drafted == 1 and t2.answers == []
    assert "çok kötüyüm" in t2.notes[0] and "ay kuzum" in t2.notes[0]


def test_asks_respect_limits_and_ignore_non_asks():
    from charbot.handlers import handle_asks

    s = State(secret="s", published_today=30)
    t = AskTumblr(inbox=[ask(1), {"id_string": "9", "layout": []}, "junk"])
    stats = handle_asks(t, AskBrain(), s, cfg(daily_limit=30), NOW)
    assert stats.stopped and t.answers == []
    assert not s.is_handled(s.key("ask", "601"))  # waits for the next day
    s2 = State(secret="s")
    named = [ask(i, name="bee", url="https://bee.tumblr.com/", ts=SINCE + i) for i in range(1, 5)]
    t2 = AskTumblr(inbox=named)
    handle_asks(t2, AskBrain(), s2, cfg(per_blog_limit=2), NOW)
    assert len(t2.answers) == 2
    assert not s2.is_handled(s2.key("ask", "603"))  # left in the inbox, not dropped
    s2.roll_day("next-day")
    handle_asks(t2, AskBrain(), s2, cfg(per_blog_limit=2), NOW)
    assert [a[0] for a in t2.answers] == ["601", "602", "603", "604"]


def test_ask_errors():
    from charbot.handlers import handle_asks

    assert handle_asks(AskTumblr(list_exc=TumblrError(500)), AskBrain(), State(secret="s"), cfg(), NOW).errors == 1
    s = State(secret="s")
    t = AskTumblr(inbox=[ask(1)])
    stats = handle_asks(t, AskBrain(exc=LLMRateLimited("q")), s, cfg(), NOW)
    assert stats.stopped and s.claude_calls_today == 0
    stats = handle_asks(t, AskBrain(), s, cfg(), NOW)
    assert stats.published == 1  # retried next run
    s2 = State(secret="s")
    t2 = AskTumblr(inbox=[ask(1)], answer_exc=TumblrError(400))
    stats = handle_asks(t2, AskBrain(), s2, cfg(), NOW)
    assert stats.errors == 1 and s2.published_today == 0
    assert handle_asks(t2, AskBrain(), s2, cfg(), NOW).seen == 0  # never retried


def test_original_and_ask_use_their_own_signature_tags():
    from dataclasses import replace

    from charbot.handlers import handle_asks, handle_original

    t, b = OrigTumblr(), OrigBrain()
    handle_original(t, b, State(secret="s"),
                    replace(ocfg(), original_tags=("pencere", "ortak")), tr_time(12))
    assert t.created == [("pencereden bakıyorum", ("pencere", "ortak", "sokak"))]
    at = AskTumblr(inbox=[ask(1)])
    handle_asks(at, AskBrain(Decision("reply", "cevap", "ok", ("çay",))), State(secret="s"),
                replace(cfg(), reblog_tags=("sig",), ask_tags=("soru", "ortak")), NOW)
    assert at.answers == [("601", "cevap", ("soru", "ortak", "çay"))]
    at2 = AskTumblr(inbox=[ask(1)])
    handle_asks(at2, AskBrain(Decision("reply", "cevap", "ok", ())), State(secret="s"),
                replace(cfg(), reblog_tags=("sig",)), NOW)
    assert at2.answers == [("601", "cevap", ("sig",))]  # falls back to the reblog tags


def test_original_flags_roundup_on_sundays_and_invitations_on_some_days():
    from datetime import datetime, timedelta, timezone

    from charbot.handlers import handle_original

    def at(day, hour):
        return int(datetime(2026, 12, day, hour, tzinfo=timezone(timedelta(hours=3))).timestamp())

    b = OrigBrain()
    s = State(secret="s")
    handle_original(OrigTumblr(), b, s, ocfg(), at(6, 10))  # Sunday, first post
    handle_original(OrigTumblr(), b, s, ocfg(), at(6, 17))  # Sunday, last post
    s2 = State(secret="s")
    handle_original(OrigTumblr(), b, s2, ocfg(), at(8, 10))  # Tuesday, first post
    handle_original(OrigTumblr(), b, s2, ocfg(), at(8, 17))
    assert b.flags == [(True, False, False), (False, True, False),
                       (True, False, "asks"), (False, False, False)]


def test_invitation_kinds_by_day():
    from datetime import datetime, timedelta, timezone

    from charbot.handlers import invitation

    tr = timezone(timedelta(hours=3))
    assert invitation(datetime(2026, 12, 8, 10, tzinfo=tr)) == "asks"  # Tuesday
    assert invitation(datetime(2026, 12, 12, 10, tzinfo=tr)) == "fal"  # Saturday
    assert invitation(datetime(2026, 12, 15, 10, tzinfo=tr)) == "newyear"
    assert invitation(datetime(2026, 12, 19, 10, tzinfo=tr)) == "newyear"


class AdultTumblr(FakeTumblr):
    def get_post(self, blog, post_id):
        post = super().get_post(blog, post_id)
        post["tags"] = ["nsfw"]
        return post


def test_adult_posts_never_reach_the_model_or_the_budgets():
    s = mstate()
    b = FakeBrain()
    t = AdultTumblr(notifications=[load("notif_mention_post.json")], likes=load("likes.json"))
    stats = handle_mentions(t, b, s, cfg(), NOW)
    assert stats.skipped == 1 and stats.published == 0
    assert s.is_handled(s.key("notif", "9001"))  # not retried
    stats = handle_likes(t, b, s, cfg(), NOW)
    assert stats.skipped == 2 and t.reblogs == []
    assert b.calls == [] and s.claude_calls_today == 0 and s.published_today == 0


def test_adult_post_in_link_mode_leaves_a_note_instead():
    b = FakeBrain()
    t = AdultTumblr()
    stats = handle_link("https://www.tumblr.com/mossyfern/4243", t, b, mstate(), cfg(), NOW)
    assert stats.drafted == 1 and t.reblogs == [] and "yetişkin" in t.notes[0]
    assert b.calls == []


def test_adult_asks_are_skipped_without_a_model_call():
    from charbot.handlers import handle_asks

    s = State(secret="s")
    t = AskTumblr(inbox=[ask(1, "onlyfans hesabın var mı")])
    b = AskBrain()
    stats = handle_asks(t, b, s, cfg(), NOW)
    assert stats.skipped == 1 and b.calls == [] and t.answers == []
    assert s.claude_calls_today == 0
    assert handle_asks(t, b, s, cfg(), NOW).seen == 0  # handled, not asked again


# Real pair seen live: a comment made at this time had this reply id.
LIVE_TS, LIVE_ID = 1796387028.467376, "835072324762058752"


def test_reply_id_candidates_cover_the_live_id():
    from charbot.handlers import reply_id_candidates

    got = reply_id_candidates(LIVE_TS)
    assert LIVE_ID in got and len(got) == 16 and len(set(got)) == 16
    assert reply_id_candidates(1796387072.937664)[7] == "835072371392233472"


def comment_notif(i=1, who="bee", text="çay mı kahve mi", ts=SINCE + 10, **extra):
    n = {"id": str(700 + i), "type": "reply", "timestamp": ts, "from_tumblelog_name": who,
         "from_tumblelog_uuid": f"t:{who}", "target_post_id": "55", "target_tumblelog_name": "ownblog",
         "reblog_key": "rk55", "reply_text": text}
    n.update(extra)
    return n


class CommentTumblr(FakeTumblr):
    def __init__(self, notes=(), real_id=LIVE_ID, notes_ts=LIVE_TS, reply_exc=None, **kw):
        super().__init__(notifications=notes, **kw)
        self.real_id, self.notes_ts, self.reply_exc = real_id, notes_ts, reply_exc
        self.replies = []  # successful ones
        self.tries = 0
        self.notes_calls = 0

    def reply_notes(self, blog, post_id):
        self.notes_calls += 1
        return [{"type": "reply", "blog_name": "someone", "timestamp": self.notes_ts - 50},
                {"type": "reply", "blog_name": "Bee", "timestamp": self.notes_ts}]

    def reply(self, blog, post_id, key, text, parent_reply_id=None, target_reply_id=None,
              formatting=None):
        self.tries += 1
        if self.reply_exc:
            raise self.reply_exc
        if parent_reply_id is not None and parent_reply_id != self.real_id:
            raise TumblrError(404)
        self.replies.append((blog, post_id, key, text, parent_reply_id, formatting))
        return "999"


def comstate():
    return State(secret="s", comments_since=SINCE)


def test_comments_first_run_only_sets_cursor():
    from charbot.handlers import handle_comments

    s = State(secret="s")
    t = CommentTumblr([comment_notif()])
    assert handle_comments(t, FakeBrain(), s, cfg(), NOW).seen == 0
    assert s.comments_since == NOW and t.tries == 0


def test_comment_answered_in_its_own_thread_then_in_the_same_thread():
    from charbot.handlers import handle_comments

    s, b = comstate(), FakeBrain()
    notif_ts = int(LIVE_TS)
    t = CommentTumblr([comment_notif(1, ts=notif_ts)])
    stats = handle_comments(t, b, s, cfg(), notif_ts + 60)
    assert stats.published == 1 and len(t.replies) == 1
    blog, post_id, key, text, parent, formatting = t.replies[0]
    assert (blog, post_id, key, text, parent) == ("ownblog", "55", "rk55", "nice", LIVE_ID)
    ctx, kw = b.calls[0]
    assert ctx.post_id == "55" and kw["trigger"] == "comment" and kw["tagger"] == "bee"
    assert kw["reply_text"] == "çay mı kahve mi" and kw["tagger_is_author"] is False
    assert s.published_today == 1 and s.claude_calls_today == 1
    # the same person again on the same post: straight into the known thread (the
    # notes are read once, only to show the bot what it already said there)
    t2 = CommentTumblr([comment_notif(2, ts=notif_ts + 30)], notes_ts=0)
    handle_comments(t2, b, s, cfg(), notif_ts + 90)
    assert t2.replies[0][4] == LIVE_ID and t2.tries == 1 and t2.notes_calls == 1
    assert handle_comments(t2, b, s, cfg(), notif_ts + 99).seen == 0  # not answered twice


def test_comment_falls_back_to_a_plain_mention_when_its_id_is_not_found():
    from charbot.handlers import handle_comments

    s = comstate()
    t = CommentTumblr([comment_notif(ts=int(LIVE_TS))], real_id="nope")
    assert handle_comments(t, FakeBrain(), s, cfg(), int(LIVE_TS) + 60).published == 1
    assert t.tries == 17  # 16 refused ids, nothing posted, then the plain comment
    _, _, _, text, parent, formatting = t.replies[0]
    assert parent is None and text == "@bee nice"
    assert formatting == [{"type": "mention", "start": 0, "end": 4, "blog": {"uuid": "t:bee"}}]
    assert s.thread_roots == {}


def test_comments_skipped_own_community_foreign_adult_and_after_three_in_a_thread():
    from charbot.handlers import handle_comments

    s, b = comstate(), FakeBrain()
    notes = [comment_notif(1, who="ownblog"), comment_notif(2, community={"name": "x"}),
             comment_notif(3, target_tumblelog_name="other"), comment_notif(4, text="")]
    t = CommentTumblr(notes)
    assert handle_comments(t, b, s, cfg(), NOW).seen == 0 and b.calls == []
    t = CommentTumblr([comment_notif(5, text="onlyfans linkim biyoda")])
    assert handle_comments(t, b, s, cfg(), NOW).skipped == 1 and b.calls == []
    t = CommentTumblr([comment_notif(10 + i, ts=SINCE + 10 + i) for i in range(5)])
    stats = handle_comments(t, b, s, cfg(per_blog_limit=10), NOW)
    assert stats.published == 3 and stats.skipped == 2


def test_comment_skip_sensitive_and_errors():
    from charbot.handlers import handle_comments

    t = CommentTumblr([comment_notif()])
    s = comstate()
    stats = handle_comments(t, AskBrain(Decision("skip", "", "r")), s, cfg(), NOW)
    assert stats.skipped == 1 and t.tries == 0
    t = CommentTumblr([comment_notif()])
    stats = handle_comments(t, AskBrain(Decision("sensitive", "ay kuzum", "heavy")), comstate(), cfg(), NOW)
    assert stats.drafted == 1 and t.tries == 0 and "ay kuzum" in t.notes[0]
    # refused (4xx): nothing was posted, so it is tried again in later runs, then given up
    s = comstate()
    t = CommentTumblr([comment_notif()], reply_exc=TumblrError(400))
    stats = handle_comments(t, FakeBrain(), s, cfg(), NOW)
    assert stats.errors == 1 and s.published_today == 0 and stats.refused == [400]
    assert "refused=400" in stats.summary("comments")
    assert t.tries == 2  # no id found: the plain comment, then once more without the link
    assert handle_comments(t, FakeBrain(), s, cfg(), NOW).seen == 1
    assert handle_comments(t, FakeBrain(), s, cfg(), NOW).seen == 1
    assert handle_comments(t, FakeBrain(), s, cfg(), NOW).seen == 0  # given up after 3
    # forbidden on this post: not tried again
    s = comstate()
    t = CommentTumblr([comment_notif()], reply_exc=TumblrError(403))
    assert handle_comments(t, FakeBrain(), s, cfg(), NOW).refused == [403]
    assert handle_comments(t, FakeBrain(), s, cfg(), NOW).seen == 0
    # a server error might have posted it: never repeated
    s = comstate()
    t = CommentTumblr([comment_notif()], reply_exc=TumblrError(500))
    handle_comments(t, FakeBrain(), s, cfg(), NOW)
    assert handle_comments(t, FakeBrain(), s, cfg(), NOW).seen == 0
    s = comstate()
    t = CommentTumblr([comment_notif()])
    stats = handle_comments(t, FakeBrain(exc=LLMRateLimited("q")), s, cfg(), NOW)
    assert stats.stopped and s.claude_calls_today == 0 and t.tries == 0


def test_likes_of_one_blog_are_spaced_out():
    from charbot.handlers import LIKE_BLOG_GAP

    likes = [{"blog_name": b, "id_string": str(600 + i), "liked_timestamp": SINCE + 10 + i}
             for i, b in enumerate(["bee", "bee", "ant", "Bee"])]
    s, t = mstate(), FakeTumblr(likes=likes)
    handle_likes(t, FakeBrain(), s, cfg(), NOW)
    assert [r[0].post_id for r in t.reblogs] == ["600", "602"]  # one per blog, others wait
    assert s.likes_since == SINCE + 10  # the cursor stays before the first waiting like
    handle_likes(t, FakeBrain(), s, cfg(), NOW + 60)
    assert len(t.reblogs) == 2  # still too soon
    handle_likes(t, FakeBrain(), s, cfg(), NOW + LIKE_BLOG_GAP)
    assert [r[0].post_id for r in t.reblogs] == ["600", "602", "601"]
    handle_likes(t, FakeBrain(), s, cfg(), NOW + 2 * LIKE_BLOG_GAP)
    assert [r[0].post_id for r in t.reblogs] == ["600", "602", "601", "603"]
    assert s.likes_since == SINCE + 13


def test_a_skipped_like_does_not_make_the_blog_wait():
    class SkipFirst(FakeBrain):
        def decide(self, ctx, **kwargs):
            self.calls.append(ctx)
            return Decision("skip", "", "r") if len(self.calls) == 1 else REPLY

    likes = [{"blog_name": "bee", "id_string": str(600 + i), "liked_timestamp": SINCE + 10 + i}
             for i in range(2)]
    t = FakeTumblr(likes=likes)
    handle_likes(t, SkipFirst(), mstate(), cfg(), NOW)
    assert [r[0].post_id for r in t.reblogs] == ["601"]


def test_bare_laughs_and_emoji_are_not_answered():
    from charbot.handlers import handle_comments, is_bare_reaction

    for text in ("Hahahaha", "ahahah 😂😂", "HAHAHA KDJSKS", "sjsjsj", "😭", "xd", "lol"):
        assert is_bare_reaction(text), text
    for text in ("Valla haklısın", "haha tamam da", "kek", "sus", "ay çok iyi"):
        assert not is_bare_reaction(text), text
    s, b = comstate(), FakeBrain()
    t = CommentTumblr([comment_notif(text="hahahah 😂")])
    stats = handle_comments(t, b, s, cfg(), NOW)
    assert stats.skipped == 1 and not b.calls and t.tries == 0 and s.claude_calls_today == 0



def test_plain_comment_sent_without_the_mention_link_when_refused_with_it():
    from charbot.handlers import handle_comments

    class LinkRefused(CommentTumblr):
        def reply(self, blog, post_id, key, text, parent_reply_id=None, target_reply_id=None,
                  formatting=None):
            if formatting:
                self.tries += 1
                raise TumblrError(400)
            return super().reply(blog, post_id, key, text, parent_reply_id, target_reply_id,
                                 formatting)

    s = comstate()
    t = LinkRefused([comment_notif(ts=int(LIVE_TS))], real_id="nope")
    assert handle_comments(t, FakeBrain(), s, cfg(), int(LIVE_TS) + 60).published == 1
    assert t.replies[0][3] == "@bee nice" and t.replies[0][5] is None


def test_mention_in_a_comment_is_answered_once():
    """Tumblr sends a comment that @mentions the bot twice: as "reply" and "note_mention"."""
    from charbot.handlers import COMMENT_TYPES, handle_comments, handle_mentions

    reply = comment_notif(text="@ownblog çay var mı")
    mention = dict(reply, id="900", type="note_mention",
                   formatting=[{"type": "mention", "start": 0, "end": 8}])
    s = State(secret="s", comments_since=SINCE, notifications_since=SINCE)
    t = CommentTumblr([reply, mention])
    t.notifications = lambda types, since=None: [n for n in (reply, mention) if n["type"] in types]
    assert COMMENT_TYPES == ["reply"]
    assert handle_comments(t, FakeBrain(), s, cfg(), NOW).published == 1
    stats = handle_mentions(t, FakeBrain(), s, cfg(), NOW)
    assert stats.published == 0 and stats.skipped == 1 and len(t.replies) == 1 and not t.reblogs


def test_one_persons_burst_is_spaced_and_capped_per_hour(pacing):
    from charbot.handlers import PERSON_GAP, PERSON_HOURLY_MAX, handle_conversations

    s = cstate()
    burst = [reb(i, root=str(900 + i), ts=NOW - 60 + i) for i in range(1, 9)]
    other = reb(20, frm="bee", root="990", ts=NOW - 30)
    t = FakeTumblr(notifications=[*burst, other])
    run = lambda at: handle_conversations(t, FakeBrain(), s, cfg(per_blog_limit=50), at)
    run(NOW)
    # one answer to the busy person; someone else is not held up by them
    assert [r[0].blog_name for r in t.reblogs] == ["lnefha", "bee"]
    run(NOW + 60)
    assert len(t.reblogs) == 2  # still within the gap: the rest wait
    for k in range(1, PERSON_HOURLY_MAX + 2):
        run(NOW + k * PERSON_GAP)
    # PERSON_GAP apart, at most PERSON_HOURLY_MAX in any hour
    assert [r[0].post_id for r in t.reblogs if r[0].blog_name == "lnefha"] == [
        str(701 + i) for i in range(PERSON_HOURLY_MAX)]
    stats = run(NOW + 60 * 60)
    # the rest waited more than an hour: dropped, not answered late
    assert stats.skipped == 8 - PERSON_HOURLY_MAX and stats.published == 0
    assert run(NOW + 2 * 60 * 60).seen == 0


def test_old_item_from_a_quiet_person_is_still_answered(pacing):
    s = State(secret="s", notifications_since=NOW - 4 * 60 * 60)
    t = FakeTumblr(notifications=[notif(1, ts=NOW - 3 * 60 * 60)])
    handle_mentions(t, FakeBrain(), s, cfg(), NOW)
    assert len(t.reblogs) == 1  # e.g. after a pause in runs: no burst, nothing dropped


def test_waiting_for_a_person_does_not_count_as_seen_or_failed(pacing):
    s = mstate()
    t = FakeTumblr(notifications=[notif(1, ts=NOW - 10), notif(2, ts=NOW - 5)])
    handle_mentions(t, FakeBrain(), s, cfg(), NOW)
    stats = handle_mentions(t, FakeBrain(), s, cfg(), NOW + 60)
    assert len(t.reblogs) == 1 and stats.seen == 0 and s.attempts == {}


def test_a_skip_does_not_make_the_person_wait(pacing):
    from charbot.handlers import handle_conversations

    class SkipFirst(FakeBrain):
        def decide(self, ctx, **kwargs):
            self.calls.append(ctx)
            return Decision("skip", "", "r") if len(self.calls) == 1 else REPLY

    s = cstate()
    t = FakeTumblr(notifications=[reb(i, root=str(900 + i), ts=NOW - 10 + i) for i in (1, 2)])
    handle_conversations(t, SkipFirst(), s, cfg(), NOW)
    assert [r[0].post_id for r in t.reblogs] == ["702"]


def test_comments_from_one_person_are_spaced(pacing):
    from charbot.handlers import PERSON_GAP, handle_comments

    s = comstate()
    t = CommentTumblr([comment_notif(1, ts=NOW - 20), comment_notif(2, ts=NOW - 10)])
    handle_comments(t, FakeBrain(), s, cfg(), NOW)
    handle_comments(t, FakeBrain(), s, cfg(), NOW + 60)
    assert t.tries == 1
    handle_comments(t, FakeBrain(), s, cfg(), NOW + PERSON_GAP)
    assert t.tries == 2


def test_liked_post_older_than_a_year_is_skipped_not_answered():
    from charbot.handlers import MAX_LIKED_POST_AGE

    class OldTumblr(FakeTumblr):
        def get_post(self, blog, post_id):
            post = make_post(blog, post_id)
            post["timestamp"] = NOW - MAX_LIKED_POST_AGE - 1 if post_id == "600" else NOW - 5
            return post

    likes = [{"blog_name": b, "id_string": str(600 + i), "liked_timestamp": SINCE + 10 + i}
             for i, b in enumerate(["bee", "ant"])]
    s, t = mstate(), OldTumblr(likes=likes)
    b = FakeBrain()
    stats = handle_likes(t, b, s, cfg(), NOW)
    assert [r[0].post_id for r in t.reblogs] == ["601"] and len(b.calls) == 1
    assert stats.skipped == 1 and s.likes_since == SINCE + 11


def test_quiet_hours_are_night_in_turkey():
    from datetime import datetime, timezone

    from charbot.handlers import is_quiet_hour

    at = lambda h, m=0: int(datetime(2026, 12, 6, h, m, tzinfo=timezone.utc).timestamp())
    # Turkey is UTC+3: 01:00-07:59 local is 22:00-04:59 UTC
    assert not is_quiet_hour(at(21, 59)) and is_quiet_hour(at(22, 0))
    assert is_quiet_hour(at(4, 59)) and not is_quiet_hour(at(5, 0))


def test_notifications_are_read_back_to_the_cursor():
    from charbot.handlers import handle_conversations

    seen_since = []

    class T(FakeTumblr):
        def notifications(self, types, since=None):
            seen_since.append(since)
            return self._notifications

    handle_conversations(T(notifications=[reb(1)]), FakeBrain(), cstate(), cfg(), NOW)
    assert seen_since == [SINCE]


def test_reply_with_follow_up_days_schedules_one_check_in_per_person():
    class EventBrain(FakeBrain):
        def decide(self, ctx, **kwargs):
            self.calls.append((ctx, kwargs))
            return Decision("reply", "hayırlı olsun", "ok", (), 3)

    s = mstate()
    t = FakeTumblr(notifications=[notif(1), notif(2)])
    handle_mentions(t, EventBrain(), s, cfg(), NOW)
    assert len(t.reblogs) == 2
    assert s.pending == [{"kind": "followup", "post": "1", "due": NOW + 3 * 86400}]


def test_liked_post_with_reblogs_off_is_answered_as_a_comment():
    from charbot.brain import Decision

    class NoReblogTumblr(FakeTumblr):
        def __init__(self, **kw):
            super().__init__(**kw)
            self.replies = []

        def get_post(self, blog, post_id):
            post = make_post(blog, post_id)
            if post_id == "700":
                post["can_reblog"] = False
                post["interactability_reblog"] = "noone"
            return post

        def reply(self, blog, post_id, key, text, **kw):
            self.replies.append((blog, post_id, key, text))
            return "r1"

    class LongBrain(FakeBrain):
        def decide(self, ctx, **kwargs):
            self.calls.append((ctx, kwargs))
            return Decision("reply", "Çok güzel olmuş.\n\n" + "a" * 470, "r")

    likes = [{"blog_name": b, "id_string": str(700 + i), "liked_timestamp": SINCE + 10 + i}
             for i, b in enumerate(["bee", "ant"])]
    s, t = mstate(), NoReblogTumblr(likes=likes)
    stats = handle_likes(t, LongBrain(), s, cfg(), NOW)
    assert t.replies == [("bee", "700", "rk", "Çok güzel olmuş.")]
    assert [r[0].post_id for r in t.reblogs] == ["701"]
    assert stats.published == 2 and s.published_today == 2


def test_reblogs_off_sensitive_like_becomes_a_draft_note():
    from charbot.brain import Decision

    class NoReblogTumblr(FakeTumblr):
        def get_post(self, blog, post_id):
            return make_post(blog, post_id) | {"can_reblog": False}

        def reply(self, *a, **kw):
            raise AssertionError("must not comment")

    class SensitiveBrain(FakeBrain):
        def decide(self, ctx, **kwargs):
            return Decision("sensitive", "geçmiş olsun", "illness")

    s = mstate()
    t = NoReblogTumblr(likes=[{"blog_name": "bee", "id_string": "9", "liked_timestamp": SINCE + 10}])
    stats = handle_likes(t, SensitiveBrain(), s, cfg(), NOW)
    assert stats.drafted == 1 and t.reblogs == []
    assert "illness" in t.notes[0] and "geçmiş olsun" in t.notes[0]


def test_clip_reply_cuts_after_a_whole_sentence():
    from charbot.actions import clip_reply
    assert clip_reply("kısa\n\nmetin") == "kısa metin"
    long = "Bir cümle burada bitti. " + "kelime " * 80
    assert clip_reply(long, 40) == "Bir cümle burada bitti."
    assert clip_reply("kelime " * 30, 20) == "kelime kelime"

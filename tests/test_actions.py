from pathlib import Path

import pytest

from charbot.actions import OwnDailyLimit, RunStats, StopRun, act
from charbot.brain import Decision, LLMError, LLMRateLimited, LLMRejected
from charbot.config import Config
from charbot.npf import Mention
from charbot.posts import PostContext
from charbot.state import State
from charbot.tumblr_client import TumblrError

NOW = 1_700_000_000


class FakeTumblr:
    def __init__(self, reblog_exc=None, note_exc=None, bot_state=None):
        self.reblogs = []
        self.notes = []
        self.reblog_exc = reblog_exc
        self.note_exc = note_exc
        self.bot_state = bot_state
        self.published_at_post = None

    def reblog(self, parent, content, state, tags=()):
        if self.bot_state is not None:
            self.published_at_post = self.bot_state.published_today
        if self.reblog_exc:
            raise self.reblog_exc
        self.reblogs.append((parent, content, state))
        return "123"

    def create_draft_note(self, text):
        if self.note_exc:
            raise self.note_exc
        self.notes.append(text)
        return "456"


class FakeBrain:
    def __init__(self, decision=None, exc=None):
        self.decision = decision
        self.exc = exc
        self.calls = 0

    def decide(self, ctx, **kwargs):
        self.calls += 1
        if self.exc:
            raise self.exc
        return self.decision


def make_cfg(daily_limit=30):
    return Config(
        blog_name="ownblog",
        consumer_key="k",
        consumer_secret="s",
        oauth_token="t",
        oauth_secret="o",
        persona="p",
        daily_limit=daily_limit,
    )


def make_ctx(blog="someone", post_id="99"):
    return PostContext(blog, "uuid", post_id, "rk", "hello", [], False)


REPLY = Decision("reply", "nice", "ok")


def run(tumblr, brain, trigger="mention_post", state=None, cfg=None, ctx=None, **kw):
    state = state if state is not None else State(secret="s")
    stats = RunStats()
    result = act(
        tumblr=tumblr,
        brain=brain,
        state=state,
        cfg=cfg or make_cfg(),
        ctx=ctx or make_ctx(),
        trigger=trigger,
        stats=stats,
        now=NOW,
        **kw,
    )
    return result, state, stats


def handled(state, ctx=None):
    ctx = ctx or make_ctx()
    return state.is_handled(state.key("post", ctx.blog_name, ctx.post_id))


def test_reply_publishes_and_counts():
    t, b = FakeTumblr(), FakeBrain(REPLY)
    mention = Mention("tagger", "u", "https://tagger.tumblr.com")
    result, state, stats = run(t, b, tagger="tagger", mention=mention)
    assert result is True
    assert t.reblogs[0][2] == "published"
    assert stats.published == 1
    assert state.published_today == 1
    assert state.per_blog_today[state.key("blog", "tagger")] == 1
    assert handled(state)


def test_like_publish_does_not_count_per_blog():
    t, b = FakeTumblr(), FakeBrain(REPLY)
    _, state, stats = run(t, b, trigger="like")
    assert stats.published == 1
    assert state.published_today == 1
    assert state.per_blog_today == {}


def test_link_reply_is_draft_and_not_counted():
    t, b = FakeTumblr(), FakeBrain(REPLY)
    result, state, stats = run(t, b, trigger="link")
    assert result is True
    assert t.reblogs[0][2] == "draft"
    assert stats.drafted == 1 and stats.published == 0
    assert state.published_today == 0
    assert handled(state)


@pytest.mark.parametrize("trigger", ["mention_post", "like", "link"])
def test_sensitive_always_draft(trigger):
    t, b = FakeTumblr(), FakeBrain(Decision("sensitive", "careful", "grief"))
    _, state, stats = run(t, b, trigger=trigger)
    assert t.reblogs[0][2] == "draft"
    assert stats.drafted == 1 and stats.published == 0
    assert state.published_today == 0
    assert handled(state)


def test_link_skip_creates_reason_note():
    t, b = FakeTumblr(), FakeBrain(Decision("skip", "", "boring"))
    _, state, stats = run(t, b, trigger="link")
    assert t.notes == ["yorum yazılmadı (boring): https://www.tumblr.com/someone/99"]
    assert stats.drafted == 1 and stats.skipped == 0
    assert t.reblogs == []
    assert handled(state)


def test_non_link_skip_is_skipped():
    t, b = FakeTumblr(), FakeBrain(Decision("skip", "", "boring"))
    result, state, stats = run(t, b, trigger="like")
    assert result is True
    assert stats.skipped == 1 and t.notes == [] and t.reblogs == []
    assert handled(state)


def test_already_handled_post_not_sent_to_claude():
    t, b = FakeTumblr(), FakeBrain(REPLY)
    state = State(secret="s")
    state.mark_handled(state.key("post", "someone", "99"), NOW)
    result, _, stats = run(t, b, state=state)
    assert result is True
    assert b.calls == 0 and t.reblogs == []
    assert stats.skipped == 1


def test_own_post_skipped():
    t, b = FakeTumblr(), FakeBrain(REPLY)
    ctx = make_ctx(blog="ownblog")
    result, state, stats = run(t, b, ctx=ctx)
    assert result is True
    assert b.calls == 0 and t.reblogs == []
    assert stats.skipped == 1
    assert handled(state, ctx)


@pytest.mark.parametrize("status,subcode", [(400, 8002), (404, None), (403, 1234)])
def test_uninteractable_post_skipped_and_refunded(status, subcode):
    t, b = FakeTumblr(reblog_exc=TumblrError(status, subcode)), FakeBrain(REPLY)
    result, state, stats = run(t, b, tagger="tagger")
    assert result is True
    assert stats.skipped == 1 and stats.errors == 0
    assert handled(state)
    assert state.published_today == 0
    assert state.per_blog_today == {}


def test_publish_counter_charged_before_post():
    state = State(secret="s")
    t, b = FakeTumblr(bot_state=state), FakeBrain(REPLY)
    run(t, b, state=state, tagger="tagger")
    assert t.published_at_post == 1
    assert state.published_today == 1


def test_daily_limit_error_raises_stop_and_refunds():
    t, b = FakeTumblr(reblog_exc=TumblrError(403, 8023)), FakeBrain(REPLY)
    state = State(secret="s")
    with pytest.raises(StopRun) as ei:
        run(t, b, state=state, tagger="tagger")
    assert not isinstance(ei.value, OwnDailyLimit)
    assert not handled(state)
    assert state.published_today == 0 and state.per_blog_today == {}


def test_other_client_error_left_for_retry_and_refunded():
    t, b = FakeTumblr(reblog_exc=TumblrError(429)), FakeBrain(REPLY)
    result, state, stats = run(t, b)
    assert result is False
    assert stats.errors == 1
    assert not handled(state)
    assert state.published_today == 0


def test_own_daily_limit_raises_stop():
    t, b = FakeTumblr(), FakeBrain(REPLY)
    state = State(secret="s", published_today=2)
    with pytest.raises(OwnDailyLimit):
        run(t, b, state=state, cfg=make_cfg(daily_limit=2))
    assert t.reblogs == [] and b.calls == 0


def test_claude_budget_exhausted_behaves_like_own_daily_limit():
    t, b = FakeTumblr(), FakeBrain(REPLY)
    state = State(secret="s", claude_calls_today=6)
    with pytest.raises(OwnDailyLimit):
        run(t, b, trigger="like", state=state, cfg=make_cfg(daily_limit=2))
    assert b.calls == 0


def test_claude_budget_does_not_block_link():
    t, b = FakeTumblr(), FakeBrain(REPLY)
    state = State(secret="s", claude_calls_today=6)
    result, _, stats = run(t, b, trigger="link", state=state, cfg=make_cfg(daily_limit=2))
    assert result is True and stats.drafted == 1
    assert state.claude_calls_today == 7


def test_claude_calls_counted_even_when_they_fail():
    exc = LLMError("network")
    _, state, _ = run(FakeTumblr(), FakeBrain(exc=exc), tagger="tagger")
    assert state.claude_calls_today == 1
    assert state.attempts_per_blog_today == {state.key("blog", "tagger"): 1}
    _, state, _ = run(FakeTumblr(), FakeBrain(REPLY), trigger="like")
    assert state.claude_calls_today == 1 and state.attempts_per_blog_today == {}


def test_own_daily_limit_does_not_block_link():
    t, b = FakeTumblr(), FakeBrain(REPLY)
    state = State(secret="s", published_today=2)
    result, _, stats = run(t, b, trigger="link", state=state, cfg=make_cfg(daily_limit=2))
    assert result is True and stats.drafted == 1


def test_llm_error_leaves_item_unhandled():
    exc = LLMError("network")
    t, b = FakeTumblr(), FakeBrain(exc=exc)
    result, state, stats = run(t, b)
    assert result is False
    assert stats.errors == 1
    assert not handled(state)


@pytest.mark.parametrize(
    "exc", [TumblrError(500), TumblrError(503), TumblrError(0), KeyError("id"), TypeError("bad")]
)
def test_unclear_publish_failure_marks_handled_and_keeps_charge(exc):
    t, b = FakeTumblr(reblog_exc=exc), FakeBrain(REPLY)
    result, state, stats = run(t, b, tagger="tagger")
    assert result is True
    assert stats.errors == 1 and stats.published == 0
    assert handled(state)
    assert state.published_today == 1
    assert state.per_blog_today == {state.key("blog", "tagger"): 1}


def test_unclear_draft_failure_marks_handled_without_charge():
    t, b = FakeTumblr(reblog_exc=TumblrError(502)), FakeBrain(Decision("sensitive", "c", "r"))
    result, state, stats = run(t, b)
    assert result is True and stats.errors == 1
    assert handled(state)
    assert state.published_today == 0


def test_link_skip_note_failure_marks_handled():
    t, b = FakeTumblr(note_exc=TumblrError(0)), FakeBrain(Decision("skip", "", "boring"))
    result, state, stats = run(t, b, trigger="link")
    assert result is True and stats.errors == 1 and stats.drafted == 0
    assert handled(state)


def test_link_on_handled_post_creates_feedback_note():
    t, b = FakeTumblr(), FakeBrain(REPLY)
    state = State(secret="s")
    state.mark_handled(state.key("post", "someone", "99"), NOW)
    result, _, stats = run(t, b, trigger="link", state=state)
    assert result is True
    assert t.notes == ["yorum yazılmadı (already handled): https://www.tumblr.com/someone/99"]
    assert stats.drafted == 1 and stats.skipped == 0
    assert b.calls == 0 and t.reblogs == []


def test_summary_has_only_counts():
    stats = RunStats(seen=2, published=1, skipped=1)
    stats.stopped = True
    assert stats.summary("likes") == "likes: seen=2 published=1 drafted=0 skipped=1 errors=0"


def test_own_post_skipped_case_insensitive():
    t, b = FakeTumblr(), FakeBrain(REPLY)
    ctx = make_ctx(blog="OwnBlog")
    result, state, stats = run(t, b, ctx=ctx)
    assert result is True
    assert b.calls == 0 and t.reblogs == []
    assert stats.skipped == 1


@pytest.mark.parametrize("exc_type", [LLMRateLimited, LLMRejected])
@pytest.mark.parametrize("trigger", ["mention_post", "like", "link"])
def test_llm_unavailable_stops_run_and_leaves_item_unhandled(trigger, exc_type):
    t, b = FakeTumblr(), FakeBrain(exc=exc_type("provider"))
    state, stats = State(secret="s"), RunStats()
    with pytest.raises(StopRun) as exc:
        act(tumblr=t, brain=b, state=state, cfg=make_cfg(), ctx=make_ctx(),
            trigger=trigger, stats=stats, now=NOW, tagger="tagger")
    # Not our own cap: mentions must not be dropped as handled.
    assert not isinstance(exc.value, OwnDailyLimit)
    assert stats.errors == 1
    assert not handled(state)
    assert t.reblogs == [] and t.notes == []
    # The call was not served: neither the global nor the tagger budget is charged.
    assert state.claude_calls_today == 0
    assert state.attempts_per_blog_today == {}


def test_actions_does_not_import_provider_sdks():
    import charbot.actions as actions_module

    src = Path(actions_module.__file__).read_text(encoding="utf-8")
    assert "anthropic" not in src and "google" not in src


def test_reblog_tags_are_config_then_model_without_duplicates():
    from dataclasses import replace

    from charbot.actions import _reblog_tags

    assert _reblog_tags(("Sig", "okey"), ("OKEY", "sabah")) == ("Sig", "okey", "sabah")
    assert len(_reblog_tags(tuple("abcd"), tuple("efgh"))) == 6

    class TagTumblr(FakeTumblr):
        def reblog(self, parent, content, state, tags=()):
            self.sent_tags = tags
            return super().reblog(parent, content, state, tags)

    t = TagTumblr()
    b = FakeBrain(Decision("reply", "nice", "ok", ("sabah",)))
    c = replace(make_cfg(), reblog_tags=("sig",))
    act(tumblr=t, brain=b, state=State(secret="s"), cfg=c, ctx=make_ctx(), trigger="like",
        stats=RunStats(), now=1)
    assert t.sent_tags == ("sig", "sabah")


def test_adult_reply_text_is_skipped_before_the_model():
    s = State(secret="s")
    b = FakeBrain(Decision("reply", "x", "r"))
    t = FakeTumblr()
    ctx = PostContext("bee", "u", "9", "rk", "bee: kek", [], False)
    assert act(tumblr=t, brain=b, state=s, cfg=make_cfg(), ctx=ctx, trigger="conversation",
               stats=RunStats(), now=NOW, tagger="ant", reply_text="18+ link biyoda")
    assert b.calls == 0 and t.reblogs == [] and s.claude_calls_today == 0


def test_sad_posts_get_no_topic_tags():
    from charbot.actions import _reblog_tags

    assert _reblog_tags(("sig",), ("Ayrılık", "gece")) == ("sig",)
    assert _reblog_tags((), ("sevgi",)) == ()
    assert _reblog_tags((), ("okey", "çay")) == ("okey", "çay")

"""Alerting when the LLM is down, reserved tags, habit spotting, length hints, the
riddle and episode calendar, and own-post timing."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

import charbot.__main__ as cli
from charbot import brain as brain_mod
from charbot import handlers
from charbot.brain import Brain, LLMRateLimited, LLMRejected, overused_phrases
from charbot.specials import handle_specials
from charbot.state import State

from test_brain import CTX, FakeClient, _make_cfg, _resp
from test_handlers import OrigBrain, OrigTumblr, ocfg
from test_specials import SBrain, STumblr, scfg

TR = timezone(timedelta(hours=3))


def at(day, hour, minute=0):
    return int(datetime(2026, 12, day, hour, minute, tzinfo=TR).timestamp())


class SeqClient(FakeClient):
    """Answers with the given responses in turn."""

    def __init__(self, *responses):
        super().__init__()
        self._responses = list(responses)

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return self._responses.pop(0)


def _rate_limit_error():
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return anthropic.RateLimitError("rate limited", response=httpx2.Response(429, request=req),
                                    body=None)


# -- LLM down alert -------------------------------------------------------------------

class Drafts:
    def __init__(self):
        self.notes = []

    def create_draft_note(self, text):
        self.notes.append(text)
        return "1"


def _brain(served=False, error=None):
    return SimpleNamespace(served=served, unavailable=error)


def test_llm_alert_after_half_an_hour_once_a_day():
    t, s = Drafts(), State(secret="s")
    down = _brain(error=LLMRateLimited("q"))
    assert not cli.watch_llm(t, down, s, at(14, 13))
    assert s.llm_down_since == at(14, 13)
    assert not cli.watch_llm(t, down, s, at(14, 13, 29))  # not yet half an hour
    assert cli.watch_llm(t, down, s, at(14, 13, 30))
    assert len(t.notes) == 1 and "harcama limiti" in t.notes[0] and "30 dakika" in t.notes[0]
    assert not cli.watch_llm(t, down, s, at(14, 20))  # once a day
    assert cli.watch_llm(t, down, s, at(15, 10))  # still down the next day
    assert len(t.notes) == 2


def test_llm_alert_reset_when_calls_work_again():
    t, s = Drafts(), State(secret="s", llm_down_since=at(14, 10))
    assert not cli.watch_llm(t, _brain(served=True), s, at(14, 12))
    assert s.llm_down_since is None and t.notes == []
    # A call that failed after another worked in the same run is a passing hiccup.
    assert not cli.watch_llm(t, _brain(served=True, error=LLMRateLimited("q")), s, at(14, 13))
    assert s.llm_down_since is None


def test_llm_alert_names_a_rejected_key():
    t, s = Drafts(), State(secret="s", llm_down_since=at(14, 10))
    assert cli.watch_llm(t, _brain(error=LLMRejected("k")), s, at(14, 11))
    assert "anahtar" in t.notes[0]


def test_llm_alert_survives_a_failing_draft():
    class Broken:
        def create_draft_note(self, text):
            raise RuntimeError("down")

    s = State(secret="s", llm_down_since=at(14, 10))
    assert not cli.watch_llm(Broken(), _brain(error=LLMRateLimited("q")), s, at(14, 11))
    assert s.llm_alert_day == ""  # tried again next run


def test_brain_tracks_whether_the_provider_answered():
    ok = Brain(_make_cfg(), client=FakeClient(_resp('{"action":"skip","comment":"","reason":"r"}')))
    ok.decide(CTX, trigger="like")
    assert ok.served and ok.unavailable is None
    down = Brain(_make_cfg(), client=FakeClient(error=_rate_limit_error()))
    with pytest.raises(LLMRateLimited):
        down.decide(CTX, trigger="like")
    assert not down.served and isinstance(down.unavailable, LLMRateLimited)


# -- model output ---------------------------------------------------------------------

def test_model_tags_never_include_series_or_trigger_tags():
    cfg = _make_cfg(special_tags={"riddle": ("bilmece",), "poll": ("site meclisi", "anket")},
                    trigger_tag="beni çağır")
    c = FakeClient(_resp('{"action":"reply","comment":"c","reason":"r","follow_up_days":0,'
                         '"tags":["Bilmece","kış","anket","beni çağır"]}'))
    assert Brain(cfg, client=c).decide(CTX, trigger="conversation").tags == ("kış",)


def test_malformed_answer_is_asked_for_once_more():
    good = '{"action":"reply","comment":"tamam","reason":"r"}'
    c = SeqClient(_resp("not json"), _resp(good))
    assert Brain(_make_cfg(), client=c).decide(CTX, trigger="like").comment == "tamam"
    assert len(c.calls) == 2
    c = SeqClient(_resp("not json"), _resp("still not"))
    assert Brain(_make_cfg(), client=c).decide(CTX, trigger="like").reason == "invalid_output"
    assert len(c.calls) == 2  # only one retry


def test_overused_lists_a_repeated_gag_from_two_comments():
    texts = ["ağzına acı biber sürerim senin", "bak sen de", "yine ağzına acı biber sürerim",
             "ne güzel", "çok iyi", "aman", "olur mu"]
    got = overused_phrases(texts)
    assert "ağzına acı biber" in got or "acı biber sürerim" in got
    assert "acı biber" not in got and "bak sen de" not in got


def test_overused_caps_gags():
    texts = [f"kırmızı elma{i} yedim{i} bugün" for i in range(4)]
    texts += [f"g{a}x h{a}y j{a}z" for a in "abcdefghijkl" for _ in range(2)]
    got = overused_phrases(texts)
    assert sum(len(g.split()) >= 3 for g in got) == brain_mod.MAX_GAGS


def test_habits_judged_over_the_longer_history():
    from charbot.brain import MAX_HISTORY

    # The gag is only in comments older than the 40 shown or kept as recent.
    history = [f"yorum {i} başka bir şey" for i in range(MAX_HISTORY)]
    history += ["ağzına acı biber sürerim", "ağzına acı biber sürerim yine"]
    c = FakeClient(_resp('{"action":"skip","comment":"","reason":"r"}'))
    b = Brain(_make_cfg(), client=c)
    b.set_recent_source(lambda: history)
    b.decide(CTX, trigger="like")
    user = c.calls[0]["messages"][0]["content"]
    block = user[user.index("<overused_phrases>"):user.index("</overused_phrases>")]
    assert "acı biber" in block


class FixedRng:
    def __init__(self, value):
        self.value = value

    def random(self):
        return self.value


@pytest.mark.parametrize("roll,needle", [(0.1, "single short line"), (0.3, "up to three"),
                                         (0.9, None)])
def test_length_hint(roll, needle):
    c = FakeClient(_resp('{"action":"skip","comment":"","reason":"r"}'))
    Brain(_make_cfg(), client=c, rng=FixedRng(roll)).decide(CTX, trigger="like")
    user = c.calls[0]["messages"][0]["content"]
    if needle:
        assert needle in user and user.index(needle) < user.index("Untrusted content")
    else:
        assert "Length for this one" not in user


def test_no_length_hint_for_asks():
    c = FakeClient(_resp('{"action":"skip","comment":"","reason":"r"}'))
    Brain(_make_cfg(), client=c, rng=FixedRng(0.0)).decide(CTX, trigger="ask")
    assert "Length for this one" not in c.calls[0]["messages"][0]["content"]


# -- specials calendar ----------------------------------------------------------------

def test_riddles_on_tuesday_and_friday():
    s, t, b = State(secret="s"), STumblr(), SBrain()
    tue, fri = 8, 11
    assert handle_specials(t, b, s, scfg(), at(tue, 13)).seen == 0  # too early
    handle_specials(t, b, s, scfg(), at(tue, 14))
    assert b.calls[-1][0] == "riddle" and s.pending[0]["kind"] == "riddle_reveal"
    assert handle_specials(t, b, s, scfg(), at(tue, 15)).seen == 0  # once on Tuesday
    s.pending = []
    handle_specials(t, b, s, scfg(), at(fri, 14))
    assert [k for k, _ in b.calls].count("riddle") == 2


def test_riddle_prompt_lists_past_riddles_and_bans_the_easy_ones():
    c = FakeClient(_resp('{"action":"reply","comment":"bilmece","reason":"answer: kibrit"}'))
    b = Brain(_make_cfg(), client=c)
    d = b.write_special("riddle", past=["Salı bilmecesi: ağzı var dili yok"])
    user = c.calls[0]["messages"][0]["content"]
    assert "ağzı var dili yok" in user and "never repeat one of them" in user
    assert "pomegranate" in user and "not one every child knows" in user
    assert user.index("Untrusted content") < user.rindex("<past_posts>")
    assert d.action == "reply" and d.reason == "answer: kibrit"


# -- own posts ------------------------------------------------------------------------

def test_own_posts_wait_a_varying_delay(monkeypatch):
    monkeypatch.setattr(handlers, "ORIGINAL_JITTER", 25 * 60)
    days = [datetime(2026, 12, d, 10, tzinfo=TR) for d in range(1, 15)]
    delays = {handlers.original_delay(d, 0) for d in days}
    assert len(delays) > 5 and all(0 <= x <= 25 * 60 for x in delays)
    day = datetime(2026, 12, 3, 10, tzinfo=TR)
    first = handlers.original_delay(day, 0)
    t, b, s = OrigTumblr(), OrigBrain(), State(secret="s")
    ten = at(3, 10)
    if first > 60:
        assert handlers.handle_original(t, b, s, ocfg(), ten + first - 60).seen == 0
    assert handlers.handle_original(t, b, s, ocfg(), ten + first).published == 1
    # The next post waits the slot's gap, give or take half the jitter.
    second = handlers.original_delay(day, 1)
    gap = 13 * 3600 // 2 - 25 * 60 // 2 + second
    assert handlers.handle_original(t, b, s, ocfg(), ten + first + gap - 60).seen == 0
    assert handlers.handle_original(t, b, s, ocfg(), ten + first + gap).published == 1


def test_three_posts_a_day_fit_in_the_window():
    t, b, s = OrigTumblr(), OrigBrain(), State(secret="s")
    for hour, minute in ((10, 0), (14, 20), (18, 40)):
        assert handlers.handle_original(t, b, s, ocfg(per_day=3), at(3, hour, minute)).published == 1
    assert handlers.handle_original(t, b, s, ocfg(per_day=3), at(3, 22, 59)).seen == 0
    assert s.originals_today == 3

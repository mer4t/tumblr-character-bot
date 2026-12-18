"""Fixes from the content review: own-post and series history, harder riddles with a
sealed answer, hourly and per-chain caps, stripped-letter retries, the bot's earlier
replies under a post, and the new habit line."""
from pathlib import Path

from charbot import brain as brain_mod
from charbot.actions import BLOG_HOURLY_MAX
from charbot.brain import Brain, looks_folded, riddle_answer
from charbot.handlers import (CHAIN_HOURLY_MAX, handle_comments, handle_conversations,
                              handle_likes, handle_original)
from charbot.specials import handle_specials
from charbot.state import State, load_state, save_state, seal, unseal

from test_brain import CTX, FakeClient, _make_cfg, _resp
from test_handlers import (NOW, SINCE, CommentTumblr, FakeBrain, FakeTumblr, OrigBrain,
                           OrigTumblr, cfg, comment_notif, ocfg, reb, tr_time)
from test_specials import FRI, MON, SAT, SBrain, STumblr, at, own_post, scfg
from test_tuning import SeqClient


# -- sealed riddle answers -------------------------------------------------------------

def test_seal_round_trip_and_refusals():
    token = seal("secret", "kibrit çöpü")
    assert "kibrit" not in token
    assert unseal("secret", token) == "kibrit çöpü"
    assert unseal("other", token) is None
    assert unseal("secret", token[:-4] + "AAAA") is None
    assert unseal("secret", "!!") is None
    assert seal("secret", "x") != seal("secret", "x")  # fresh nonce each time


def test_riddle_answer_from_reason():
    assert riddle_answer("answer: kibrit") == "kibrit"
    assert riddle_answer("Answer : 'havan'.") == "havan"
    assert riddle_answer("picked a riddle") is None
    assert riddle_answer("") is None


# -- state ------------------------------------------------------------------------------

def test_hour_full_counts_only_the_last_hour_and_refunds(tmp_path: Path):
    s = State(secret="s")
    for i in range(BLOG_HOURLY_MAX):
        s.record_publish(None, NOW - 3500 + i)
    assert s.hour_full(NOW, BLOG_HOURLY_MAX)
    assert not s.hour_full(NOW + 200, BLOG_HOURLY_MAX)  # the oldest left the hour
    s.refund_publish(None)
    assert not s.hour_full(NOW, BLOG_HOURLY_MAX)
    s.record_publish(None)  # no time given: counted for the day only
    assert len(s.recent_publishes) == BLOG_HOURLY_MAX - 1
    s.chain_replied("900", NOW)
    s.add_pending("riddle_reveal", "5", NOW, seal("s", "nar"))
    path = tmp_path / "state.json"
    save_state(s, path)
    back = load_state(path, "s")
    assert back.recent_publishes == s.recent_publishes
    assert back.chain_reply_times("900", NOW) == [NOW]
    assert unseal("s", back.pending[0]["sealed"]) == "nar"
    assert "nar" not in path.read_text(encoding="utf-8")
    back.prune(NOW + 7200)
    assert back.recent_publishes == [] and back.chain_replies == {}


# -- caps -------------------------------------------------------------------------------

def _full_hour(s: State) -> State:
    s.recent_publishes = [NOW - 60] * BLOG_HOURLY_MAX
    return s


def test_full_hour_leaves_comments_and_conversations_for_later():
    s = _full_hour(State(secret="s", comments_since=SINCE, conversations_since=SINCE))
    t = CommentTumblr([comment_notif(1)])
    assert handle_comments(t, FakeBrain(), s, cfg(), NOW).published == 0 and t.tries == 0
    c = FakeTumblr(notifications=[reb(1)])
    assert handle_conversations(c, FakeBrain(), s, cfg(), NOW).published == 0
    s.recent_publishes = []
    assert handle_comments(t, FakeBrain(), s, cfg(), NOW).published == 1
    assert handle_conversations(c, FakeBrain(), s, cfg(), NOW).published == 1


def test_full_hour_stops_likes_without_moving_the_cursor():
    s = _full_hour(State(secret="s", likes_since=SINCE))
    like = {"blog_name": "ant", "id_string": "5", "liked_timestamp": SINCE + 5}
    t = FakeTumblr(likes=[like])
    stats = handle_likes(t, FakeBrain(), s, cfg(), NOW)
    assert stats.published == 0 and s.likes_since == SINCE


def test_full_hour_delays_the_own_post():
    now = tr_time(12)
    s = State(secret="s")
    s.recent_publishes = [now - 60] * BLOG_HOURLY_MAX
    t, b = OrigTumblr(), OrigBrain()
    assert handle_original(t, b, s, ocfg(), now).published == 0 and b.calls == 0
    s.recent_publishes = []
    assert handle_original(t, b, s, ocfg(), now).published == 1


def test_full_hour_delays_specials_without_spending_the_slot():
    s, t, b = State(secret="s"), STumblr(), SBrain({"poll": "a\n? q\n* x\n* y"})
    s.recent_publishes = [at(MON, 13) - 60] * BLOG_HOURLY_MAX
    handle_specials(t, b, s, scfg(), at(MON, 13))
    assert t.created == [] and b.calls == []
    s.recent_publishes = []
    handle_specials(t, b, s, scfg(), at(MON, 14))
    assert len(t.created) == 1


def test_one_reblog_chain_gets_at_most_its_hourly_share():
    s = State(secret="s", conversations_since=SINCE)
    people = ["ant", "bee", "cat", "dog", "eel"]
    notes = [reb(i, frm=p, root="900", ts=SINCE + i) for i, p in enumerate(people, 1)]
    notes.append(reb(9, frm="fox", root="901", ts=SINCE + 20))
    t = FakeTumblr(notifications=notes)
    handle_conversations(t, FakeBrain(), s, cfg(), NOW)
    answered = [r[0].blog_name for r in t.reblogs]
    assert answered == [*people[:CHAIN_HOURLY_MAX], "fox"]
    later = NOW + 3600
    handle_conversations(t, FakeBrain(), s, cfg(), later)  # the rest the hour after
    assert [r[0].blog_name for r in t.reblogs][len(answered):] == people[CHAIN_HOURLY_MAX:]


# -- stripped letters -------------------------------------------------------------------

FOLDED = ("teysemin oglu bayram sabah sabah aramis, ucuza robot supurge almis guya. "
          "'abla bu calismiyor' diye bana soruyor, ama prizi bulamamis daha.")


def test_looks_folded():
    assert looks_folded(FOLDED)
    assert not looks_folded("bayram sabah aradı, robot süpürge almış güya, prizi bulamamış.")
    assert not looks_folded("okay who did this to you, name names, I will tell everyone I know")
    assert not looks_folded("bu da ne ki")  # short texts are left alone


def test_folded_answer_is_asked_for_again():
    good = "bayram aradı, robot süpürge almış güya, prizi bile bulamamış daha."
    c = SeqClient(_resp('{"action":"reply","comment":"%s","reason":"r"}' % FOLDED),
                  _resp('{"action":"reply","comment":"%s","reason":"r"}' % good))
    d = Brain(_make_cfg(), client=c).decide(CTX, trigger="like")
    assert d.comment == good and len(c.calls) == 2
    c2 = SeqClient(_resp('{"action":"reply","comment":"%s","reason":"r"}' % FOLDED),
                   _resp('{"action":"reply","comment":"%s","reason":"r"}' % FOLDED))
    assert Brain(_make_cfg(), client=c2).decide(CTX, trigger="like").action == "skip"


# -- riddles and polls ------------------------------------------------------------------

def test_riddle_sees_the_whole_series_and_seals_its_answer():
    s = State(secret="s")
    t = STumblr(series={"bilmece": ["Salı bilmecesi: pazardan aldım bir tane"]})

    class Answering(SBrain):
        def write_special(self, kind, context=None, name=None, past=None):
            d = super().write_special(kind, context, name, past)
            return d.__class__(d.action, d.comment, "answer: kibrit" if kind == "riddle"
                               else d.reason)

    b = Answering({"riddle": "Cuma bilmecesi: ...", "riddle_reveal": "cevap kibrit!"})
    handle_specials(t, b, s, scfg(), at(FRI, 14))
    assert t.series_reads == ["bilmece"]
    assert b.pasts[0] == ("riddle", ["Salı bilmecesi: pazardan aldım bir tane"])
    item = s.pending[0]
    assert item["kind"] == "riddle_reveal" and "kibrit" not in str(item)
    t.posts["501"] = own_post("501", "Cuma bilmecesi: ...")
    handle_specials(t, b, s, scfg(), at(SAT, 14))
    kind, context = b.calls[-1]
    assert kind == "riddle_reveal" and "The answer you chose when you posed it: kibrit" in context
    assert s.pending == []


def test_poll_sees_earlier_polls_and_episode_reads_none():
    s, b = State(secret="s"), SBrain({"poll": "a\n? q\n* x\n* y"})
    t = STumblr(series={"site meclisi": ["tabak: kek / meyve"]})
    handle_specials(t, b, s, scfg(), at(MON, 13))
    assert b.pasts[0] == ("poll", ["tabak: kek / meyve"])


def test_riddle_reveal_prompt_uses_the_noted_answer():
    c = FakeClient(_resp('{"action":"reply","comment":"cevap","reason":"r"}'))
    Brain(_make_cfg(), client=c).write_special("riddle_reveal", "The answer you chose: x")
    assert "say in a few words why it fits" in c.calls[0]["messages"][0]["content"]


# -- own posts --------------------------------------------------------------------------

def test_original_shows_two_weeks_of_own_posts():
    c = FakeClient(_resp('{"action":"reply","comment":"yeni","reason":"r","tags":[]}'))
    b = Brain(_make_cfg(), client=c)
    b.set_originals_source(lambda: [f"gönderi {i}" for i in range(45)])
    b.write_original()
    user = c.calls[0]["messages"][0]["content"]
    assert "gönderi 39" in user and "gönderi 40" not in user
    assert "last two weeks" in user and "same relative's mishap" in user


# -- comments ---------------------------------------------------------------------------

def test_comment_shows_the_bots_earlier_replies_under_the_post():
    class Notes(CommentTumblr):
        def reply_notes(self, blog, post_id):
            self.notes_calls += 1
            return [{"type": "reply", "blog_name": "ownblog", "reply_text": "yarın söylerim"},
                    {"type": "reply", "blog_name": "ant", "reply_text": "nar"},
                    {"type": "reply", "blog_name": "OwnBlog", "reply_text": "hemen bildin ha"}]

    b = FakeBrain()
    handle_comments(Notes([comment_notif(1)]), b, State(secret="s", comments_since=SINCE),
                    cfg(), NOW)
    _, kw = b.calls[0]
    assert kw["said_here"] == ["hemen bildin ha", "yarın söylerim"]


def test_said_here_block_in_the_prompt():
    c = FakeClient(_resp('{"action":"reply","comment":"x","reason":"r"}'))
    Brain(_make_cfg(), client=c).decide(CTX, trigger="comment", tagger="ant",
                                        tagger_is_author=False, reply_text="nar mı",
                                        said_here=["yarın söylerim"])
    user = c.calls[0]["messages"][0]["content"]
    assert "<your_replies_here>" in user and "yarın söylerim" in user
    assert user.index("Untrusted content") < user.index("<your_replies_here>")


def test_exclamation_habit_line():
    lines = brain_mod.habit_lines(["aaa sen!", "tövbe!", "pes!", "iyi"])
    assert any('used "!"' in line for line in lines)
    assert not any('used "!"' in line for line in brain_mod.habit_lines(["a!", "b", "c"]))

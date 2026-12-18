from datetime import datetime, timedelta, timezone

from charbot.brain import Decision, LLMRateLimited
from charbot.config import Config
from charbot.specials import category, handle_specials, split_poll, weekly_report
from charbot.state import State

TR = timezone(timedelta(hours=3))


def at(day, hour, minute=0, month=12):
    return int(datetime(2026, month, day, hour, minute, tzinfo=TR).timestamp())


MON, TUE, WED, FRI, SAT, SUN = 7, 8, 9, 11, 12, 13  # December 2026

SPECIAL = {"poll": ("site meclisi", "anket"), "episode": ("site dizisi",),
           "riddle": ("bilmece",), "awards": ("site ödülleri", "yılbaşı")}

POLL_TEXT = "Komşu yine kısır getirmiş.\n? Ne yapayım?\n* sustur\n* ye\n* bana da getirsin"


def scfg():
    return Config(blog_name="ownblog", consumer_key="k", consumer_secret="s",
                  oauth_token="t", oauth_secret="o", persona="p",
                  original_tags=("sig",), daily_limit=30, special_tags=SPECIAL)


class SBrain:
    def __init__(self, texts=None, exc=None):
        self.texts = texts or {}
        self.exc = exc
        self.calls = []
        self.names = []

    def write_special(self, kind, context=None, name=None, past=None):
        self.calls.append((kind, context))
        self.names.append(name)
        self.pasts = [*getattr(self, "pasts", []), (kind, past)]
        if self.exc:
            raise self.exc
        return Decision("reply", self.texts.get(kind, f"{kind} metni"), "r")

    def decide(self, ctx, **kw):
        self.calls.append(("decide", kw))
        return Decision("reply", "sınav nasıl geçti kuzum?", "r")


def own_post(post_id, text="metin", poll=None, trail=(), tags=()):
    content = [{"type": "text", "text": text}]
    if poll:
        content.append(poll)
    return {"id_string": post_id, "blog_name": "ownblog", "tumblelog_uuid": "t:own",
            "reblog_key": "rk", "timestamp": at(MON, 12), "tags": list(tags),
            "content": content, "trail": list(trail)}


class STumblr:
    def __init__(self, posts=None, votes=None, notes=None, series=None):
        self.posts = posts or {}
        self.votes = votes or {}
        self.notes = notes or []
        self.series = series or {}
        self.series_reads = []
        self.created, self.reblogs, self.drafts = [], [], []

    def own_series_texts(self, tag, limit=20):
        self.series_reads.append(tag)
        return list(self.series.get(tag, []))

    def create_blocks(self, blocks, tags=(), state="published"):
        self.created.append(("blocks", blocks, tags))
        return "500"

    def create_post(self, text, tags=()):
        self.created.append(("text", text, tags))
        return "501"

    def get_post(self, blog, post_id):
        return self.posts[post_id]

    def poll_results(self, blog, post_id, poll_id):
        return self.votes

    def reply_notes(self, blog, post_id):
        return self.notes

    def reblog(self, parent, content, state, tags=()):
        self.reblogs.append((parent.post_id, content, tags))
        return "600"

    def blog_info(self, blog):
        return {"name": blog, "uuid": f"t:{blog}", "url": f"https://{blog}.tumblr.com/",
                "followers": 42}

    def own_posts_since(self, since, limit=300):
        return [own_post("1", "çay mı kahve", tags=["site meclisi"]) | {"note_count": 9},
                own_post("2", "yorum", trail=[{"blog": {"name": "x"}}]) | {"note_count": 2}]

    def create_draft_note(self, text):
        self.drafts.append(text)
        return "700"


def poll(question="Ne yapayım?", answers=("sustur", "ye")):
    return {"type": "poll", "client_id": "P", "question": question,
            "answers": [{"client_id": f"A{i}", "answer_text": a} for i, a in enumerate(answers)]}


def test_split_poll():
    intro, q, answers = split_poll(POLL_TEXT)
    assert intro == "Komşu yine kısır getirmiş." and q == "Ne yapayım?"
    assert answers == ["sustur", "ye", "bana da getirsin"]
    assert split_poll("sadece metin") is None
    assert split_poll("? soru\n* tek cevap") is None


def test_monday_poll_then_result_next_day():
    s, t = State(secret="s"), STumblr()
    b = SBrain({"poll": POLL_TEXT, "poll_result": "sustur kazandı"})
    assert handle_specials(t, b, s, scfg(), at(MON, 12)).seen == 0  # too early
    stats = handle_specials(t, b, s, scfg(), at(MON, 13))
    kind, blocks, tags = t.created[0]
    assert kind == "blocks" and blocks[-1]["type"] == "poll" and len(blocks[-1]["answers"]) == 3
    assert blocks[-1]["settings"]["expire_after"] == 24 * 3600
    assert tags[-2:] == ("site meclisi", "anket") and stats.published == 1
    assert b.names[0] == "Site Meclisi"
    assert s.pending == [{"kind": "poll_result", "post": "500", "due": at(MON, 13) + 24 * 3600 + 600}]
    assert handle_specials(t, b, s, scfg(), at(MON, 14)).seen == 0  # once a week
    t.posts["500"] = own_post("500", "Komşu", poll=poll())
    t.votes = {"A0": 7, "A1": 2}
    handle_specials(t, b, s, scfg(), at(TUE, 14))
    assert b.calls[-1][0] == "poll_result" and "sustur: 7 votes" in b.calls[-1][1]
    assert t.reblogs[0][0] == "500" and s.pending == []


def test_episodes_continue_from_the_previous_poll():
    s, t = State(secret="s"), STumblr()
    b = SBrain({"episode": "Bölüm 1: kapı çaldı...\n? Kapıyı açayım mı?\n* aç\n* açma"})
    handle_specials(t, b, s, scfg(), at(WED, 20))
    assert b.calls[0] == ("episode", "Episode number: 1")
    assert t.created[0][1][-1]["settings"]["expire_after"] == 6 * 24 * 3600
    assert s.series == {"post": "500", "n": 1}
    t.posts["500"] = own_post("500", "Bölüm 1: kapı çaldı...", poll=poll("Açayım mı?", ("aç", "açma")))
    t.votes = {"A0": 1, "A1": 5}
    assert handle_specials(t, b, s, scfg(), at(WED + 7, 20)).skipped == 1  # every other week
    assert len(b.calls) == 1 and len(t.created) == 1
    handle_specials(t, b, s, scfg(), at(WED + 14, 20))
    context = b.calls[1][1]
    assert "Episode number: 2" in context and "Bölüm 1" in context and "açma: 5 votes" in context
    assert s.series["n"] == 2


def test_riddle_revealed_next_day_thanking_the_first_right_guess():
    s, t = State(secret="s"), STumblr()
    b = SBrain({"riddle": "Bilmece: ...", "riddle_reveal": "Cevap makas! Bravo @bee"})
    handle_specials(t, b, s, scfg(), at(FRI, 14))
    assert t.created[0][0] == "text" and "bilmece" in t.created[0][2]
    t.posts["501"] = own_post("501", "Bilmece: ...")
    t.notes = [{"blog_name": "ant", "reply_text": "makas"}, {"blog_name": "bee", "reply_text": "makas mı"},
               {"blog_name": "ownblog", "reply_text": "yarın söylerim"}]
    handle_specials(t, b, s, scfg(), at(SAT, 14))
    context = b.calls[-1][1]
    assert context.index("- bee:") < context.index("- ant:")  # oldest first
    assert "ownblog" not in context
    block = t.reblogs[0][1][0]
    assert block["formatting"][0]["blog"]["name"] == "bee"


def test_awards_call_and_awards_on_the_31st():
    s, t = State(secret="s"), STumblr()
    b = SBrain({"awards": "Ödüller!\n@ant: yılın en uykusuzu\n@bee: yılın laf ustası"})
    handle_specials(t, b, s, scfg(), at(27, 12))
    assert t.created[0][1] == "awards_call metni" and s.pending[0]["kind"] == "awards"
    t.posts["501"] = own_post("501")
    t.notes = [{"blog_name": "bee", "reply_text": "ben de!"}, {"blog_name": "ant", "reply_text": "ben"},
               {"blog_name": "ant", "reply_text": "bir daha"}]
    handle_specials(t, b, s, scfg(), at(30, 12))
    assert len(t.reblogs) == 0  # not due yet
    handle_specials(t, b, s, scfg(), at(31, 12))
    names = [f["blog"]["name"] for blk in t.reblogs[0][1] for f in blk.get("formatting", [])]
    assert sorted(names) == ["ant", "bee"]


def test_follow_up_asks_the_person_and_respects_pacing(pacing):
    s, t = State(secret="s"), STumblr()
    t.posts["900"] = own_post("900", "sınavın hayırlı olsun", trail=[{"blog": {"name": "bee"}}])
    s.add_pending("followup", "900", at(TUE, 9))
    b = SBrain()
    s.person_replied("bee", at(TUE, 11))
    handle_specials(t, b, s, scfg(), at(TUE, 11, 2))
    assert t.reblogs == [] and s.pending  # answered moments ago: wait
    handle_specials(t, b, s, scfg(), at(TUE, 12))
    assert b.calls[-1][1]["trigger"] == "follow_up" and b.calls[-1][1]["tagger"] == "bee"
    first = t.reblogs[0][1][0]
    assert first["text"].startswith("@bee ") and s.pending == []


def test_weekly_report_is_a_private_draft_once_on_sunday_night():
    s, t = State(secret="s"), STumblr()
    handle_specials(t, SBrain(), s, scfg(), at(SUN, 22))
    handle_specials(t, SBrain(), s, scfg(), at(SUN, 22, 30))
    assert len(t.drafts) == 1 and t.created == [] and t.reblogs == []
    report = t.drafts[0]
    assert "2 gönderi, toplam 11 not" in report and "Takipçi: 42" in report
    assert "anket: 1 / 9" in report


def test_report_categories():
    assert category({"layout": [{"type": "ask"}]}, "own") == "soru cevabı"
    assert category({"tags": ["Site Dizisi"]}, "own", SPECIAL) == "dizi"
    assert category({"tags": ["site dizisi"]}, "own") == "kendi gönderisi"
    assert category({}, "own") == "kendi gönderisi"
    assert category({"trail": [{"blog": {"name": "Own"}}]}, "own") == "konuşma"
    assert category({"trail": [{"blog": {"name": "x"}}]}, "own") == "yorum"
    assert "Takipçi" not in weekly_report([], "own", None)


def test_specials_stop_on_llm_unavailable_and_wait_at_night():
    s, t = State(secret="s"), STumblr()
    stats = handle_specials(t, SBrain(exc=LLMRateLimited("q")), s, scfg(), at(MON, 13))
    assert stats.stopped and s.claude_calls_today == 0 and t.created == []
    assert handle_specials(t, SBrain(), State(secret="s"), scfg(), at(MON, 23, 30)).seen == 0

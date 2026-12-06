import hashlib

from charbot.state import State, key_hash, load_state, save_state

SECRET = "topsecretvalue"


def test_key_hash_stable_and_opaque():
    a = key_hash("s1", "post", "b", "1")
    assert a == key_hash("s1", "post", "b", "1")
    assert len(a) == 16
    assert a != key_hash("s2", "post", "b", "1")
    plain = hashlib.sha256(b"post:b:1").hexdigest()[:16]
    assert a != plain
    assert a != hashlib.sha256(b"post\x1fb\x1f1").hexdigest()[:16]


def test_roundtrip_contains_no_plaintext(tmp_path):
    path = tmp_path / "state.json"
    s = State(secret=SECRET)
    s.day = "2026-12-02"
    s.notifications_since = 111
    s.likes_since = 222
    key = s.key("post", "secretblog", "98765")
    s.mark_handled(key, 1000)
    s.record_publish("secretblog")
    save_state(s, path)
    text = path.read_text(encoding="utf-8")
    assert "secretblog" not in text
    assert "98765" not in text
    assert SECRET not in text
    assert text.endswith("\n")
    assert list(tmp_path.iterdir()) == [path]
    loaded = load_state(path, SECRET)
    assert loaded == s
    assert loaded.is_handled(key)
    assert loaded.published_today == 1
    assert loaded.secret == SECRET
    assert not loaded.blog_allowed("secretblog", 1)


def test_roll_day_resets_counters():
    s = State(secret=SECRET)
    blog = s.key("blog", "b")
    s.day, s.published_today, s.per_blog_today = "2026-12-01", 30, {blog: 3}
    s.roll_day("2026-12-01")
    assert s.published_today == 30 and s.per_blog_today == {blog: 3}
    s.roll_day("2026-12-02")
    assert s.day == "2026-12-02"
    assert s.published_today == 0
    assert s.per_blog_today == {}


def test_limits():
    s = State(published_today=30)
    assert not s.can_publish(30)
    assert s.can_publish(31)
    s = State(secret=SECRET)
    for _ in range(3):
        s.record_publish("a")
    assert not s.blog_allowed("a", 3)
    assert s.blog_allowed("b", 3)
    s.record_publish(None)
    assert s.published_today == 4
    assert s.per_blog_today == {s.key("blog", "a"): 3}


def test_prune_drops_old_handled():
    now = 100 * 86400
    s = State()
    s.mark_handled("old", now - 31 * 86400)
    s.mark_handled("new", now - 1 * 86400)
    s.prune(now)
    assert not s.is_handled("old")
    assert s.is_handled("new")


def test_load_missing_file_returns_empty(tmp_path):
    s = load_state(tmp_path / "nope.json", SECRET)
    assert s == State()
    assert s.handled == {} and s.notifications_since is None
    assert s.day == "" and s.published_today == 0
    assert s.secret == SECRET


def test_load_empty_object(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("{}", encoding="utf-8")
    assert load_state(path, SECRET) == State()


def test_refund_publish_undoes_record():
    s = State(secret=SECRET)
    s.record_publish("a")
    s.record_publish(None)
    s.refund_publish("a")
    assert s.published_today == 1
    assert s.per_blog_today == {}
    s.refund_publish(None)
    s.refund_publish(None)
    assert s.published_today == 0


def test_failure_counter_and_handled_clears_it():
    s = State(secret=SECRET)
    assert s.record_failure("k") == 1
    assert s.record_failure("k") == 2
    s.mark_handled("k", 10)
    assert s.attempts == {}
    assert s.record_failure("k2") == 1


def test_claude_budget_counters():
    s = State(secret=SECRET)
    s.record_claude_call("a")
    s.record_claude_call(None)
    assert s.claude_calls_today == 2
    assert s.claude_budget_left(3)
    assert not s.claude_budget_left(2)
    assert s.tagger_budget_left("a", 2)
    s.record_claude_call("a")
    assert not s.tagger_budget_left("a", 2)
    assert s.tagger_budget_left("b", 2)
    assert s.attempts_per_blog_today == {s.key("blog", "a"): 2}


def test_roll_day_resets_claude_counters_but_not_attempts():
    s = State(secret=SECRET, day="2026-12-01")
    s.record_claude_call("a")
    s.record_failure("k")
    s.roll_day("2026-12-02")
    assert s.claude_calls_today == 0 and s.attempts_per_blog_today == {}
    assert s.attempts == {"k": 1}


def test_new_fields_roundtrip_without_plaintext(tmp_path):
    path = tmp_path / "state.json"
    s = State(secret=SECRET)
    s.record_claude_call("secretblog")
    s.record_failure(s.key("notif", "424242"))
    save_state(s, path)
    text = path.read_text(encoding="utf-8")
    assert "secretblog" not in text and "424242" not in text
    assert load_state(path, SECRET) == s


def test_prune_drops_attempts_of_handled_keys():
    s = State(secret=SECRET)
    s.attempts = {"done": 2, "open": 1}
    s.handled = {"done": 100}
    s.prune(100)
    assert s.attempts == {"open": 1}


def test_refund_claude_call_undoes_record():
    s = State(secret=SECRET)
    s.record_claude_call("a")
    s.record_claude_call("a")
    s.refund_claude_call("a")
    assert s.claude_calls_today == 1
    assert s.attempts_per_blog_today == {s.key("blog", "a"): 1}
    s.refund_claude_call("a")
    s.refund_claude_call(None)
    assert s.claude_calls_today == 0
    assert s.attempts_per_blog_today == {}


def test_comment_cursor_and_thread_roots_roundtrip_and_prune(tmp_path):
    s = State(secret=SECRET, comments_since=5, thread_roots={"k": ["123", 1_000_000]})
    path = tmp_path / "state.json"
    save_state(s, path)
    loaded = load_state(path, SECRET)
    assert loaded.comments_since == 5 and loaded.thread_roots == {"k": ["123", 1_000_000]}
    loaded.thread_roots["new"] = ["9", 1_000_000 + 40 * 86400]
    loaded.prune(1_000_000 + 40 * 86400)
    assert loaded.thread_roots == {"new": ["9", 1_000_000 + 40 * 86400]}


def test_like_blog_times_roundtrip_and_prune(tmp_path):
    s = State(secret=SECRET, like_blog_at={"old": 1_000_000, "new": 1_080_000})
    path = tmp_path / "state.json"
    save_state(s, path)
    loaded = load_state(path, SECRET)
    assert loaded.like_blog_at == {"old": 1_000_000, "new": 1_080_000}
    loaded.prune(1_000_000 + 86400 + 1)
    assert loaded.like_blog_at == {"new": 1_080_000}


def test_person_replies_round_trip_and_prune(tmp_path):
    from charbot.state import load_state, save_state

    s = State(secret="s")
    s.person_replied("Bee", 1000)
    s.person_replied("bee", 4000)
    assert s.person_reply_times("BEE", 4000) == [1000, 4000]
    assert s.person_reply_times("bee", 4700) == [4000]  # an hour on, the first is gone
    s.prune(4700)
    save_state(s, tmp_path / "st.json")
    back = load_state(tmp_path / "st.json", "s")
    assert back.person_reply_times("bee", 4700) == [4000]
    assert "bee" not in (tmp_path / "st.json").read_text(encoding="utf-8").lower()


def test_pending_round_trip_due_and_prune(tmp_path):
    s = State(secret="s")
    s.add_pending("followup", 9, 100)
    s.add_pending("poll_result", "8", 50)
    s.series = {"post": "5", "n": 2}
    assert [p["post"] for p in s.due_pending(100)] == ["8", "9"]
    assert s.due_pending(60) == [{"kind": "poll_result", "post": "8", "due": 50}]
    s.drop_pending({"kind": "poll_result", "post": "8", "due": 50})
    save_state(s, tmp_path / "st.json")
    back = load_state(tmp_path / "st.json", "s")
    assert back.pending == [{"kind": "followup", "post": "9", "due": 100}] and back.series["n"] == 2
    back.prune(100 + 8 * 86400)
    assert back.pending == []

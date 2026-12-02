from charbot.state import State, key_hash, load_state, save_state


def test_key_hash_stable_and_opaque():
    a = key_hash("post", "x", "1")
    assert a == key_hash("post", "x", "1")
    assert len(a) == 16
    assert "x" not in a


def test_roundtrip_contains_no_plaintext(tmp_path):
    path = tmp_path / "state.json"
    s = State()
    s.day = "2026-12-02"
    s.notifications_since = 100
    s.likes_since = 200
    key = key_hash("post", "secretblog", "123")
    s.mark_handled(key, 1000)
    s.record_publish("secretblog")
    save_state(s, path)
    text = path.read_text(encoding="utf-8")
    assert "secretblog" not in text
    assert text.endswith("\n")
    loaded = load_state(path)
    assert loaded == s
    assert loaded.is_handled(key)
    assert loaded.published_today == 1


def test_roll_day_resets_counters():
    blog = key_hash("blog", "b")
    s = State(day="2026-12-01", published_today=30, per_blog_today={blog: 3})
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
    s = State()
    for _ in range(3):
        s.record_publish("a")
    assert not s.blog_allowed("a", 3)
    assert s.blog_allowed("b", 3)
    s.record_publish(None)
    assert s.published_today == 4
    assert s.per_blog_today == {key_hash("blog", "a"): 3}


def test_prune_drops_old_handled():
    now = 100 * 86400
    s = State()
    s.mark_handled("old", now - 31 * 86400)
    s.mark_handled("new", now - 1 * 86400)
    s.prune(now)
    assert not s.is_handled("old")
    assert s.is_handled("new")


def test_load_missing_file_returns_empty(tmp_path):
    s = load_state(tmp_path / "nope.json")
    assert s == State()
    assert s.handled == {} and s.notifications_since is None
    assert s.day == "" and s.published_today == 0


def test_load_empty_object(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("{}", encoding="utf-8")
    assert load_state(path) == State()

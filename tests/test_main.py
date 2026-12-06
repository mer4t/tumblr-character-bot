import json

import pytest

import charbot.__main__ as cli
from charbot.actions import RunStats
from charbot.config import ConfigError

SECRET_COMMENT = "cok gizli yorum metni"
PERSONA = "cok gizli persona metni"


@pytest.fixture
def env(monkeypatch, tmp_path):
    for k, v in {
        "TUMBLR_BLOG": "gizliblog",
        "TUMBLR_CONSUMER_KEY": "ck",
        "TUMBLR_CONSUMER_SECRET": "cs",
        "TUMBLR_OAUTH_TOKEN": "ot",
        "TUMBLR_OAUTH_SECRET": "os",
        "PERSONA": PERSONA,
        "STATE_PATH": str(tmp_path / "state.json"),
    }.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(cli, "TumblrClient", lambda cfg: FakeTumblr())
    monkeypatch.setattr(cli, "Brain", lambda cfg: FakeBrain())
    return tmp_path


class FakeTumblr:
    def __init__(self):
        self.recent_calls = 0

    def recent_comments(self):
        self.recent_calls += 1
        return []

    def recent_exchanges(self, limit=80, since=None):
        self.recent_calls += 1
        return []

    def recent_originals(self):
        return []

    def asks(self):
        return []


class FakeBrain:
    def __init__(self):
        self.source = None

    def set_recent_source(self, source):
        self.source = source

    def set_originals_source(self, source):
        self.originals_source = source

    def set_week_source(self, source):
        self.week_source = source


def test_run_wires_recent_comments_lazily(env, monkeypatch):
    seen = {}
    tumblr = FakeTumblr()
    monkeypatch.setattr(cli, "TumblrClient", lambda cfg: tumblr)

    def hm(t, brain, state, cfg, now):
        seen["source"] = brain.source
        return RunStats()

    monkeypatch.setattr(cli, "handle_mentions", hm)
    monkeypatch.setattr(cli, "handle_likes", lambda *a: RunStats())
    assert cli.main(["run"]) == 0
    assert seen["source"] == tumblr.recent_exchanges
    assert tumblr.recent_calls == 0  # not fetched until the brain needs it


def fake_handlers(monkeypatch, mentions=None, likes=None, calls=None):
    calls = calls if calls is not None else []

    def hm(tumblr, brain, state, cfg, now):
        calls.append("mentions")
        state.record_publish("someone")
        return mentions or RunStats(seen=2, published=1, skipped=1)

    def hl(tumblr, brain, state, cfg, now):
        calls.append("likes")
        return likes or RunStats()

    monkeypatch.setattr(cli, "handle_mentions", hm)
    monkeypatch.setattr(cli, "handle_likes", hl)
    return calls


def test_run_output_has_no_secrets(env, monkeypatch, capsys):
    fake_handlers(monkeypatch)
    assert cli.main(["run"]) == 0
    out = capsys.readouterr()
    text = out.out + out.err
    assert "mentions: seen=" in text
    assert "likes: seen=" in text
    for bad in ("gizliblog", PERSONA, SECRET_COMMENT):
        assert bad not in text


def test_run_saves_state(env, monkeypatch):
    fake_handlers(monkeypatch)
    cli.main(["run"])
    data = json.loads((env / "state.json").read_text(encoding="utf-8"))
    assert data["published_today"] == 1
    assert data["day"]


def test_run_stopped_skips_likes_but_saves_state(env, monkeypatch, capsys):
    calls = fake_handlers(monkeypatch, mentions=RunStats(seen=1, errors=1, stopped=True))
    assert cli.main(["run"]) == 0
    assert calls == ["mentions"]
    assert (env / "state.json").exists()
    assert "mentions: seen=1" in capsys.readouterr().out


def test_run_item_errors_exit_0(env, monkeypatch):
    fake_handlers(monkeypatch, mentions=RunStats(seen=1, errors=1))
    assert cli.main(["run"]) == 0


def test_run_prunes_with_handlers_window(env, monkeypatch):
    fake_handlers(monkeypatch)
    (env / "state.json").write_text(json.dumps({"handled": {"old": 1}}), encoding="utf-8")
    cli.main(["run"])
    assert "old" not in json.loads((env / "state.json").read_text(encoding="utf-8"))["handled"]


def test_link_command(env, monkeypatch, capsys):
    seen = {}

    def hl(url, tumblr, brain, state, cfg, now):
        seen["url"] = url
        return RunStats(seen=1, published=1)

    monkeypatch.setattr(cli, "handle_link", hl)
    assert cli.main(["link", "https://x.tumblr.com/post/1"]) == 0
    assert seen["url"] == "https://x.tumblr.com/post/1"
    assert "link: seen=1" in capsys.readouterr().out
    assert (env / "state.json").exists()


def test_explore_and_auth_refuse_in_actions(env, monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert cli.main(["explore"]) == 2
    assert cli.main(["auth"]) == 2


def test_config_error_exit_1_without_values(monkeypatch, capsys, tmp_path):
    for k in ("TUMBLR_BLOG", "TUMBLR_CONSUMER_KEY", "TUMBLR_OAUTH_TOKEN", "TUMBLR_OAUTH_SECRET"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TUMBLR_CONSUMER_SECRET", "topsecretvalue")
    assert cli.main(["run"]) == 1
    out = capsys.readouterr()
    assert "topsecretvalue" not in out.out + out.err


def test_unexpected_exception_exit_1_no_message(env, monkeypatch, capsys):
    def boom(*a):
        raise RuntimeError("leaky gizliblog detail")

    monkeypatch.setattr(cli, "handle_mentions", boom)
    assert cli.main(["run"]) == 1
    out = capsys.readouterr()
    assert "gizliblog" not in out.out + out.err


def test_explore_writes_json(env, monkeypatch, tmp_path):
    class C:
        def notifications(self, types, since=None):
            return [{"type": "x"}]

        def likes(self, after):
            return [{"id": 1}]

    monkeypatch.setattr(cli, "TumblrClient", lambda cfg: C())
    monkeypatch.chdir(tmp_path)
    assert cli.main(["explore"]) == 0
    assert json.loads((tmp_path / "explore-output" / "notifications.json").read_text())[0]["type"] == "x"
    assert json.loads((tmp_path / "explore-output" / "likes.json").read_text())[0]["id"] == 1


def test_auth_flow(monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("TUMBLR_CONSUMER_KEY", "ck")
    monkeypatch.setenv("TUMBLR_CONSUMER_SECRET", "cs")

    class S:
        def __init__(self, key, client_secret=None, **kw):
            assert (key, client_secret) == ("ck", "cs")

        def fetch_request_token(self, url):
            assert url == "https://www.tumblr.com/oauth/request_token"

        def authorization_url(self, url):
            return url + "?oauth_token=rt"

        def parse_authorization_response(self, url):
            return {"oauth_verifier": "v"}

        def fetch_access_token(self, url):
            assert url == "https://www.tumblr.com/oauth/access_token"
            return {"oauth_token": "AT", "oauth_token_secret": "AS"}

    import charbot.local_tools as lt

    monkeypatch.setattr(lt, "OAuth1Session", S)
    monkeypatch.setattr("builtins.input", lambda prompt="": "http://localhost/?oauth_token=rt&oauth_verifier=v")
    assert cli.main(["auth"]) == 0
    out = capsys.readouterr().out
    assert "TUMBLR_OAUTH_TOKEN=AT" in out and "TUMBLR_OAUTH_SECRET=AS" in out


def test_link_accepts_double_dash_separator(env, monkeypatch):
    seen = {}

    def hl(url, *a):
        seen["url"] = url
        return RunStats(seen=1)

    monkeypatch.setattr(cli, "handle_link", hl)
    assert cli.main(["link", "--", "https://x.tumblr.com/post/2"]) == 0
    assert seen["url"] == "https://x.tumblr.com/post/2"


@pytest.mark.parametrize(
    "provider,needed,other",
    [("", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"), ("claude", "ANTHROPIC_API_KEY", "GEMINI_API_KEY")],
)
def test_missing_provider_key_is_config_error(env, monkeypatch, capsys, provider, needed, other):
    from charbot.brain import Brain

    monkeypatch.setattr(cli, "Brain", Brain)
    monkeypatch.setenv("PROVIDER", provider)
    monkeypatch.delenv(needed, raising=False)
    monkeypatch.setenv(other, "other-key-value")
    calls = fake_handlers(monkeypatch)
    assert cli.main(["run"]) == 1
    err = capsys.readouterr().err
    assert "config error" in err and needed in err
    assert "other-key-value" not in err
    assert calls == []


def test_run_at_night_does_nothing_but_still_reports_and_saves(env, monkeypatch, capsys):
    calls = fake_handlers(monkeypatch)
    monkeypatch.setattr(cli, "is_quiet_hour", lambda now: True)
    assert cli.main(["run"]) == 0
    assert calls == []
    out = capsys.readouterr().out
    assert "mentions: seen=0" in out and "original: seen=0" in out
    assert (env / "state.json").exists()

import pytest

from charbot.config import Config, ConfigError, load_config

REQUIRED = {
    "TUMBLR_BLOG": "myblog",
    "TUMBLR_CONSUMER_KEY": "ck-value-1",
    "TUMBLR_CONSUMER_SECRET": "cs-value-2",
    "TUMBLR_OAUTH_TOKEN": "ot-value-3",
    "TUMBLR_OAUTH_SECRET": "os-value-4",
    "PERSONA": "ben bir karakterim",
}


def test_load_config_reads_required_vars():
    cfg = load_config(dict(REQUIRED))
    assert isinstance(cfg, Config)
    assert cfg.blog_name == "myblog"
    assert cfg.consumer_key == "ck-value-1"
    assert cfg.consumer_secret == "cs-value-2"
    assert cfg.oauth_token == "ot-value-3"
    assert cfg.oauth_secret == "os-value-4"
    assert cfg.persona == "ben bir karakterim"
    assert cfg.model == "claude-opus-5-5"
    assert cfg.daily_limit == 30
    assert cfg.per_blog_limit == 3


def test_missing_required_var_raises_without_echoing_values():
    env = dict(REQUIRED)
    del env["TUMBLR_OAUTH_SECRET"]
    with pytest.raises(ConfigError) as exc:
        load_config(env)
    msg = str(exc.value)
    assert "TUMBLR_OAUTH_SECRET" in msg
    for name, value in env.items():
        assert value not in msg


def test_persona_falls_back_to_file(tmp_path):
    p = tmp_path / "p.md"
    p.write_text("dosyadan karakter", encoding="utf-8")
    env = dict(REQUIRED)
    del env["PERSONA"]
    env["PERSONA_FILE"] = str(p)
    assert load_config(env).persona == "dosyadan karakter"


def test_limits_overridable():
    env = dict(REQUIRED, DAILY_LIMIT="5", PER_BLOG_LIMIT="2")
    cfg = load_config(env)
    assert cfg.daily_limit == 5
    assert cfg.per_blog_limit == 2


def test_persona_required_in_actions(tmp_path):
    env = dict(REQUIRED)
    del env["PERSONA"]
    env["GITHUB_ACTIONS"] = "true"
    with pytest.raises(ConfigError, match="PERSONA"):
        load_config(env)


@pytest.mark.parametrize("raw", ["  MyBlog ", "myblog.tumblr.com", "MyBlog.Tumblr.Com\n"])
def test_blog_name_normalised(raw):
    assert load_config(dict(REQUIRED, TUMBLR_BLOG=raw)).blog_name == "myblog"

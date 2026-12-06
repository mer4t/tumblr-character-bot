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
    assert cfg.model == "gemini-3.8-flash"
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


def test_provider_defaults_to_gemini_with_gemini_model():
    cfg = load_config(dict(REQUIRED))
    assert cfg.provider == "gemini"
    assert cfg.model == "gemini-3.8-flash"


@pytest.mark.parametrize("raw", ["", "gemini", " Gemini "])
def test_provider_gemini_values(raw):
    assert load_config(dict(REQUIRED, PROVIDER=raw)).provider == "gemini"


def test_provider_claude_uses_claude_model():
    cfg = load_config(dict(REQUIRED, PROVIDER="claude"))
    assert cfg.provider == "claude"
    assert cfg.model == "claude-opus-5-5"


def test_model_env_overrides_provider_default():
    assert load_config(dict(REQUIRED, MODEL="m-1")).model == "m-1"
    assert load_config(dict(REQUIRED, PROVIDER="claude", MODEL="m-2")).model == "m-2"


def test_unknown_provider_raises_naming_only_the_variable():
    with pytest.raises(ConfigError) as exc:
        load_config(dict(REQUIRED, PROVIDER="openai-secret-xyz"))
    msg = str(exc.value)
    assert "PROVIDER" in msg
    assert "openai-secret-xyz" not in msg


def test_api_keys_read_from_env():
    cfg = load_config(dict(REQUIRED, GEMINI_API_KEY="g-key-9", ANTHROPIC_API_KEY="a-key-8"))
    assert cfg.gemini_api_key == "g-key-9"
    assert cfg.anthropic_api_key == "a-key-8"


def test_api_keys_not_required_locally():
    cfg = load_config(dict(REQUIRED))
    assert cfg.gemini_api_key == "" and cfg.anthropic_api_key == ""


def test_gemini_key_required_in_actions():
    env = dict(REQUIRED, GITHUB_ACTIONS="true", ANTHROPIC_API_KEY="a-key-8")
    with pytest.raises(ConfigError) as exc:
        load_config(env)
    msg = str(exc.value)
    assert "GEMINI_API_KEY" in msg and "ANTHROPIC_API_KEY" not in msg
    assert "a-key-8" not in msg


def test_anthropic_key_required_in_actions_only_for_claude():
    env = dict(REQUIRED, GITHUB_ACTIONS="true", PROVIDER="claude", GEMINI_API_KEY="g-key-9")
    with pytest.raises(ConfigError) as exc:
        load_config(env)
    msg = str(exc.value)
    assert "ANTHROPIC_API_KEY" in msg and "GEMINI_API_KEY" not in msg
    assert load_config(dict(env, ANTHROPIC_API_KEY="a")).provider == "claude"
    assert load_config(dict(REQUIRED, GITHUB_ACTIONS="true", GEMINI_API_KEY="g")).provider == "gemini"


def test_config_model_defaults_follow_provider_when_built_directly():
    base = dict(blog_name="b", consumer_key="k", consumer_secret="s",
                oauth_token="t", oauth_secret="o", persona="p")
    assert Config(**base).model == "gemini-3.8-flash"
    assert Config(**base, provider="claude").model == "claude-opus-5-5"
    assert Config(**base, provider="claude", model="x").model == "x"


def test_tag_and_pacing_settings():
    from charbot.config import load_config

    env = {"TUMBLR_BLOG": "b", "TUMBLR_CONSUMER_KEY": "k", "TUMBLR_CONSUMER_SECRET": "s",
           "TUMBLR_OAUTH_TOKEN": "t", "TUMBLR_OAUTH_SECRET": "o", "PERSONA": "p",
           "REBLOG_TAGS": "#Sig  Tag, okey,,sig tag", "TRIGGER_TAG": " #CallTag ",
           "LIKES_PER_RUN": "1", "ORIGINAL_TAGS": "own, #Sig Tag", "ASK_TAGS": "q,"}
    c = load_config(env)
    assert c.reblog_tags == ("Sig Tag", "okey")
    assert c.trigger_tag == "calltag"
    assert c.likes_per_run == 1
    assert c.original_tags == ("own", "Sig Tag") and c.ask_tags == ("q",)
    plain = load_config({k: v for k, v in env.items()
                         if k not in ("REBLOG_TAGS", "TRIGGER_TAG", "LIKES_PER_RUN",
                                      "ORIGINAL_TAGS", "ASK_TAGS")})
    assert plain.original_tags == () and plain.ask_tags == ()
    assert plain.reblog_tags == () and plain.trigger_tag == "" and plain.likes_per_run == 2


def test_special_tags_from_env():
    assert load_config(dict(REQUIRED)).special_tags == {}
    cfg = load_config({**REQUIRED, "SPECIAL_TAGS": " poll=Site Meclisi, #anket ; episode=dizi;"
                                                   " awards= ; riddle=bilmece"})
    assert cfg.special_tags == {"poll": ("Site Meclisi", "anket"), "episode": ("dizi",),
                                "riddle": ("bilmece",)}
    with pytest.raises(ConfigError) as e:
        load_config({**REQUIRED, "SPECIAL_TAGS": "gizli-deger"})
    assert "gizli-deger" not in str(e.value)

import json
from pathlib import Path

import pytest

from charbot.posts import PostRef, parse_post_url, post_context_from_api

FIX = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def test_parse_post_url():
    ref = PostRef("someblog", "123456789")
    assert parse_post_url("https://www.tumblr.com/someblog/123456789/slug") == ref
    assert parse_post_url("https://someblog.tumblr.com/post/123456789/slug") == ref
    assert parse_post_url("https://tumblr.com/someblog/123456789") == ref
    with pytest.raises(ValueError):
        parse_post_url("https://example.com/x")


def test_post_context_flattens_trail_and_media():
    ctx = post_context_from_api(load("post_reblog_trail.json"))
    assert ctx.text.split("\n") == [
        "firstblog: look at my drawing [görsel: a red fox]",
        "midblog: [görsel] wow",
        "lastblog: so true",
    ]
    assert ctx.has_media is True
    assert ctx.reblog_key == "rk_trail"
    assert ctx.blog_uuid == "t:lastuuid"
    assert ctx.blog_name == "lastblog"
    assert ctx.post_id == "777000222"
    assert ctx.tags == ["art"]


def test_plain_post():
    ctx = post_context_from_api(load("post_npf.json"))
    assert ctx.text == "plainblog: good morning everyone tea is ready"
    assert ctx.has_media is False
    assert ctx.blog_uuid == "t:plainuuid"


def test_numeric_id_fallback():
    ctx = post_context_from_api(
        {"id": 42, "blog": {"name": "b", "uuid": "t:b"}, "reblog_key": "k", "content": []}
    )
    assert ctx.post_id == "42"
    assert ctx.blog_uuid == "t:b"
    assert ctx.text == ""

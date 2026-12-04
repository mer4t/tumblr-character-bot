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
    # Seen live in /user/likes post_url for some blogs.
    assert parse_post_url("https://www.tumblr.com/blog/view/someblog/123456789") == ref
    with pytest.raises(ValueError):
        parse_post_url("https://www.tumblr.com/blog/view/someblog")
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


def test_post_context_tolerates_malformed_parts():
    post = {
        "id_string": "5",
        "blog_name": "b",
        "blog": "not-a-dict",
        "content": [{"type": "text", "text": "ok"}, "junk", None, {"type": "text", "text": 7}],
        "trail": ["junk", {"blog": {"name": "t"}, "content": "not-a-list"},
                  {"blog": {"name": "u"}, "content": [{"type": "text", "text": "trail"}]}],
        "tags": "notalist",
    }
    ctx = post_context_from_api(post)
    assert ctx.text == "u: trail\nb: ok"
    assert ctx.tags == []
    assert ctx.blog_name == "b" and ctx.post_id == "5"


def test_post_context_non_list_content_and_trail():
    ctx = post_context_from_api({"id": 3, "blog_name": "b", "content": {"x": 1}, "trail": 5})
    assert ctx.text == "" and ctx.post_id == "3"


def test_post_context_rejects_non_dict_post():
    with pytest.raises(TypeError):
        post_context_from_api([])


def _img(width, url=None, kind="image/jpeg", **extra):
    return {"type": kind, "width": width, "url": url or f"https://64.media.tumblr.com/x/s{width}.jpg", **extra}


def test_image_urls_pick_mid_size_and_number_across_trail():
    post = {
        "blog_name": "b", "id_string": "1",
        "trail": [{"blog": {"name": "first"}, "content": [
            {"type": "image", "media": [_img(1280), _img(640), _img(400), _img(75)]},
        ]}],
        "content": [
            {"type": "text", "text": "hi"},
            {"type": "image", "media": [_img(500), _img(250)], "alt_text": "a cat"},
        ],
    }
    ctx = post_context_from_api(post)
    assert ctx.image_urls == (
        "https://64.media.tumblr.com/x/s640.jpg",
        "https://64.media.tumblr.com/x/s500.jpg",
    )
    assert "first: [görsel 1]" in ctx.text
    assert "b: hi [görsel 2: a cat]" in ctx.text


def test_image_urls_large_only_gif_poster_and_bad_entries():
    poster = {"type": "image/jpeg", "width": 480, "url": "https://64.media.tumblr.com/p.jpg"}
    post = {"blog_name": "b", "id_string": "1", "content": [
        {"type": "image", "media": [_img(2048), _img(1280)]},
        {"type": "image", "media": [_img(480, kind="image/gif", poster=poster)]},
        {"type": "image", "media": [_img(400, kind="image/gif")]},
        {"type": "image", "media": [_img(400, url="http://64.media.tumblr.com/plain.jpg"), "junk", {}]},
    ]}
    ctx = post_context_from_api(post)
    assert ctx.image_urls == ("https://64.media.tumblr.com/x/s1280.jpg", "https://64.media.tumblr.com/p.jpg")
    assert ctx.text == "b: [görsel 1] [görsel 2] [görsel] [görsel]"
    assert ctx.has_media


def test_ask_context_uses_ask_blocks_and_asker():
    from charbot.posts import ask_context

    post = {"blog_name": "own", "id_string": "5",
            "content": [{"type": "text", "text": "soru?"}, {"type": "text", "text": "eski cevap"}],
            "layout": [{"type": "ask", "blocks": [0, 7]}]}
    assert ask_context(post, "bee").text == "bee: soru?"
    assert ask_context(post, None).text == "anonim: soru?"


def _api_post(**extra):
    post = {"id_string": "5", "blog_name": "bee", "tags": [],
            "content": [{"type": "text", "text": "bugün kek yaptım"}], "trail": []}
    post.update(extra)
    return post


@pytest.mark.parametrize("extra", [
    {"tags": ["NSFW"]},
    {"tags": ["#18+"]},
    {"tags": ["not safe", "nsfw art"]},
    {"tags": ["Only Fans link"]},
    {"tags": ["ifşa"]},
    {"content": [{"type": "text", "text": "yeni porno sitesi"}]},
    {"content": [{"type": "text", "text": "OnlyFans hesabım biyoda"}]},
    {"content": [{"type": "text", "text": "+18 içerik"}]},
    {"trail": [{"blog": {"name": "x"}, "content": [{"type": "text", "text": "nsfw ahead"}]}]},
    {"is_nsfw": True},
    {"community_label": "mature"},
    {"community_labels": {"has_community_label": True, "categories": ["sexual_themes"]}},
    {"classification": "explicit"},
    {"blog": {"name": "bee", "is_adult": True}},
])
def test_adult_posts_are_flagged_by_tags_text_or_labels(extra):
    assert post_context_from_api(_api_post(**extra)).adult


@pytest.mark.parametrize("extra", [
    {},
    {"tags": ["foodporn", "kek", "sexy food"]},  # whole tags/words only
    {"content": [{"type": "text", "text": "2018+ yılları arası, sussex gezisi"}]},
    {"community_labels": {"has_community_label": False, "categories": []}},
    {"community_label": "none"},
    {"classification": "clean"},
    {"is_nsfw": False, "blog": {"name": "bee", "is_adult": False}},
])
def test_ordinary_posts_are_not_flagged(extra):
    assert not post_context_from_api(_api_post(**extra)).adult


def test_ask_text_is_checked_too():
    from charbot.posts import ask_context

    ask = {"id_string": "7", "blog_name": "ownblog", "tags": [],
           "content": [{"type": "text", "text": "nudes atar mısın"}],
           "layout": [{"type": "ask", "blocks": [0]}]}
    assert ask_context(ask, "bee").adult
    ask["content"][0]["text"] = "kek tarifi verir misin"
    assert not ask_context(ask, "bee").adult

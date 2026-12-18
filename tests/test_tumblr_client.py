import json

import pytest
import responses

from charbot.config import Config
from charbot.posts import PostContext
from charbot.tumblr_client import TumblrClient, TumblrError

BASE = "https://api.tumblr.com/v2"


@pytest.fixture
def client():
    cfg = Config(
        blog_name="ownblog",
        consumer_key="ck",
        consumer_secret="cs",
        oauth_token="ot",
        oauth_secret="os",
        persona="p",
    )
    return TumblrClient(cfg)


def ok(response):
    return {"meta": {"status": 200, "msg": "OK"}, "response": response}


@responses.activate
def test_reblog_posts_expected_json(client):
    responses.add(responses.POST, f"{BASE}/blog/ownblog/posts", json=ok({"id": "999"}), status=201)
    parent = PostContext("pb", "t:pu", "123", "rk", "pb: hi", [], False)
    content = [{"type": "text", "text": "hey"}]
    assert client.reblog(parent, content, "published") == "999"
    req = responses.calls[0].request
    ua = req.headers["User-Agent"]
    assert (ua.decode() if isinstance(ua, bytes) else ua) == "tumblr-character-bot/1.0"
    body = json.loads(req.body)
    assert body["parent_tumblelog_uuid"] == "t:pu"
    assert body["parent_post_id"] == "123"
    assert body["reblog_key"] == "rk"
    assert body["content"] == content
    assert body["state"] == "published"


@responses.activate
def test_create_draft_note(client):
    responses.add(responses.POST, f"{BASE}/blog/ownblog/posts", json=ok({"id": 7}), status=201)
    assert client.create_draft_note("note") == "7"
    body = json.loads(responses.calls[0].request.body)
    assert body == {"content": [{"type": "text", "text": "note"}], "state": "draft"}


@responses.activate
def test_error_raises_tumblr_error_with_subcode(client):
    responses.add(
        responses.POST,
        f"{BASE}/blog/ownblog/posts",
        json={"meta": {"status": 403, "msg": "Forbidden"}, "response": [], "errors": [{"code": 8023}]},
        status=403,
    )
    with pytest.raises(TumblrError) as ei:
        client.create_draft_note("x")
    assert ei.value.status == 403
    assert ei.value.subcode == 8023


@responses.activate
def test_meta_status_error_with_http_200(client):
    responses.add(
        responses.GET,
        f"{BASE}/blog/b/info",
        json={"meta": {"status": 404, "msg": "Not Found"}, "response": []},
        status=200,
    )
    with pytest.raises(TumblrError) as ei:
        client.blog_info("b")
    assert ei.value.status == 404
    assert ei.value.subcode is None


@responses.activate
def test_non_json_error(client):
    responses.add(responses.GET, f"{BASE}/blog/b/info", body="<html>", status=502)
    with pytest.raises(TumblrError) as ei:
        client.blog_info("b")
    assert ei.value.status == 502


@responses.activate
def test_notifications_passes_types(client):
    responses.add(
        responses.GET, f"{BASE}/blog/ownblog/notifications", json=ok({"notifications": [{"id": 1}]})
    )
    out = client.notifications(["mention_in_post", "mention_in_reply"])
    assert out == [{"id": 1}]
    url = responses.calls[0].request.url
    # Live check: Tumblr rejects OAuth1-signed "types[]" params with 401 (code 1016);
    # indexed keys types[0], types[1] are accepted and filter correctly.
    assert "types%5B0%5D=mention_in_post" in url or "types[0]=mention_in_post" in url
    assert "types%5B1%5D=mention_in_reply" in url or "types[1]=mention_in_reply" in url
    assert "types%5B%5D" not in url and "types[]" not in url
    assert "rollups=false" in url


@responses.activate
def test_notifications_without_types_sends_no_filter(client):
    responses.add(responses.GET, f"{BASE}/blog/ownblog/notifications", json=ok({"notifications": []}))
    client.notifications([])
    assert "types" not in responses.calls[0].request.url


@responses.activate
def test_likes_with_after(client):
    responses.add(responses.GET, f"{BASE}/user/likes", json=ok({"liked_posts": [{"id": 2}], "liked_count": 1}))
    assert client.likes(100) == [{"id": 2}]
    assert "after=100" in responses.calls[0].request.url
    client.likes(None)
    assert "after" not in responses.calls[1].request.url


@responses.activate
def test_get_post_plain_and_wrapped(client):
    responses.add(responses.GET, f"{BASE}/blog/b/posts/5", json=ok({"id_string": "5"}))
    assert client.get_post("b", "5") == {"id_string": "5"}
    assert "post_format=npf" in responses.calls[0].request.url
    responses.add(responses.GET, f"{BASE}/blog/b/posts/6", json=ok({"post": {"id_string": "6"}}))
    assert client.get_post("b", "6") == {"id_string": "6"}


@responses.activate
def test_blog_info(client):
    responses.add(responses.GET, f"{BASE}/blog/b/info", json=ok({"blog": {"name": "b", "uuid": "t:b"}}))
    assert client.blog_info("b")["uuid"] == "t:b"


@responses.activate
def test_network_error_becomes_status_zero(client):
    import requests

    responses.add(
        responses.POST, f"{BASE}/blog/ownblog/posts",
        body=requests.ConnectionError("secret-detail"),
    )
    with pytest.raises(TumblrError) as ei:
        client.create_draft_note("x")
    assert ei.value.status == 0
    assert "secret-detail" not in str(ei.value)
    assert ei.value.__cause__ is None and ei.value.__suppress_context__


@responses.activate
@pytest.mark.parametrize("body", [ok({}), ok([]), ok(None)])
def test_create_without_id_returns_empty(client, body):
    responses.add(responses.POST, f"{BASE}/blog/ownblog/posts", json=body, status=201)
    assert client.create_draft_note("x") == ""


@responses.activate
def test_list_endpoints_tolerate_odd_shapes(client):
    responses.add(responses.GET, f"{BASE}/blog/ownblog/notifications", json=ok([]))
    responses.add(responses.GET, f"{BASE}/user/likes", json=ok({"liked_posts": "nope"}))
    assert client.notifications(["mention_in_post"]) == []
    assert client.likes(None) == []

def test_recent_comments_returns_own_reblog_text(client):
    import responses as r

    with r.RequestsMock() as rsps:
        rsps.add(r.GET, f"{BASE}/blog/ownblog/posts", json=ok({"posts": [
            {"trail": [{"x": 1}], "content": [{"type": "text", "text": " newest "}, {"type": "image"}]},
            {"trail": [], "content": [{"type": "text", "text": "own original post"}]},
            {"trail": [{"x": 1}], "content": []},
            "junk",
            {"trail": [{"x": 1}], "content": [{"type": "text", "text": "older"}, {"type": "text", "text": "two"}]},
        ]}))
        assert client.recent_comments(limit=7) == ["newest", "older two"]
        q = rsps.calls[0].request.url
        assert "npf=true" in q and "limit=7" in q


def test_reblog_sends_tags_and_tagged_lists_posts(client):
    import responses as r

    parent = PostContext("pb", "t:pu", "123", "rk", "pb: hi", [], False)
    with r.RequestsMock() as rsps:
        rsps.add(r.POST, f"{BASE}/blog/ownblog/posts", json=ok({"id": "1"}))
        rsps.add(r.POST, f"{BASE}/blog/ownblog/posts", json=ok({"id": "2"}))
        rsps.add(r.GET, f"{BASE}/tagged", json=ok([{"id": 1}]))
        client.reblog(parent, [], "published", tags=("sig tag", "okey"))
        client.reblog(parent, [], "published")
        assert client.tagged("calltag") == [{"id": 1}]
        first = json.loads(rsps.calls[0].request.body)
        second = json.loads(rsps.calls[1].request.body)
        assert first["tags"] == "sig tag,okey" and "tags" not in second
        assert "tag=calltag" in rsps.calls[2].request.url


def test_create_post_and_recent_originals(client):
    import responses as r

    with r.RequestsMock() as rsps:
        rsps.add(r.POST, f"{BASE}/blog/ownblog/posts", json=ok({"id": "7"}))
        rsps.add(r.GET, f"{BASE}/blog/ownblog/posts", json=ok({"posts": [
            {"trail": [{"x": 1}], "content": [{"type": "text", "text": "a reblog"}]},
            {"trail": [], "content": [{"type": "text", "text": "own post"}]},
            {"content": [{"type": "text", "text": "own two"}]},
        ]}))
        assert client.create_post("merhaba", ("sig", "sokak")) == "7"
        body = json.loads(rsps.calls[0].request.body)
        assert body == {"content": [{"type": "text", "text": "merhaba"}], "state": "published",
                        "tags": "sig,sokak"}
        assert client.recent_originals() == ["own post", "own two"]


def test_asks_and_answer_ask(client):
    import responses as r

    a = {"id_string": "55", "content": [{"type": "text", "text": "q"}],
         "layout": [{"type": "ask", "blocks": [0], "attribution": {"type": "blog"}}, {"type": "rows"}]}
    with r.RequestsMock() as rsps:
        rsps.add(r.GET, f"{BASE}/blog/ownblog/posts/submission", json=ok({"posts": [a]}))
        rsps.add(r.PUT, f"{BASE}/blog/ownblog/posts/55", json=ok({"id": "56"}))
        assert client.asks() == [a]
        assert "npf=true" in rsps.calls[0].request.url
        client.answer_ask(a, "cevap", ("sig",))
        body = json.loads(rsps.calls[1].request.body)
        assert body == {
            "content": [{"type": "text", "text": "q"}, {"type": "text", "text": "cevap"}],
            "layout": [{"type": "ask", "blocks": [0], "attribution": {"type": "blog"}}],
            "state": "published", "tags": "sig",
        }


def test_recent_comments_pages_until_enough(client):
    import responses as r

    page = [{"trail": [{"x": 1}], "content": [{"type": "text", "text": f"c{i}"}]} for i in range(20)]
    with r.RequestsMock() as rsps:
        rsps.add(r.GET, f"{BASE}/blog/ownblog/posts", json=ok({"posts": page}))
        rsps.add(r.GET, f"{BASE}/blog/ownblog/posts", json=ok({"posts": page[:5]}))
        got = client.recent_comments(limit=30)
        assert len(got) == 25  # second page was short, so paging stopped
        assert "offset=0" in rsps.calls[0].request.url and "limit=20" in rsps.calls[0].request.url
        assert "offset=20" in rsps.calls[1].request.url and "limit=10" in rsps.calls[1].request.url


def test_recent_originals_look_past_the_reblogs_for_two_weeks(client):
    """Most posts are reblogs with the same tags: own posts are found among them,
    page after page, back to the cutoff; polls come as text."""
    import responses as r

    now = 1_800_000_000
    reblogs = [{"trail": [{"x": 1}], "timestamp": now - 60,
                "content": [{"type": "text", "text": "a reblog"}]}] * 19
    first = [*reblogs, {"trail": [], "timestamp": now - 3600,
                        "content": [{"type": "text", "text": "yorgan"}]}]
    second = [{"trail": [], "timestamp": now - 5 * 86400, "content": [
                  {"type": "text", "text": "anket vakti"},
                  {"type": "poll", "question": "tabak?", "answers": [
                      {"answer_text": "kek"}, {"answer_text": "meyve"}]}]},
              {"trail": [], "timestamp": now - 15 * 86400,
               "content": [{"type": "text", "text": "too old"}]}]
    with r.RequestsMock() as rsps:
        rsps.add(r.GET, f"{BASE}/blog/ownblog/posts", json=ok({"posts": first}))
        rsps.add(r.GET, f"{BASE}/blog/ownblog/posts", json=ok({"posts": second}))
        got = client.recent_originals(since=now - 14 * 86400)
        assert got == ["yorgan", "anket vakti tabak?: kek / meyve"]
        assert "tag=" not in rsps.calls[0].request.url
        assert len(rsps.calls) == 2


def test_own_series_texts_read_by_series_tag(client):
    import responses as r

    with r.RequestsMock() as rsps:
        rsps.add(r.GET, f"{BASE}/blog/ownblog/posts", json=ok({"posts": [
            {"trail": [], "content": [{"type": "text", "text": "salı bilmecesi"}]},
            {"trail": [{"x": 1}], "content": [{"type": "text", "text": "cevap nar"}]},
        ]}))
        assert client.own_series_texts("riddletag") == ["salı bilmecesi"]
        assert "tag=riddletag" in rsps.calls[0].request.url


def test_recent_exchanges_pairs_comments_with_who_they_answered(client):
    import responses as r

    def reblog(ts, *trail, mine, last_id=None):
        items = [{"blog": {"name": b}, "content": [{"type": "text", "text": t}]}
                 for b, t in trail]
        if last_id:
            items[-1]["post"] = {"id": last_id}
        return {"timestamp": ts, "content": [{"type": "text", "text": mine}], "trail": items}

    posts = [
        reblog(300, ("bee", "ilk"), ("ownblog", "cevabım"), ("bee", "geri yazdım"), mine="yine ben"),
        reblog(200, ("ant", "kek yaptım"), mine="ellerine sağlık", last_id="835072324762058752"),
        {"timestamp": 150, "trail": [], "content": [{"type": "text", "text": "own post"}]},
        reblog(100, ("old", "eski"), mine="eski cevap"),
    ]
    with r.RequestsMock() as rsps:
        rsps.add(r.GET, f"{BASE}/blog/ownblog/posts", json=ok({"posts": posts}))
        got = client.recent_exchanges(limit=10, since=120)
    assert got == [
        {"blog": "bee", "theirs": "geri yazdım", "mine": "yine ben", "conversation": True,
         "at": 300, "theirs_at": None},
        {"blog": "ant", "theirs": "kek yaptım", "mine": "ellerine sağlık", "conversation": False,
         "at": 200, "theirs_at": 1796387028},
    ]  # the own post is not an exchange; reading stopped at the post older than `since`


@responses.activate
def test_reply_body_and_reply_notes(client):
    responses.add(responses.POST, f"{BASE}/user/post/reply", json=ok({"reply_id": "77"}))
    assert client.reply("pb", "5", "rk", "selam", parent_reply_id="9") == "77"
    body = json.loads(responses.calls[0].request.body)
    assert body == {"post_id": "5", "reblog_key": "rk", "tumblelog": "pb", "reply_as": "ownblog",
                    "reply_text": "selam", "parent_reply_id": "9", "target_reply_id": "9"}
    responses.add(responses.POST, f"{BASE}/user/post/reply", json=ok({}))
    assert client.reply("pb", "5", "rk", "@x selam", formatting=[{"type": "mention"}]) is None
    body = json.loads(responses.calls[1].request.body)
    assert "parent_reply_id" not in body and body["formatting"] == [{"type": "mention"}]
    responses.add(responses.POST, f"{BASE}/user/post/reply", status=404,
                  json={"meta": {"status": 404, "msg": "Not Found"}, "response": []})
    with pytest.raises(TumblrError) as e:
        client.reply("pb", "5", "rk", "x", parent_reply_id="1")
    assert e.value.status == 404
    responses.add(responses.GET, f"{BASE}/blog/ownblog/notes", json=ok({"notes": [
        {"type": "reply", "blog_name": "a", "timestamp": 1.5}, {"type": "like", "blog_name": "b"}]}))
    assert client.reply_notes("ownblog", "5") == [{"type": "reply", "blog_name": "a", "timestamp": 1.5}]
    assert "mode=replies" in responses.calls[-1].request.url


@responses.activate
def test_notifications_page_back_until_since(client):
    url = f"{BASE}/blog/ownblog/notifications"
    responses.add(responses.GET, url, json=ok({"notifications": [{"id": 3, "timestamp": 300},
                                                                  {"id": 2, "timestamp": 200}]}))
    responses.add(responses.GET, url, json=ok({"notifications": [{"id": 1, "timestamp": 100}]}))
    out = client.notifications(["reblog"], since=150)
    assert [n["id"] for n in out] == [3, 2, 1]
    assert "before=200" in responses.calls[1].request.url
    # without `since`, one page as before
    responses.calls.reset()
    client.notifications(["reblog"])
    assert len(responses.calls) == 1


@responses.activate
def test_notifications_paging_stops_at_max_pages(client):
    url = f"{BASE}/blog/ownblog/notifications"
    for i in range(10):
        responses.add(responses.GET, url, json=ok({"notifications": [{"id": i, "timestamp": 1000 - i}]}))
    client.notifications(["reblog"], since=1, max_pages=3)
    assert len(responses.calls) == 3


@responses.activate
def test_create_blocks_and_poll_results(client):
    responses.add(responses.POST, f"{BASE}/blog/ownblog/posts", json=ok({"id": 77}))
    assert client.create_blocks([{"type": "text", "text": "x"}], ("a", "b")) == "77"
    body = json.loads(responses.calls[0].request.body)
    assert body["state"] == "published" and body["tags"] == "a,b"
    responses.add(responses.GET, f"{BASE}/polls/ownblog/77/P/results",
                  json=ok({"results": {"A": 3, "B": "x"}, "timestamp": 1}))
    assert client.poll_results("ownblog", "77", "P") == {"A": 3}

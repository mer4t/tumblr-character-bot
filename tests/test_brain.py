import json
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from charbot.brain import Brain, Decision
from charbot.config import Config
from charbot.posts import PostContext


class FakeClient:
    def __init__(self, response=None, error=None):
        self.calls = []
        self._response = response
        self._error = error
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if self._error:
            raise self._error
        return self._response


def _resp(text=None, stop_reason="end_turn", extra=()):
    content = list(extra)
    if text is not None:
        content.append(SimpleNamespace(type="text", text=text))
    return SimpleNamespace(stop_reason=stop_reason, content=content)


def _make_cfg():
    return Config(
        blog_name="b",
        consumer_key="ck",
        consumer_secret="cs",
        oauth_token="t",
        oauth_secret="s",
        persona="PERSONA-TEXT-123",
        model="test-model",
    )


CTX = PostContext("blog", "uuid", "1", "rk", "POST-BODY-TEXT", ["a", "b"], False)


def _decide(client, **kw):
    return Brain(_make_cfg(), client=client).decide(CTX, trigger="mention_post", **kw)


def test_reply_decision_parsed():
    c = FakeClient(_resp('{"action":"reply","comment":"of","reason":"ok"}'))
    assert _decide(c) == Decision("reply", "of", "ok")


def test_thinking_and_fallback_blocks_ignored():
    extra = [SimpleNamespace(type="thinking", text=None), SimpleNamespace(type="fallback", text=None)]
    c = FakeClient(_resp('{"action":"sensitive","comment":"c","reason":"r"}', extra=extra))
    assert _decide(c).action == "sensitive"


def test_request_shape():
    c = FakeClient(_resp('{"action":"skip","comment":"","reason":"r"}'))
    Brain(_make_cfg(), client=c).decide(
        CTX, trigger="mention_reply", tagger="someone", tagger_is_author=False, reply_text="REPLY-BODY"
    )
    kw = c.calls[0]
    assert kw["model"] == "test-model"
    assert kw["max_tokens"] == 16000
    assert kw["betas"] == ["server-side-fallback-2026-07-01"]
    assert kw["fallbacks"] == "default"
    assert kw["output_config"]["effort"] == "medium"
    fmt = kw["output_config"]["format"]
    assert fmt["type"] == "json_schema"
    assert fmt["schema"]["additionalProperties"] is False
    assert sorted(fmt["schema"]["required"]) == ["action", "comment", "reason"]
    for banned in ("thinking", "temperature", "top_p", "top_k"):
        assert banned not in kw
    assert "PERSONA-TEXT-123" in kw["system"]
    assert "POST-BODY-TEXT" not in kw["system"]
    user = kw["messages"][0]["content"]
    assert "POST-BODY-TEXT" in user and "REPLY-BODY" in user
    assert "someone" in user and "mention_reply" in user


def test_refusal_becomes_skip():
    c = FakeClient(_resp(None, stop_reason="refusal"))
    d = _decide(c)
    assert d.action == "skip" and d.reason == "refusal" and d.comment == ""


def test_invalid_json_becomes_skip():
    d = _decide(FakeClient(_resp("not json")))
    assert d == Decision("skip", "", "invalid_output")


def test_no_text_block_becomes_skip():
    d = _decide(FakeClient(_resp(None)))
    assert d == Decision("skip", "", "invalid_output")


def test_reply_with_empty_comment_becomes_skip():
    d = _decide(FakeClient(_resp(json.dumps({"action": "reply", "comment": " ", "reason": "r"}))))
    assert d == Decision("skip", "", "invalid_output")


def test_unknown_action_becomes_skip():
    d = _decide(FakeClient(_resp('{"action":"x","comment":"c","reason":"r"}')))
    assert d == Decision("skip", "", "invalid_output")


def test_api_error_propagates():
    err = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))
    with pytest.raises(anthropic.APIConnectionError):
        _decide(FakeClient(error=err))

from charbot.npf import Mention, build_comment_content


def test_build_comment_content_with_mention():
    out = build_comment_content("ayy yine mi", Mention("ali", "t:abc", "https://ali.tumblr.com"))
    assert out == [
        {
            "type": "text",
            "text": "@ali ayy yine mi",
            "formatting": [
                {
                    "start": 0,
                    "end": 4,
                    "type": "mention",
                    "blog": {"uuid": "t:abc", "name": "ali", "url": "https://ali.tumblr.com"},
                }
            ],
        }
    ]


def test_build_comment_content_splits_paragraphs():
    out = build_comment_content("a\n\nb", None)
    assert out == [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]


def test_mention_only_on_first_paragraph():
    out = build_comment_content("a\n\nb", Mention("ali", "t:abc", "u"))
    assert out[0]["text"] == "@ali a"
    assert "formatting" in out[0]
    assert out[1] == {"type": "text", "text": "b"}

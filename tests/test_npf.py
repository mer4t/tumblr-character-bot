import pytest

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


ALI = Mention("ali", "t:abc", "u")


@pytest.mark.parametrize("comment", ["@ali ayy yine mi", "@Ali, ayy yine mi", "  @ALI: ayy yine mi",
                                     "@ali — ayy yine mi"])
def test_leading_tagger_mention_not_doubled(comment):
    assert build_comment_content(comment, ALI)[0]["text"] == "@ali ayy yine mi"


def test_other_leading_mentions_kept():
    assert build_comment_content("@alice hi", ALI)[0]["text"] == "@ali @alice hi"
    assert build_comment_content("@ali-x hi", ALI)[0]["text"] == "@ali @ali-x hi"


def test_leading_mention_kept_without_attached_mention():
    assert build_comment_content("@ali hi", None)[0]["text"] == "@ali hi"

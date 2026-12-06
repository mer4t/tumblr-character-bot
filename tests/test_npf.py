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


def test_poll_block_and_text_blocks_with_mentions():
    from charbot.npf import Mention, poll_block, text_blocks

    p = poll_block("soru?" * 30, ["a", "b", "c", "d", "e"], 3600)
    assert p["type"] == "poll" and len(p["question"]) == 80 and len(p["answers"]) == 4
    assert p["settings"]["expire_after"] == 3600 and p["client_id"] != p["answers"][0]["client_id"]
    blocks = text_blocks("Bravo @Bee ve @ant!\n\n@zed yok", {"bee": Mention("bee", "t:b", "u")})
    assert len(blocks) == 2
    f = blocks[0]["formatting"]
    assert len(f) == 1 and blocks[0]["text"][f[0]["start"]:f[0]["end"]] == "@Bee"
    assert "formatting" not in blocks[1]

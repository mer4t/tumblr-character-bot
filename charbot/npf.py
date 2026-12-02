"""Build NPF content blocks for comments."""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Mention:
    name: str
    uuid: str
    url: str


def _strip_leading_mention(comment: str, name: str) -> str:
    """Drop a leading "@name" (any case, plus trailing punctuation) that the model wrote."""
    pattern = r"\A\s*@" + re.escape(name) + r"(?![\w-])[\s,.:;!?\-–—]*"
    return re.sub(pattern, "", comment, flags=re.IGNORECASE)


def build_comment_content(comment: str, mention: Mention | None) -> list[dict]:
    if mention is not None:
        comment = _strip_leading_mention(comment, mention.name)
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", comment.strip()) if p.strip()]
    if not paragraphs:
        paragraphs = [""]
    blocks: list[dict] = [{"type": "text", "text": p} for p in paragraphs]
    if mention is not None:
        prefix = f"@{mention.name}"
        first = blocks[0]
        first["text"] = f"{prefix} {first['text']}".rstrip()
        first["formatting"] = [
            {
                "start": 0,
                "end": len(prefix),
                "type": "mention",
                "blog": {"uuid": mention.uuid, "name": mention.name, "url": mention.url},
            }
        ]
    return blocks

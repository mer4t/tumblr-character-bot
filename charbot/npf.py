"""Build NPF content blocks for comments."""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Mention:
    name: str
    uuid: str
    url: str


def build_comment_content(comment: str, mention: Mention | None) -> list[dict]:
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

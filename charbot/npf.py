"""Build NPF content blocks for comments."""
from __future__ import annotations

import re
import uuid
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


MAX_POLL_ANSWERS = 4
MAX_POLL_TEXT = 80


def poll_block(question: str, answers: list[str], expire_after: int) -> dict:
    """An NPF poll that closes `expire_after` seconds after posting."""
    return {
        "type": "poll",
        "client_id": str(uuid.uuid4()),
        "question": question[:MAX_POLL_TEXT],
        "answers": [{"client_id": str(uuid.uuid4()), "answer_text": a[:MAX_POLL_TEXT]}
                    for a in answers[:MAX_POLL_ANSWERS]],
        "settings": {"multiple_choice": False, "close_status": "closed-after",
                     "expire_after": expire_after, "source": "tumblr"},
    }


def text_blocks(text: str, mentions: dict[str, Mention] | None = None) -> list[dict]:
    """Paragraph blocks; each "@name" of a blog in `mentions` becomes a real mention."""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text.strip()) if p.strip()] or [""]
    blocks = []
    for para in paragraphs:
        block: dict = {"type": "text", "text": para}
        spans = []
        for m in re.finditer(r"@([A-Za-z0-9-]+)", para):
            who = (mentions or {}).get(m.group(1).lower())
            if who is not None:
                spans.append({"start": m.start(), "end": m.end(), "type": "mention",
                              "blog": {"uuid": who.uuid, "name": who.name, "url": who.url}})
        if spans:
            block["formatting"] = spans
        blocks.append(block)
    return blocks

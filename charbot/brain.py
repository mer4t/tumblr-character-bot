"""Claude-backed decision: write a comment as the persona, flag it sensitive, or skip."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import anthropic

from .config import Config
from .posts import PostContext

Trigger = Literal["mention_post", "mention_reply", "like", "link"]

_BETAS = ["server-side-fallback-2026-07-01"]
_ACTIONS = ("reply", "sensitive", "skip")
_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": list(_ACTIONS)},
        "comment": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": ["action", "comment", "reason"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class Decision:
    action: Literal["reply", "sensitive", "skip"]
    comment: str  # "" when action is skip
    reason: str


_INVALID = Decision("skip", "", "invalid_output")


def _user_message(
    ctx: PostContext,
    trigger: Trigger,
    tagger: str | None,
    tagger_is_author: bool,
    reply_text: str | None,
) -> str:
    lines = [f"Trigger: {trigger}"]
    if tagger:
        lines.append(f"Called in by: {tagger}")
        lines.append(f"Caller is the post's author: {'yes' if tagger_is_author else 'no'}")
    if reply_text:
        lines.append(f"Reply text (written by the caller):\n{reply_text}")
    lines.append(f"Post text:\n{ctx.text}")
    lines.append(f"Tags: {', '.join(ctx.tags) if ctx.tags else '(none)'}")
    if ctx.has_media:
        lines.append("The post also contains media that is not shown here.")
    return "\n\n".join(lines)


class Brain:
    def __init__(self, cfg: Config, client: anthropic.Anthropic | None = None):
        self._cfg = cfg
        self._client = client if client is not None else anthropic.Anthropic()
        rules = Path(__file__).with_name("rules.md").read_text(encoding="utf-8")
        # Fixed text only, so the system prompt stays cacheable.
        self._system = rules + "\n\n---\n\n" + cfg.persona

    def decide(
        self,
        ctx: PostContext,
        *,
        trigger: Trigger,
        tagger: str | None = None,
        tagger_is_author: bool = True,
        reply_text: str | None = None,
    ) -> Decision:
        response = self._client.beta.messages.create(
            model=self._cfg.model,
            max_tokens=16000,
            betas=_BETAS,
            fallbacks="default",
            system=self._system,
            messages=[
                {"role": "user", "content": _user_message(ctx, trigger, tagger, tagger_is_author, reply_text)}
            ],
            output_config={
                "effort": "medium",
                "format": {"type": "json_schema", "schema": _SCHEMA},
            },
        )
        if response.stop_reason == "refusal":
            return Decision("skip", "", "refusal")
        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None:
            return _INVALID
        try:
            data = json.loads(text)
            action, comment, reason = data["action"], data["comment"], data["reason"]
        except (ValueError, KeyError, TypeError):
            return _INVALID
        if action not in _ACTIONS or not isinstance(comment, str) or not isinstance(reason, str):
            return _INVALID
        if action == "skip":
            comment = ""
        elif not comment.strip():
            return _INVALID
        return Decision(action, comment, reason)

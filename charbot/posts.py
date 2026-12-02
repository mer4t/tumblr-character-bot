"""Post URL parsing and flattening of API posts into plain context."""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse


@dataclass(frozen=True)
class PostRef:
    blog: str
    post_id: str


@dataclass(frozen=True)
class PostContext:
    blog_name: str
    blog_uuid: str
    post_id: str
    reblog_key: str
    text: str
    tags: list[str]
    has_media: bool


_ID = re.compile(r"\d+$")


def parse_post_url(url: str) -> PostRef:
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    parts = [p for p in parsed.path.split("/") if p]
    if host in ("tumblr.com", "www.tumblr.com"):
        if len(parts) >= 2 and _ID.match(parts[1]):
            return PostRef(parts[0], parts[1])
    elif host.endswith(".tumblr.com") and host != "api.tumblr.com":
        if len(parts) >= 2 and parts[0] == "post" and _ID.match(parts[1]):
            return PostRef(host[: -len(".tumblr.com")], parts[1])
    raise ValueError("unrecognized post url")


_MEDIA_TYPES = ("image", "video", "audio")


def _flatten(blocks: list[dict]) -> tuple[str, bool]:
    pieces: list[str] = []
    media = False
    for block in blocks or []:
        kind = block.get("type")
        if kind == "text":
            text = (block.get("text") or "").strip()
            if text:
                pieces.append(text)
        elif kind == "image":
            media = True
            alt = (block.get("alt_text") or "").strip()
            pieces.append(f"[görsel: {alt}]" if alt else "[görsel]")
        elif kind in _MEDIA_TYPES:
            media = True
    return " ".join(pieces), media


def _blog_name(item: dict) -> str:
    blog = item.get("blog") or {}
    return (
        item.get("blog_name")
        or blog.get("name")
        or item.get("broken_blog_name")
        or ""
    )


def post_context_from_api(post: dict) -> PostContext:
    blog = post.get("blog") or {}
    name = _blog_name(post)
    uuid = post.get("tumblelog_uuid") or blog.get("uuid") or ""
    post_id = post.get("id_string") or str(post.get("id", ""))

    lines: list[str] = []
    has_media = False
    parts = [(_blog_name(t), t.get("content") or []) for t in post.get("trail") or []]
    parts.append((name, post.get("content") or []))
    for part_name, blocks in parts:
        text, media = _flatten(blocks)
        has_media = has_media or media
        if text:
            lines.append(f"{part_name}: {text}")
    return PostContext(
        blog_name=name,
        blog_uuid=uuid,
        post_id=post_id,
        reblog_key=post.get("reblog_key") or "",
        text="\n".join(lines),
        tags=list(post.get("tags") or []),
        has_media=has_media,
    )

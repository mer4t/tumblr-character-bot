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
        if len(parts) >= 4 and parts[:2] == ["blog", "view"] and _ID.match(parts[3]):
            return PostRef(parts[2], parts[3])
        if len(parts) >= 2 and _ID.match(parts[1]):
            return PostRef(parts[0], parts[1])
    elif host.endswith(".tumblr.com") and host != "api.tumblr.com":
        if len(parts) >= 2 and parts[0] == "post" and _ID.match(parts[1]):
            return PostRef(host[: -len(".tumblr.com")], parts[1])
    raise ValueError("unrecognized post url")


_MEDIA_TYPES = ("image", "video", "audio")


def _dicts(value) -> list[dict]:
    """Keep only the dict items of a list; anything else becomes empty."""
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _str(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _flatten(blocks) -> tuple[str, bool]:
    pieces: list[str] = []
    media = False
    for block in _dicts(blocks):
        kind = block.get("type")
        if kind == "text":
            text = _str(block.get("text"))
            if text:
                pieces.append(text)
        elif kind == "image":
            media = True
            alt = _str(block.get("alt_text"))
            pieces.append(f"[görsel: {alt}]" if alt else "[görsel]")
        elif kind in _MEDIA_TYPES:
            media = True
    return " ".join(pieces), media


def _blog(item: dict) -> dict:
    blog = item.get("blog")
    return blog if isinstance(blog, dict) else {}


def _blog_name(item: dict) -> str:
    for value in (item.get("blog_name"), _blog(item).get("name"), item.get("broken_blog_name")):
        if isinstance(value, str) and value:
            return value
    return ""


def post_context_from_api(post: dict) -> PostContext:
    if not isinstance(post, dict):
        raise TypeError("post is not an object")
    name = _blog_name(post)
    uuid = _str(post.get("tumblelog_uuid")) or _str(_blog(post).get("uuid"))
    raw_id = post.get("id")
    post_id = _str(post.get("id_string")) or ("" if raw_id is None else str(raw_id))

    lines: list[str] = []
    has_media = False
    parts = [(_blog_name(t), t.get("content")) for t in _dicts(post.get("trail"))]
    parts.append((name, post.get("content")))
    for part_name, blocks in parts:
        text, media = _flatten(blocks)
        has_media = has_media or media
        if text:
            lines.append(f"{part_name}: {text}")
    tags = post.get("tags")
    return PostContext(
        blog_name=name,
        blog_uuid=uuid,
        post_id=post_id,
        reblog_key=_str(post.get("reblog_key")),
        text="\n".join(lines),
        tags=[t for t in tags if isinstance(t, str)] if isinstance(tags, list) else [],
        has_media=has_media,
    )

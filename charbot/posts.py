"""Post URL parsing and flattening of API posts into plain context."""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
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
    # One URL per image block (a mid-size variant), in reading order; fetched later.
    image_urls: tuple[str, ...] = ()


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


_IMAGE_MIME = ("image/jpeg", "image/png", "image/webp")
# Big enough to read, small enough to keep downloads and model input light.
_IMAGE_TARGET_WIDTH = 640


def _image_url(block: dict) -> str | None:
    """Pick one still image from an NPF image block: the widest variant up to the
    target width (else the smallest), or the poster frame of a GIF."""
    candidates = []
    for m in _dicts(block.get("media")):
        poster = m.get("poster") if isinstance(m.get("poster"), dict) else None
        if m.get("type") not in _IMAGE_MIME and poster is not None:
            m = poster
        url, width = m.get("url"), m.get("width")
        if m.get("type") in _IMAGE_MIME and isinstance(url, str) and url.startswith("https://"):
            candidates.append((width if isinstance(width, int) else 0, url))
    if not candidates:
        return None
    fitting = [c for c in candidates if c[0] <= _IMAGE_TARGET_WIDTH]
    return max(fitting)[1] if fitting else min(candidates)[1]


def _flatten(blocks, images: list[str]) -> tuple[str, bool]:
    """images collects image URLs across all parts, so "görsel N" numbers are global."""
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
            n = len(images) + 1
            url = _image_url(block)
            if url:
                images.append(url)
            alt = _str(block.get("alt_text"))
            label = f"görsel {n}" if url else "görsel"
            pieces.append(f"[{label}: {alt}]" if alt else f"[{label}]")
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


def ask_context(post: dict, asker: str | None) -> PostContext:
    """An inbox ask: the question blocks, labelled with the asker (or "anonim")."""
    ctx = post_context_from_api(post)
    blocks = _dicts(post.get("content"))
    indices = []
    for item in _dicts(post.get("layout")):
        if item.get("type") == "ask" and isinstance(item.get("blocks"), list):
            indices += [i for i in item["blocks"] if isinstance(i, int) and 0 <= i < len(blocks)]
    images: list[str] = []
    text, media = _flatten([blocks[i] for i in indices] if indices else blocks, images)
    return replace(ctx, text=f"{asker or 'anonim'}: {text}", has_media=media,
                   image_urls=tuple(images))


def post_context_from_api(post: dict) -> PostContext:
    if not isinstance(post, dict):
        raise TypeError("post is not an object")
    name = _blog_name(post)
    uuid = _str(post.get("tumblelog_uuid")) or _str(_blog(post).get("uuid"))
    raw_id = post.get("id")
    post_id = _str(post.get("id_string")) or ("" if raw_id is None else str(raw_id))

    lines: list[str] = []
    has_media = False
    images: list[str] = []
    parts = [(_blog_name(t), t.get("content")) for t in _dicts(post.get("trail"))]
    parts.append((name, post.get("content")))
    for part_name, blocks in parts:
        text, media = _flatten(blocks, images)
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
        image_urls=tuple(images),
    )

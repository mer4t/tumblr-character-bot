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
    # Marked as adult content by its tags, its words or Tumblr's own labels: never
    # sent to the model (see is_adult_post).
    adult: bool = False
    # When each part of `text` was written, in the same order: (blog, Unix time), the
    # time None when unknown and OLD_POST for an old post of unknown date.
    timeline: tuple[tuple[str, int | None], ...] = ()
    # False when its author turned reblogs off: it can only be commented on.
    can_reblog: bool = True


_ID = re.compile(r"\d+$")

# Post (and reply) ids carry their creation time: (milliseconds - ID_EPOCH_MS) << 20.
# Ids from before that scheme (~2021 and earlier) are much smaller numbers.
ID_EPOCH_MS = 1_000_000_000_000
_FIRST_TIMED_ID = 10**15
OLD_POST = 0


def post_time(post_id) -> int | None:
    """When a post was made, from its id: Unix seconds, OLD_POST for an old-style id,
    None if there is no usable id."""
    try:
        n = int(post_id)
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    if n < _FIRST_TIMED_ID:
        return OLD_POST
    return ((n >> 20) + ID_EPOCH_MS) // 1000

# Adult-content tags, compared after lowercasing and dropping '#', spaces, '-' and '_'.
_ADULT_TAGS = frozenset({
    "nsfw", "nsft", "18+", "+18", "18plus", "r18", "adult", "adultcontent", "porn",
    "porno", "pornografi", "pornography", "xxx", "nude", "nudes", "nudity", "naked",
    "explicit", "sexual", "sex", "onlyfans", "ifşa", "ifsa", "erotik", "erotic",
    "erotica", "çıplak", "ciplak", "lewd", "hentai", "smut", "kink", "fetish", "bdsm",
    "boudoir", "seks",
})
# Parts that mark a tag wherever they appear in it ("nsfwart", "onlyfanslink").
_ADULT_TAG_PARTS = ("nsfw", "onlyfans", "hentai", "xxx", "porno")
# Unambiguous words in the text itself ("foodporn" does not count: whole words only).
_ADULT_TEXT = re.compile(
    r"(?<!\w)(?:porn\w*|onlyfans|nsfw|hentai|xxx|nudes|erotik\w*)(?!\w)"
    r"|(?<![\w+])(?:\+18|18\+)(?![\w+])",
    re.IGNORECASE,
)
# Words in Tumblr's own classification strings that mean adult content.
_ADULT_CLASS_WORDS = ("nsfw", "adult", "explicit", "mature", "sensitive", "sexual")


def _norm_tag(tag: str) -> str:
    return re.sub(r"[\s#_-]+", "", tag.lower())


def is_adult_tag(tag: str) -> bool:
    t = _norm_tag(tag)
    return t in _ADULT_TAGS or any(p in t for p in _ADULT_TAG_PARTS)


def is_adult_text(text: str | None) -> bool:
    return bool(text) and _ADULT_TEXT.search(text) is not None


def _labelled(value) -> bool:
    """Whether a community-label value says the post carries a label. Its exact
    shape is not documented, so: True, a non-neutral string, or anything holding one
    (`{"has_community_label": false, "categories": []}` is not labelled)."""
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() not in ("", "none", "clean", "false", "0", "no")
    if isinstance(value, list):
        return any(_labelled(v) for v in value)
    if isinstance(value, dict):
        return any(_labelled(v) for v in value.values())
    return False


def _adult_labels(post: dict) -> bool:
    """Tumblr's own marks: a community label on the post, an adult/NSFW flag on the
    post or on any blog in it, or an adult classification."""
    if post.get("is_nsfw") is True:
        return True
    if any("community_label" in str(k).lower() and _labelled(v) for k, v in post.items()):
        return True
    classification = post.get("classification")
    if isinstance(classification, str) and any(
        w in classification.lower() for w in _ADULT_CLASS_WORDS
    ):
        return True
    blogs = [_blog(post), *(_blog(t) for t in _dicts(post.get("trail")))]
    return any(b.get("is_nsfw") is True or b.get("is_adult") is True for b in blogs)


def is_adult_post(post: dict, text: str, tags: list[str]) -> bool:
    return (any(is_adult_tag(t) for t in tags) or is_adult_text(text)
            or _adult_labels(post))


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
                   image_urls=tuple(images), adult=ctx.adult or is_adult_text(text),
                   timeline=())


def post_context_from_api(post: dict) -> PostContext:
    if not isinstance(post, dict):
        raise TypeError("post is not an object")
    name = _blog_name(post)
    uuid = _str(post.get("tumblelog_uuid")) or _str(_blog(post).get("uuid"))
    raw_id = post.get("id")
    post_id = _str(post.get("id_string")) or ("" if raw_id is None else str(raw_id))

    lines: list[str] = []
    timeline: list[tuple[str, int | None]] = []
    has_media = False
    images: list[str] = []
    parts = [(_blog_name(t), t.get("content"), post_time(_trail_post_id(t)))
             for t in _dicts(post.get("trail"))]
    ts = post.get("timestamp")
    parts.append((name, post.get("content"), ts if isinstance(ts, int) else post_time(post_id)))
    for part_name, blocks, when in parts:
        text, media = _flatten(blocks, images)
        has_media = has_media or media
        if text:
            lines.append(f"{part_name}: {text}")
            timeline.append((part_name, when))
    raw_tags = post.get("tags")
    tags = [t for t in raw_tags if isinstance(t, str)] if isinstance(raw_tags, list) else []
    text = "\n".join(lines)
    return PostContext(
        blog_name=name,
        blog_uuid=uuid,
        post_id=post_id,
        reblog_key=_str(post.get("reblog_key")),
        text=text,
        tags=tags,
        has_media=has_media,
        image_urls=tuple(images),
        adult=is_adult_post(post, text, tags),
        timeline=tuple(timeline),
        can_reblog=post.get("can_reblog") is not False
        and post.get("interactability_reblog") != "noone",
    )


def _trail_post_id(item: dict):
    post = item.get("post")
    return post.get("id") if isinstance(post, dict) else None

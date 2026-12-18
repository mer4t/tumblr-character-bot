"""Thin Tumblr API client. Prints nothing; errors carry only status codes."""
from __future__ import annotations

import time
from typing import Any

import requests
from requests_oauthlib import OAuth1Session

from charbot.config import Config
from charbot.posts import PostContext, post_time

BASE_URL = "https://api.tumblr.com/v2"
USER_AGENT = "tumblr-character-bot/1.0"
TIMEOUT = 30
# Tumblr returns at most this many posts per request.
PAGE_SIZE = 20
# The bot's own posts read back so it does not retell them: the last ORIGINALS_DAYS
# days, scanning at most ORIGINALS_SCAN posts. Most of its posts are reblogs carrying
# the same tags, so a single page would hold only one or two of its own.
ORIGINALS_DAYS = 14
ORIGINALS_SCAN = 200


class TumblrError(Exception):
    def __init__(self, status: int, subcode: int | None = None):
        super().__init__(f"tumblr error status={status} subcode={subcode}")
        self.status = status
        self.subcode = subcode


def _text(blocks: Any) -> str:
    """The text blocks of an NPF content list, joined."""
    if not isinstance(blocks, list):
        return ""
    return " ".join(
        b["text"].strip() for b in blocks
        if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
    ).strip()


def _poll_text(blocks: Any) -> str:
    """The polls of an NPF content list as "question: answer / answer" lines."""
    if not isinstance(blocks, list):
        return ""
    lines = []
    for b in blocks:
        if not isinstance(b, dict) or b.get("type") != "poll":
            continue
        answers = [a.get("answer_text") for a in b.get("answers") or [] if isinstance(a, dict)]
        answers = [a.strip() for a in answers if isinstance(a, str) and a.strip()]
        question = b.get("question") if isinstance(b.get("question"), str) else ""
        lines.append(f"{question.strip()}: {' / '.join(answers)}".strip(": "))
    return " ".join(lines)


def _list(resp: Any, field: str) -> list:
    value = resp.get(field) if isinstance(resp, dict) else None
    return list(value) if isinstance(value, list) else []


# Most notification pages read in one call (Tumblr sends about 40 per page).
NOTIFICATION_PAGES = 4


class TumblrClient:
    def __init__(self, cfg: Config, session: requests.Session | None = None):
        self._blog = cfg.blog_name
        self._session = session or OAuth1Session(
            cfg.consumer_key, cfg.consumer_secret, cfg.oauth_token, cfg.oauth_secret
        )

    def _request(self, method: str, path: str, *, params=None, json=None) -> Any:
        try:
            resp = self._session.request(
                method,
                f"{BASE_URL}{path}",
                params=params,
                json=json,
                headers={"User-Agent": USER_AGENT},
                timeout=TIMEOUT,
            )
        except requests.RequestException:
            # Status 0 = no usable response. The original message may hold URLs; drop it.
            raise TumblrError(0) from None
        try:
            data = resp.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            data = {}
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        meta_status = meta.get("status") if isinstance(meta.get("status"), int) else 0
        if resp.status_code >= 400 or meta_status >= 400:
            status = resp.status_code if resp.status_code >= 400 else meta_status
            subcode = None
            errors = data.get("errors")
            if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                code = errors[0].get("code")
                subcode = code if isinstance(code, int) else None
            raise TumblrError(status, subcode)
        return data.get("response")

    def notifications(self, types: list[str], since: int | None = None,
                      max_pages: int = NOTIFICATION_PAGES) -> list[dict]:
        """Newest first. With `since`, older pages are read (up to max_pages) until one
        reaches back past that Unix time, so a busy stretch is not cut off at one page."""
        # Tumblr rejects OAuth1-signed "types[]" with 401; indexed keys work.
        params = {f"types[{i}]": t for i, t in enumerate(types)}
        params["rollups"] = "false"
        found: list = []
        for _ in range(max(max_pages, 1)):
            resp = self._request("GET", f"/blog/{self._blog}/notifications", params=params)
            page = _list(resp, "notifications")
            found += page
            stamps = [n["timestamp"] for n in page
                      if isinstance(n, dict) and isinstance(n.get("timestamp"), int)]
            if since is None or not stamps or min(stamps) <= since:
                break
            params = {**params, "before": min(stamps)}
        return found

    def likes(self, after: int | None) -> list[dict]:
        params = {"after": after} if after is not None else None
        resp = self._request("GET", "/user/likes", params=params)
        return _list(resp, "liked_posts")

    def get_post(self, blog: str, post_id: str) -> dict:
        resp = self._request("GET", f"/blog/{blog}/posts/{post_id}", params={"post_format": "npf"})
        if isinstance(resp, dict) and isinstance(resp.get("post"), dict):
            return resp["post"]
        return resp

    def _own_posts(self, limit: int, tag: str | None = None, since: int | None = None):
        """The bot's latest posts, newest first, read in pages of PAGE_SIZE: at most
        `limit` posts, stopping early at posts older than `since` (a Unix time)."""
        for offset in range(0, max(limit, 1), PAGE_SIZE):
            params = {"npf": "true", "limit": min(PAGE_SIZE, limit - offset), "offset": offset}
            if tag:
                params["tag"] = tag
            posts = _list(self._request("GET", f"/blog/{self._blog}/posts", params=params), "posts")
            for post in posts:
                if not isinstance(post, dict):
                    continue
                if since is not None and isinstance(post.get("timestamp"), int) \
                        and post["timestamp"] < since:
                    return
                yield post
            if len(posts) < params["limit"]:
                return

    def own_posts_since(self, since: int, limit: int = 300) -> list[dict]:
        """The bot's posts made since `since` (Unix time), newest first."""
        return list(self._own_posts(limit, since=since))

    def _own_texts(self, limit: int, reblogs: bool, tag: str | None = None) -> list[str]:
        """Text of the bot's latest reblogs (or own posts), newest first; at most
        `limit` posts are read."""
        texts = []
        for post in self._own_posts(limit, tag):
            if bool(post.get("trail")) == reblogs and (text := _text(post.get("content"))):
                texts.append(text)
        return texts

    def recent_exchanges(self, limit: int = 80, since: int | None = None) -> list[dict]:
        """The bot's latest comments with whom they answered, newest first:
        {"blog", "theirs", "mine", "conversation", "at", "theirs_at"}. "theirs" is what
        that blog wrote in the post the bot reblogged; "conversation" is true when it was
        a reply to the bot; "at" is when the bot answered and "theirs_at" when they wrote
        (Unix seconds; None when unknown, OLD_POST for an old post)."""
        found = []
        for post in self._own_posts(limit, since=since):
            trail = post.get("trail") if isinstance(post.get("trail"), list) else []
            mine = _text(post.get("content"))
            if not trail or not mine or not isinstance(trail[-1], dict):
                continue
            blog = trail[-1].get("blog") if isinstance(trail[-1].get("blog"), dict) else {}
            earlier = [t.get("blog", {}).get("name") for t in trail[:-1] if isinstance(t, dict)
                       and isinstance(t.get("blog"), dict)]
            found.append({
                "blog": blog.get("name") if isinstance(blog.get("name"), str) else None,
                "theirs": _text(trail[-1].get("content")),
                "mine": mine,
                "conversation": self._blog in earlier,
                "at": post.get("timestamp") if isinstance(post.get("timestamp"), int) else None,
                "theirs_at": post_time((trail[-1].get("post") or {}).get("id")
                                       if isinstance(trail[-1].get("post"), dict) else None),
            })
        return found

    def recent_comments(self, limit: int = 40) -> list[str]:
        """Text the bot itself added to its latest reblogs, newest first."""
        return self._own_texts(limit, reblogs=True)

    def recent_originals(self, limit: int = 40, since: int | None = None) -> list[str]:
        """The bot's own (non-reblog) posts of the last ORIGINALS_DAYS days (or since
        `since`), newest first, at most `limit`; polls included as text."""
        if since is None:
            since = int(time.time()) - ORIGINALS_DAYS * 86400
        texts = []
        for post in self._own_posts(ORIGINALS_SCAN, since=since):
            if post.get("trail"):
                continue
            text = " ".join(t for t in (_text(post.get("content")),
                                        _poll_text(post.get("content"))) if t)
            if text:
                texts.append(text)
                if len(texts) >= limit:
                    break
        return texts

    def own_series_texts(self, tag: str, limit: int = 20) -> list[str]:
        """The bot's latest own posts carrying a series tag (riddles, polls), newest
        first, polls included as text: the whole series' history, not just this week."""
        texts = []
        for post in self._own_posts(limit, tag=tag):
            if post.get("trail"):
                continue
            text = " ".join(t for t in (_text(post.get("content")),
                                        _poll_text(post.get("content"))) if t)
            if text:
                texts.append(text)
        return texts

    def create_post(self, text: str, tags: tuple[str, ...] = ()) -> str:
        body = {"content": [{"type": "text", "text": text}], "state": "published"}
        if tags:
            body["tags"] = ",".join(tags)
        return self._create(body)

    def create_blocks(self, blocks: list[dict], tags: tuple[str, ...] = (),
                      state: str = "published") -> str:
        """A post of the bot's own made of ready NPF blocks (text, poll...)."""
        body: dict[str, Any] = {"content": blocks, "state": state}
        if tags:
            body["tags"] = ",".join(tags)
        return self._create(body)

    def poll_results(self, blog: str, post_id: str, poll_id: str) -> dict[str, int]:
        """Votes per answer client_id of a poll in a published post."""
        resp = self._request("GET", f"/polls/{blog}/{post_id}/{poll_id}/results")
        results = resp.get("results") if isinstance(resp, dict) else None
        if not isinstance(results, dict):
            return {}
        return {str(k): v for k, v in results.items() if isinstance(v, int)}

    def blog_info(self, blog: str) -> dict:
        resp = self._request("GET", f"/blog/{blog}/info")
        return resp["blog"]

    def _create(self, body: dict) -> str:
        resp = self._request("POST", f"/blog/{self._blog}/posts", json=body)
        post_id = resp.get("id") if isinstance(resp, dict) else None
        return "" if post_id is None else str(post_id)

    def reblog(self, parent: PostContext, content: list[dict], state: str,
               tags: tuple[str, ...] = ()) -> str:
        body = {
            "parent_tumblelog_uuid": parent.blog_uuid,
            "parent_post_id": parent.post_id,
            "reblog_key": parent.reblog_key,
            "content": content,
            "state": state,
        }
        if tags:
            body["tags"] = ",".join(tags)
        return self._create(body)

    def asks(self) -> list[dict]:
        """Unanswered asks (and other submissions) in the blog's inbox, in NPF."""
        resp = self._request("GET", f"/blog/{self._blog}/posts/submission", params={"npf": "true"})
        return _list(resp, "posts")

    def answer_ask(self, ask: dict, answer: str, tags: tuple[str, ...] = ()) -> None:
        """Publish an answer by editing the ask: its own blocks and ask layout stay,
        the answer is appended as blocks outside the layout."""
        layout = []
        for item in ask.get("layout") or []:
            if isinstance(item, dict) and item.get("type") == "ask":
                kept = {"type": "ask", "blocks": item.get("blocks", [])}
                if isinstance(item.get("attribution"), dict):
                    kept["attribution"] = item["attribution"]
                layout.append(kept)
        body = {
            "content": [*ask.get("content", []), {"type": "text", "text": answer}],
            "layout": layout,
            "state": "published",
        }
        if tags:
            body["tags"] = ",".join(tags)
        self._request("PUT", f"/blog/{self._blog}/posts/{ask['id_string']}", json=body)

    def tagged(self, tag: str) -> list[dict]:
        """Newest public posts carrying the tag."""
        resp = self._request("GET", "/tagged", params={"tag": tag})
        return list(resp) if isinstance(resp, list) else []

    def reply_notes(self, blog: str, post_id: str) -> list[dict]:
        """The comments (reply notes) on a post, newest first: blog_name, timestamp
        (to the microsecond), reply_text. Tumblr gives no reply ids here."""
        resp = self._request("GET", f"/blog/{blog}/notes",
                             params={"id": post_id, "mode": "replies"})
        return [n for n in _list(resp, "notes") if n.get("type") == "reply"]

    def reply(self, post_blog: str, post_id: str, reblog_key: str, text: str, *,
              parent_reply_id: str | None = None, target_reply_id: str | None = None,
              formatting: list[dict] | None = None) -> str | None:
        """Comment on a post as the bot, under the comment `parent_reply_id` when given
        (the thread's first comment; `target_reply_id` is the one answered). This is
        the call Tumblr's own site makes; it is not in the public API docs. A wrong
        reply id is refused with 404 and nothing is posted. Returns the new reply id."""
        body: dict[str, Any] = {
            "post_id": post_id, "reblog_key": reblog_key, "tumblelog": post_blog,
            "reply_as": self._blog, "reply_text": text,
        }
        if parent_reply_id:
            body["parent_reply_id"] = parent_reply_id
            body["target_reply_id"] = target_reply_id or parent_reply_id
        if formatting:
            body["formatting"] = formatting
        resp = self._request("POST", "/user/post/reply", json=body)
        rid = resp.get("reply_id") if isinstance(resp, dict) else None
        return rid if isinstance(rid, str) else None

    def create_draft_note(self, text: str) -> str:
        return self._create({"content": [{"type": "text", "text": text}], "state": "draft"})

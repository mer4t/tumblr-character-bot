"""Helpers meant to be run on a developer machine only (never in Actions)."""
from __future__ import annotations

import json
import os
from pathlib import Path

from requests_oauthlib import OAuth1Session

REQUEST_TOKEN_URL = "https://www.tumblr.com/oauth/request_token"
AUTHORIZE_URL = "https://www.tumblr.com/oauth/authorize"
ACCESS_TOKEN_URL = "https://www.tumblr.com/oauth/access_token"
CALLBACK_URL = "http://localhost/"
EXPLORE_DIR = Path("explore-output")


def in_actions() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true"


def explore(client) -> list[Path]:
    """Dump raw notifications and likes as JSON for inspecting real API shapes."""
    EXPLORE_DIR.mkdir(exist_ok=True)
    written = []
    for name, data in (
        ("notifications", client.notifications([])),
        ("likes", client.likes(None)),
    ):
        path = EXPLORE_DIR / f"{name}.json"
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        written.append(path)
    return written


def auth(consumer_key: str, consumer_secret: str) -> tuple[str, str]:
    """Three-legged OAuth1 flow. Returns (token, secret)."""
    session = OAuth1Session(consumer_key, client_secret=consumer_secret, callback_uri=CALLBACK_URL)
    session.fetch_request_token(REQUEST_TOKEN_URL)
    print("Bu adresi tarayicida ac ve izin ver:")
    print(session.authorization_url(AUTHORIZE_URL))
    redirected = input("Yonlendirildigin tam adresi yapistir: ").strip()
    session.parse_authorization_response(redirected)
    tokens = session.fetch_access_token(ACCESS_TOKEN_URL)
    return tokens["oauth_token"], tokens["oauth_token_secret"]

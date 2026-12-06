"""Command line entry point: python -m charbot {run,link,explore,auth}."""
from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timezone

from . import local_tools
from .actions import RunStats
from .brain import Brain
from .config import ConfigError, load_config
from .handlers import (
    HANDLED_WINDOW_DAYS,
    handle_asks,
    handle_comments,
    handle_conversations,
    handle_likes,
    handle_link,
    handle_mentions,
    handle_original,
    handle_tagged,
    is_quiet_hour,
)
from .specials import handle_specials
from .state import load_state, save_state
from .tumblr_client import TumblrClient

# Most posts read back for the weekly roundup (only the past week's are used).
WEEK_POSTS = 300


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="charbot")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="process new mentions and likes")
    link = sub.add_parser("link", help="act on a single post URL")
    link.add_argument("url")
    sub.add_parser("explore", help="dump raw API JSON (local only)")
    sub.add_parser("auth", help="get OAuth token and secret (local only)")
    return p


def _run(args) -> int:
    cfg = load_config()
    state = load_state(cfg.state_path, cfg.consumer_secret)
    now = int(time.time())
    state.roll_day(datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d"))
    tumblr = TumblrClient(cfg)
    brain = Brain(cfg)
    # Fetched only if a post actually reaches the LLM, so idle runs make no extra call.
    brain.set_recent_source(tumblr.recent_exchanges)
    brain.set_originals_source(tumblr.recent_originals)
    brain.set_week_source(lambda: tumblr.recent_exchanges(WEEK_POSTS, since=now - 7 * 86400))
    try:
        if args.command == "link":
            print(handle_link(args.url, tumblr, brain, state, cfg, now).summary("link"))
        else:
            # Each step runs only if the one before did not stop (daily limit, LLM
            # unavailable); every line is still printed so the output shape is stable.
            # At night nothing runs: every step is reported as idle and waits for morning.
            stopped = is_quiet_hour(now)
            for label, handler in (
                ("mentions", handle_mentions),
                ("tagged", handle_tagged),
                ("conversations", handle_conversations),
                ("comments", handle_comments),
                ("asks", handle_asks),
                ("likes", handle_likes),
                ("original", handle_original),
                ("specials", handle_specials),
            ):
                stats = RunStats() if stopped else handler(tumblr, brain, state, cfg, now)
                stopped = stopped or stats.stopped
                print(stats.summary(label))
    finally:
        # Save even when something went wrong midway; handlers mark items as they go.
        state.prune(now, max_age_days=HANDLED_WINDOW_DAYS)
        save_state(state, cfg.state_path)
    return 0


def _explore() -> int:
    paths = local_tools.explore(TumblrClient(load_config()))
    for p in paths:
        print(f"wrote {p}")
    return 0


def _auth() -> int:
    key = os.environ.get("TUMBLR_CONSUMER_KEY")
    secret = os.environ.get("TUMBLR_CONSUMER_SECRET")
    if not key or not secret:
        print("TUMBLR_CONSUMER_KEY and TUMBLR_CONSUMER_SECRET are required", file=sys.stderr)
        return 1
    token, token_secret = local_tools.auth(key, secret)
    print(f"TUMBLR_OAUTH_TOKEN={token}")
    print(f"TUMBLR_OAUTH_SECRET={token_secret}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command in ("explore", "auth") and local_tools.in_actions():
        print(f"'{args.command}' must not run in GitHub Actions", file=sys.stderr)
        return 2
    try:
        if args.command == "explore":
            return _explore()
        if args.command == "auth":
            return _auth()
        return _run(args)
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)  # ConfigError messages never hold values
        return 1
    except Exception as e:  # noqa: BLE001 - message could leak values, print the type only
        print(f"unexpected error: {type(e).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

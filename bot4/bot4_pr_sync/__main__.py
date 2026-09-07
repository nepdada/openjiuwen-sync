"""Command-line interface for Bot4."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from gitcode_api import GitCode

from shared.logging.console import log

from .config import load_config
from .events import parse_open_pr_event
from .github_app_auth import GitHubAppAuth
from .github_client import GitHubSyncClient
from .issue_link_poller import IssueLinkPoller
from .issue_link_reconcile import IssueLinkReconciler
from .mr_queue import MrSyncQueue
from .processor import PrSyncProcessor
from .server import start_server
from .state import StateStore


def cmd_state_canonicalize(args: argparse.Namespace) -> int:
    import json

    config = load_config()
    store = StateStore(config.state_file, mirror_map=config.mirror_map)
    stats = store.canonicalize_all(dry_run=args.dry_run)
    print(json.dumps(stats, indent=2, ensure_ascii=False))
    return 0


def cmd_serve(_: argparse.Namespace) -> int:
    config = load_config()
    store = StateStore(config.state_file, mirror_map=config.mirror_map)
    auth = GitHubAppAuth(config.github_app)
    github = GitHubSyncClient(
        auth.get_token,
        timeout=config.api_timeout_seconds,
    )
    github_fork = GitHubSyncClient(
        config.github_fork_token,
        timeout=config.api_timeout_seconds,
    )
    gitcode = GitCode(api_key=config.gitcode_token)
    # Shared with the poller below so a webhook-triggered sync and a periodic
    # issue-link reconcile for the same MR can never run concurrently.
    mr_queue = MrSyncQueue(max_concurrent=config.webhook_max_concurrent)
    reconciler = IssueLinkReconciler(
        github=github,
        gitcode=gitcode,
        store=store,
        bot3_state_file=config.bot3_state_file,
    )
    processor = PrSyncProcessor(
        config,
        store,
        gitcode=gitcode,
        github=github,
        github_fork=github_fork,
        issue_link_reconciler=reconciler,
    )
    if not config.webhook_secret:
        log(
            "bot4",
            "WARNING: BOT4_WEBHOOK_SECRET is empty; /gitcode/webhook accepts "
            "UNAUTHENTICATED requests. Set BOT4_WEBHOOK_SECRET in production.",
        )
    server = start_server(config, processor, queue=mr_queue)
    poller = IssueLinkPoller(config, store, reconciler, mr_queue)
    poller.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("bot4", "shutdown")
    finally:
        server.shutdown()
        server.server_close()
        github.close()
        github_fork.close()
        gitcode.close()
        auth.close()
    return 0


def _load_headers(path: str) -> dict[str, str]:
    if not path:
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return {}
    return {str(key): str(value) for key, value in data.items()}


def cmd_handle(args: argparse.Namespace) -> int:
    config = load_config()
    payload = json.loads(Path(args.event_file).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        print(json.dumps({"ok": False, "reason": "payload_not_object"}))
        return 2
    headers = _load_headers(args.headers_file)
    reasons: list[str] = []
    event = parse_open_pr_event(payload, headers=headers, reason_out=reasons)
    if event is None:
        print(
            json.dumps(
                {"ok": True, "action": "skipped", "reason": reasons[0] if reasons else ""},
                ensure_ascii=False,
            )
        )
        return 0

    store = StateStore(config.state_file, mirror_map=config.mirror_map)
    auth = GitHubAppAuth(config.github_app)
    github = GitHubSyncClient(auth.get_token, timeout=config.api_timeout_seconds)
    github_fork = GitHubSyncClient(config.github_fork_token, timeout=config.api_timeout_seconds)
    gitcode = GitCode(api_key=config.gitcode_token)
    reconciler = IssueLinkReconciler(
        github=github,
        gitcode=gitcode,
        store=store,
        bot3_state_file=config.bot3_state_file,
    )
    processor = PrSyncProcessor(
        config,
        store,
        gitcode=gitcode,
        github=github,
        github_fork=github_fork,
        issue_link_reconciler=reconciler,
    )
    try:
        action = processor.process(event)
        print(
            json.dumps(
                {"ok": True, "action": action, "state_key": event.state_key},
                ensure_ascii=False,
            )
        )
        return 0
    finally:
        github.close()
        github_fork.close()
        gitcode.close()
        auth.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bot 4: GitCode open PR to GitHub PR")
    subparsers = parser.add_subparsers(dest="command", required=True)
    serve = subparsers.add_parser("serve", help="Run the GitCode webhook HTTP server")
    serve.set_defaults(func=cmd_serve)
    handle = subparsers.add_parser("handle", help="Process one GitCode PR webhook JSON file")
    handle.add_argument("event_file", help="Path to webhook JSON")
    handle.add_argument("--headers-file", default="", help="Optional JSON headers file")
    handle.set_defaults(func=cmd_handle)
    canonicalize = subparsers.add_parser(
        "state-canonicalize",
        help="Rewrite former-name state keys to current BOT_MIRROR_MAP names",
    )
    canonicalize.add_argument(
        "--dry-run",
        action="store_true",
        help="Report only, do not write state",
    )
    canonicalize.set_defaults(func=cmd_state_canonicalize)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

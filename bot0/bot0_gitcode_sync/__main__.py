"""CLI: webhook server, optional poll mode, or handle one event file (debug)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from bot0_gitcode_sync.config import Bot0Config, load_config
from bot0_gitcode_sync.handler import MergeEventHandler
from bot0_gitcode_sync.health import HealthServer
from bot0_gitcode_sync.models.events import parse_merge_event
from bot0_gitcode_sync.poller import MergeSyncPoller
from bot0_gitcode_sync.server import WebhookServer
from bot0_gitcode_sync.state import StateStore
from shared.logging.console import log


def _handler_factory(config: Bot0Config) -> MergeEventHandler:
    return MergeEventHandler(config, StateStore(config.state_file))


def cmd_serve(args: argparse.Namespace) -> int:
    config = load_config()

    def handler_factory() -> MergeEventHandler:
        return _handler_factory(config)

    server = WebhookServer(
        handler_factory,
        host=config.listen_host,
        port=config.listen_port,
        webhook_secret=config.webhook_secret,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()
        log("bot0", "shutdown")
    return 0


def cmd_poll(args: argparse.Namespace) -> int:
    config = load_config()
    health = HealthServer(host=config.listen_host, port=config.listen_port)
    health.start_background()
    poller = MergeSyncPoller(config)
    try:
        poller.run_forever()
    except KeyboardInterrupt:
        health.shutdown()
        log("bot0", "shutdown")
    return 0


def cmd_poll_once(args: argparse.Namespace) -> int:
    config = load_config()
    outcomes = MergeSyncPoller(config).run_once()
    print(
        json.dumps(
            [item.to_audit_dict() for item in outcomes],
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def cmd_handle(args: argparse.Namespace) -> int:
    """Process one webhook-shaped JSON file (local debugging only)."""
    config = load_config()
    payload = json.loads(Path(args.event_file).read_text(encoding="utf-8"))
    event = parse_merge_event(payload, delivery_id=args.delivery_id or "cli-manual")
    if event is None:
        print("unsupported or invalid merge event", file=sys.stderr)
        return 2
    with _handler_factory(config) as handler:
        result = handler.handle(event)
    print(json.dumps(result.to_audit_dict(), indent=2, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bot 0: GitCode merge → GitHub sync")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="Webhook HTTP server (production)")
    serve.set_defaults(func=cmd_serve)

    poll = sub.add_parser("poll", help="GitCode merged-MR scan loop (no webhook)")
    poll.set_defaults(func=cmd_poll)

    poll_once = sub.add_parser("poll-once", help="Scan merged MRs once")
    poll_once.set_defaults(func=cmd_poll_once)

    handle = sub.add_parser("handle", help="Process one merge webhook JSON file (debug)")
    handle.add_argument("event_file", help="Path to merge webhook JSON")
    handle.add_argument("--delivery-id", default="", help="Simulated delivery id")
    handle.set_defaults(func=cmd_handle)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

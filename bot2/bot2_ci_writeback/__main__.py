"""CLI: poll, scan once, webhook serve."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from bot2_ci_writeback.comment_sync_probe import main as probe_comments_main
from bot2_ci_writeback.config import load_config, resolve_probe_state_file
from bot2_ci_writeback.health import HealthServer
from bot2_ci_writeback.poller import Poller
from bot2_ci_writeback.processor import CIResultProcessor
from bot2_ci_writeback.scanner.gitcode_scanner import GitCodeScanner
from bot2_ci_writeback.state.store import StateStore
from bot2_ci_writeback.webhook import start_webhook_server


def cmd_poll(args: argparse.Namespace) -> int:
    config = load_config()
    store = StateStore(config.state_file, mirror_map=config.mirror_map)
    health = HealthServer(host=config.listen_host, port=config.listen_port)
    health.start_background()
    poller = Poller(config, store)
    try:
        poller.run_forever()
    except KeyboardInterrupt:
        health.shutdown()
        _log_shutdown()
    return 0


def cmd_once(args: argparse.Namespace) -> int:
    config = load_config()
    store = StateStore(config.state_file, mirror_map=config.mirror_map)
    with CIResultProcessor(config, store) as processor:
        if args.gitcode_pr:
            snapshot = None
            for target in config.mirror_map.unique_gitcode_targets():
                scanner = GitCodeScanner(
                    processor._get_gitcode(target),
                    target,
                    bot1_state_file=config.bot1_state_file,
                    bot4_state_file=config.bot4_state_file,
                    list_tracked_pr_numbers=store.list_tracked_gitcode_pr_numbers,
                    max_comments_per_pr=config.max_comments_per_pr,
                    mirror_map=config.mirror_map,
                )  # noqa: SLF001
                snapshot = scanner.scan_pr(int(args.gitcode_pr))
                if snapshot is not None:
                    break
            if snapshot is None:
                print(json.dumps({"found": False}, indent=2))
                return 1
            outcomes = processor.process_snapshot(snapshot)
        else:
            outcomes = processor.run_once()
        store.save()
    print(
        json.dumps(
            [item.to_audit_dict() for item in outcomes],
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    config = load_config()
    store = StateStore(config.state_file, mirror_map=config.mirror_map)
    server = start_webhook_server(config, store)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()
        _log_shutdown()
    return 0


def cmd_state_canonicalize(args: argparse.Namespace) -> int:
    config = load_config()
    store = StateStore(config.state_file, mirror_map=config.mirror_map)
    stats = store.canonicalize_all(dry_run=args.dry_run)
    print(json.dumps(stats, indent=2, ensure_ascii=False))
    return 0


def _log_shutdown() -> None:
    from shared.logging.console import log

    log("bot2", "shutdown")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bot 2: GitCode CI → GitHub writeback")
    sub = parser.add_subparsers(dest="command", required=True)

    poll = sub.add_parser("poll", help="Polling loop (no webhook; not used in production)")
    poll.set_defaults(func=cmd_poll)

    once = sub.add_parser("once", help="Scan and process one iteration")
    once.add_argument("--gitcode-pr", type=int, help="Process a single mirror PR number")
    once.set_defaults(func=cmd_once)

    serve = sub.add_parser(
        "serve",
        help="Webhook HTTP server (/gitcode/webhook, /github/webhook) + reconcile loop",
    )
    serve.set_defaults(func=cmd_serve)

    probe = sub.add_parser(
        "probe-comments",
        help="Dry-run or one-off test comment sync for one GitHub PR ↔ GitCode MR",
    )
    probe.add_argument("--github-repo", required=True)
    probe.add_argument("--github-pr", type=int, required=True)
    probe.add_argument("--gitcode-owner", required=True)
    probe.add_argument("--gitcode-repo", required=True)
    probe.add_argument("--gitcode-mr", type=int, required=True)
    probe.add_argument(
        "--mode",
        default="blacklist",
        choices=["blacklist", "whitelist", "denylist", "allowlist"],
    )
    probe.add_argument(
        "--state-file",
        type=Path,
        default=None,
    )
    probe.add_argument("--write", action="store_true")
    probe.add_argument("--comment-id", action="append", default=[], metavar="ID")
    probe.add_argument("--undo", action="store_true")
    probe.add_argument("--force", action="store_true")
    probe.add_argument("--human", action="store_true")
    probe.set_defaults(func=lambda args: probe_comments_main(_probe_argv(args)))

    canonicalize = sub.add_parser(
        "state-canonicalize",
        help="Rewrite former-name state keys to current BOT_MIRROR_MAP names",
    )
    canonicalize.add_argument(
        "--dry-run",
        action="store_true",
        help="Report only, do not write. Stop Bot2 before a real write (no flock).",
    )
    canonicalize.set_defaults(func=cmd_state_canonicalize)

    args = parser.parse_args(argv)
    return args.func(args)


def _probe_argv(args: argparse.Namespace) -> list[str]:
    argv = [
        "--github-repo",
        args.github_repo,
        "--github-pr",
        str(args.github_pr),
        "--gitcode-owner",
        args.gitcode_owner,
        "--gitcode-repo",
        args.gitcode_repo,
        "--gitcode-mr",
        str(args.gitcode_mr),
        "--mode",
        args.mode,
        "--state-file",
        str(args.state_file or resolve_probe_state_file()),
    ]
    if args.write:
        argv.append("--write")
    for comment_id in args.comment_id or []:
        argv.extend(["--comment-id", str(comment_id)])
    if args.undo:
        argv.append("--undo")
    if args.force:
        argv.append("--force")
    if args.human:
        argv.append("--human")
    return argv


if __name__ == "__main__":
    raise SystemExit(main())

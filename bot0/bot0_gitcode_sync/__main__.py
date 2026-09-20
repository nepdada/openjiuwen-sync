"""CLI: webhook server, optional poll mode, or handle one event file (debug)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from bot0_gitcode_sync.webhook import parse_webhook_request
from shared.logging.console import log
from shared.retry import retry_call


def _handler_factory(config, store=None):
    from bot0_gitcode_sync.handler import MergeEventHandler
    from bot0_gitcode_sync.state import get_state_store

    return MergeEventHandler(
        config, store or get_state_store(config.state_file, mirror_map=config.mirror_map)
    )


def _log_startup_config(config) -> None:
    if config.uses_github_app and config.github_app is not None:
        log(
            "bot0",
            f"github auth=app app_id={config.github_app.app_id} "
            f"(openjiuwen-release-bot)",
        )
    else:
        log("bot0", "github auth=pat")
    log(
        "bot0",
        "startup config "
        f"export_gitcode_native_pr={config.export_gitcode_native_pr} "
        f"delete_exported_branch_after_merge={config.delete_exported_branch_after_merge} "
        f"comment_sync_enabled={config.comment_sync_enabled} "
        f"github_fork_token_separate={config.github_fork_token_configured} "
        f"comment_sync_transport_filters={config.comment_sync_transport_filters}",
    )


def cmd_serve(args: argparse.Namespace) -> int:
    from bot0_gitcode_sync.comment_sync import CommentSyncWorker
    from bot0_gitcode_sync.config import load_config
    from bot0_gitcode_sync.server import WebhookServer
    from bot0_gitcode_sync.state import get_state_store

    config = load_config()
    _log_startup_config(config)
    store = get_state_store(config.state_file, mirror_map=config.mirror_map)
    CommentSyncWorker(config, store=store).start()

    def handler_factory():
        return _handler_factory(config, store)

    server = WebhookServer(
        handler_factory,
        host=config.listen_host,
        port=config.listen_port,
        webhook_secret=config.webhook_secret,
        max_concurrent=config.webhook_max_concurrent,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()
        log("bot0", "shutdown")
    return 0


def cmd_poll(args: argparse.Namespace) -> int:
    from bot0_gitcode_sync.comment_sync import CommentSyncWorker
    from bot0_gitcode_sync.config import load_config
    from bot0_gitcode_sync.handler import MergeEventHandler
    from bot0_gitcode_sync.health import HealthServer
    from bot0_gitcode_sync.poller import MergeSyncPoller
    from bot0_gitcode_sync.state import get_state_store

    config = load_config()
    _log_startup_config(config)
    store = get_state_store(config.state_file, mirror_map=config.mirror_map)
    CommentSyncWorker(config, store=store).start()
    health = HealthServer(host=config.listen_host, port=config.listen_port)
    health.start_background()
    poller = MergeSyncPoller(
        config,
        store_factory=lambda: store,
        handler_factory=lambda: MergeEventHandler(config, store),
    )
    try:
        poller.run_forever()
    except KeyboardInterrupt:
        health.shutdown()
        log("bot0", "shutdown")
    return 0


def cmd_poll_once(args: argparse.Namespace) -> int:
    from bot0_gitcode_sync.config import load_config
    from bot0_gitcode_sync.handler import MergeEventHandler
    from bot0_gitcode_sync.poller import MergeSyncPoller
    from bot0_gitcode_sync.state import get_state_store

    config = load_config()
    store = get_state_store(config.state_file, mirror_map=config.mirror_map)
    outcomes = MergeSyncPoller(
        config,
        store_factory=lambda: store,
        handler_factory=lambda: MergeEventHandler(config, store),
    ).run_once()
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
    body = Path(args.event_file).read_bytes()
    event = parse_webhook_request(body, delivery_id=args.delivery_id or "cli-manual")
    if event is None:
        print(
            json.dumps(
                {
                    "ok": True,
                    "action": "skipped",
                    "reason": "unsupported_event",
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0
    from bot0_gitcode_sync.config import load_config
    from bot0_gitcode_sync.repo_queue import run_repo_merge

    config = load_config()
    with _handler_factory(config) as handler:
        result = run_repo_merge(event.gitcode_repo_full, lambda: handler.handle_event(event))
    print(json.dumps(result.to_audit_dict(), indent=2, ensure_ascii=False))
    return 0


def cmd_state_canonicalize(args: argparse.Namespace) -> int:
    from bot0_gitcode_sync.config import load_config
    from bot0_gitcode_sync.state import get_state_store

    config = load_config()
    store = get_state_store(config.state_file, mirror_map=config.mirror_map)
    stats = store.canonicalize_all(dry_run=args.dry_run)
    print(json.dumps(stats, indent=2, ensure_ascii=False))
    return 0


def cmd_sync_branch(args: argparse.Namespace) -> int:
    """Mirror an exact GitHub branch SHA to GitCode.

    This is triggered by a GitHub ``pull_request.closed`` webhook after a PR
    is merged.  GitHub is the source of truth: no preservation merge or other
    synthetic commit is created.
    """
    from bot0_gitcode_sync.config import load_config
    from bot0_gitcode_sync.git_sync import GitCodeToGitHubSync, GitSyncError
    from bot0_gitcode_sync.github_auth import resolve_github_token
    from bot0_gitcode_sync.repo_queue import run_repo_merge

    config = load_config()
    source_branch = getattr(args, "source_branch", None) or args.branch
    target_branch = getattr(args, "target_branch", None) or args.branch
    target = config.mirror_map.resolve(args.github_repo)
    if target is None:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": f"github repo {args.github_repo} not in BOT_MIRROR_MAP",
                },
                indent=2,
            )
        )
        return 2

    workdir = config.git_workdir / f"{target.gitcode_owner}__{target.gitcode_repo}".replace(
        "/", "_"
    )
    syncer = GitCodeToGitHubSync(
        workdir=workdir,
        github_remote_url=config.github_remote_url(
            args.github_repo, token=resolve_github_token(config)
        ),
        gitcode_remote_url=config.gitcode_remote_url(target),
        command_timeout_seconds=config.git_command_timeout_seconds,
    )

    def _push() -> str:
        return syncer.sync_github_branch_to_gitcode(
            source_branch,
            target_branch=target_branch,
            force_push=config.force_push,
        )

    try:
        sha = run_repo_merge(
            f"{target.gitcode_owner}/{target.gitcode_repo}",
            lambda: retry_call(
                _push,
                max_attempts=config.push_retry_attempts,
                retry_on=(GitSyncError,),
            ),
        )
        print(
            json.dumps(
                {
                    "ok": True,
                    "action": "sync_branch",
                    "github_repo": args.github_repo,
                    "gitcode_repo": target.full_name,
                    "branch": target_branch,
                    "source_branch": source_branch,
                    "target_branch": target_branch,
                    "sha": sha,
                },
                indent=2,
            )
        )
        return 0
    except GitSyncError as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "action": "sync_branch",
                    "github_repo": args.github_repo,
                    "gitcode_repo": target.full_name,
                    "branch": target_branch,
                    "source_branch": source_branch,
                    "target_branch": target_branch,
                    "error": str(exc)[:500],
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 1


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

    canonicalize = sub.add_parser(
        "state-canonicalize",
        help="Rewrite former-name state keys to current BOT_MIRROR_MAP names",
    )
    canonicalize.add_argument(
        "--dry-run",
        action="store_true",
        help="Report only, do not write state",
    )
    canonicalize.set_defaults(func=cmd_state_canonicalize)

    sync_branch = sub.add_parser(
        "sync-branch",
        help="Mirror an exact GitHub branch SHA to GitCode (GitHub merged-PR trigger)",
    )
    sync_branch.add_argument("--github-repo", required=True, help="e.g. mindspore-ai/hyper-parallel")
    sync_branch.add_argument(
        "--branch",
        default="master",
        help="Source and target branch when both names match (default master)",
    )
    sync_branch.add_argument(
        "--source-branch",
        help="GitHub source branch (overrides --branch)",
    )
    sync_branch.add_argument(
        "--target-branch",
        help="GitCode target branch (overrides --branch)",
    )
    sync_branch.set_defaults(func=cmd_sync_branch)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

"""CLI: webhook server, optional poll mode, query state."""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from pathlib import Path

from bot1_pr_mirror.branch_token_diag import log_gitcode_branch_token_status
from bot1_pr_mirror.config import Bot1Config, load_config
from bot1_pr_mirror.github_client import GitHubPRClient
from bot1_pr_mirror.github_retry import call_github_with_retry
from bot1_pr_mirror.handler import PREventHandler
from bot1_pr_mirror.health import HealthServer
from bot1_pr_mirror.models.events import parse_pull_request_event, pull_request_event_from_api
from bot1_pr_mirror.poller import PendingMirrorPoller
from bot1_pr_mirror.query import list_active, query_by_github_pr, query_by_head_sha
from bot1_pr_mirror.server import WebhookServer
from bot1_pr_mirror.state import JsonFileStateStore
from bot1_pr_mirror.state_prune import prune_bot1_state
from shared.logging.console import log


def _handler_factory(config: Bot1Config) -> PREventHandler:
    store = JsonFileStateStore(config.state_file, mirror_map=config.mirror_map)
    return PREventHandler(config, store)


def _start_pending_poller(poller: PendingMirrorPoller, *, interval_seconds: int) -> None:
    thread = threading.Thread(
        target=poller.run_forever,
        name="bot1-pending-poller",
        daemon=True,
    )
    thread.start()
    log(
        "bot1",
        f"pending retry poller started interval={interval_seconds}s "
        f"(waiting PRs only)",
    )


def cmd_serve(args: argparse.Namespace) -> int:
    config = load_config()
    log_gitcode_branch_token_status(config)
    if config.uses_github_app and config.github_app is not None:
        log(
            "bot1",
            f"github auth=app app_id={config.github_app.app_id} "
            f"(openjiuwen-mirror-bot; not bot2/bot3 App)",
        )
    else:
        log("bot1", "github auth=pat")
    poller = PendingMirrorPoller(
        config,
        store_factory=lambda: JsonFileStateStore(config.state_file, mirror_map=config.mirror_map),
        handler_factory=lambda: _handler_factory(config),
        github_scan=False,
    )
    _start_pending_poller(poller, interval_seconds=config.pending_retry_interval_seconds)

    def handler_factory() -> PREventHandler:
        return _handler_factory(config)

    def after_webhook_handle(event, result) -> None:
        if event.is_cleanup or result.reason != "queued":
            return
        poller.process_state_key(event.state_key)

    server = WebhookServer(
        handler_factory,
        host=config.listen_host,
        port=config.listen_port,
        webhook_secret=config.webhook_secret,
        after_handle=after_webhook_handle,
        max_concurrent=config.webhook_max_concurrent,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()
        log("bot1", "shutdown")
    return 0


def cmd_poll(args: argparse.Namespace) -> int:
    config = load_config()
    log_gitcode_branch_token_status(config)
    health = HealthServer(host=config.listen_host, port=config.listen_port)
    health.start_background()
    poller = PendingMirrorPoller(config)
    try:
        poller.run_forever()
    except KeyboardInterrupt:
        health.shutdown()
        log("bot1", "shutdown")
    return 0


def cmd_poll_once(args: argparse.Namespace) -> int:
    config = load_config()
    outcomes = PendingMirrorPoller(config).run_once()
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
    event = parse_pull_request_event(payload, delivery_id=args.delivery_id or "cli-manual")
    if event is None:
        print("unsupported or invalid event", file=sys.stderr)
        return 2
    outcome = None
    with _handler_factory(config) as handler:
        if event.is_cleanup:
            result = handler.handle(event)
        else:
            result = handler.enqueue_sync(event)
            poller = PendingMirrorPoller(config, github_scan=False)
            outcome = poller.process_state_key(event.state_key)
    print(json.dumps(result.__dict__, indent=2, ensure_ascii=False))
    # Surface real sync failures to Jenkins: the PR stays queued for later
    # retries, but the build must go red so the failure is noticed.
    if outcome is not None and outcome.status in {"waiting", "error"}:
        return 1
    return 0


def cmd_handle_pr(args: argparse.Namespace) -> int:
    """Process one GitHub PR by fetching its current payload from Jenkins."""
    config = load_config()
    github_repo = (args.github_repo or os.getenv("GITHUB_REPO", "")).strip()
    github_pr_raw = args.github_pr or os.getenv("GITHUB_PR", "") or os.getenv("CHANGE_ID", "")
    if not github_repo or not github_pr_raw:
        print("GITHUB_REPO and GITHUB_PR/CHANGE_ID are required", file=sys.stderr)
        return 2
    try:
        github_pr = int(github_pr_raw)
    except ValueError:
        print(f"invalid GitHub PR number: {github_pr_raw!r}", file=sys.stderr)
        return 2
    owner, repo = GitHubPRClient.split_repo(github_repo)

    def _fetch(token: str) -> dict:
        with GitHubPRClient(token, timeout=config.github_api_timeout_seconds) as client:
            return client.get_pull_request(owner, repo, github_pr)

    payload = call_github_with_retry(
        config,
        _fetch,
        log_label=f"jenkins handle-pr fetch {github_repo}#{github_pr}",
        github_repo=github_repo,
    )
    event = pull_request_event_from_api(
        payload,
        action=args.action,
        delivery_id=args.delivery_id or f"jenkins-{github_repo}#{github_pr}",
        repository={"full_name": github_repo},
    )
    outcome = None
    with _handler_factory(config) as handler:
        if event.is_cleanup:
            result = handler.handle(event)
        else:
            result = handler.enqueue_sync(event)
            # One-shot Jenkins mode has no resident poller: drain the whole
            # pending queue on every trigger so PRs left queued by earlier
            # failed runs (e.g. transient SSL errors) still get retried.
            poller = PendingMirrorPoller(config, github_scan=False)
            poller.run_once(log_waiting=False)
            outcome = poller.process_state_key(event.state_key)
    print(json.dumps(result.__dict__, indent=2, ensure_ascii=False))
    # Surface real sync failures to Jenkins: the PR stays queued for later
    # retries, but the build must go red so the failure is noticed.
    if outcome is not None and outcome.status in {"waiting", "error"}:
        return 1
    return 0


def cmd_state_prune(args: argparse.Namespace) -> int:
    config = load_config()
    store = JsonFileStateStore(config.state_file, mirror_map=config.mirror_map)
    stats = prune_bot1_state(
        config,
        store,
        retention_days=args.days,
        dry_run=args.dry_run,
        check_orphan_pending=not args.skip_orphan_pending,
    )
    print(json.dumps(stats.to_dict(), indent=2, ensure_ascii=False))
    return 0


def cmd_state_canonicalize(args: argparse.Namespace) -> int:
    config = load_config()
    store = JsonFileStateStore(config.state_file, mirror_map=config.mirror_map)
    stats = store.canonicalize_all(dry_run=args.dry_run)
    print(json.dumps(stats, indent=2, ensure_ascii=False))
    return 0


def cmd_cleanup_sweep(args: argparse.Namespace) -> int:
    """Close mirror MRs whose GitHub PR is already closed (dangling-mirror sweep)."""
    from bot1_pr_mirror.cleanup_sweep import main as sweep_main

    argv = []
    if args.github_repo:
        argv.extend(["--github-repo", args.github_repo])
    if getattr(args, "scan_mirrors", False):
        argv.append("--scan-mirrors")
    if args.dry_run:
        argv.append("--dry-run")
    return sweep_main(argv)


def cmd_query(args: argparse.Namespace) -> int:
    config = load_config()
    store = JsonFileStateStore(config.state_file, mirror_map=config.mirror_map)
    if args.github_pr and args.github_repo:
        data = query_by_github_pr(store, github_repo=args.github_repo, github_pr=int(args.github_pr))
        print(json.dumps(data or {"found": False}, indent=2, ensure_ascii=False))
    elif args.head_sha:
        data = query_by_head_sha(store, args.head_sha)
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        print(json.dumps(list_active(store), indent=2, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bot 1: GitHub PR → GitCode CI mirror")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="Webhook HTTP server + pending gate worker (production)")
    serve.set_defaults(func=cmd_serve)

    poll = sub.add_parser("poll", help="GitHub API scan + pending queue (no webhook)")
    poll.set_defaults(func=cmd_poll)

    poll_once = sub.add_parser("poll-once", help="One scan + pending iteration")
    poll_once.set_defaults(func=cmd_poll_once)

    handle = sub.add_parser("handle", help="Process one pull_request JSON file (debug)")
    handle.add_argument("event_file", help="Path to pull_request event JSON")
    handle.add_argument("--delivery-id", default="", help="Simulated X-GitHub-Delivery id")
    handle.set_defaults(func=cmd_handle)

    handle_pr = sub.add_parser(
        "handle-pr",
        help="Fetch and process one GitHub PR (Jenkins job friendly)",
    )
    handle_pr.add_argument("--github-repo", default="", help="e.g. org/repo")
    handle_pr.add_argument("--github-pr", type=int, default=0, help="GitHub PR number")
    handle_pr.add_argument(
        "--action",
        default="synchronize",
        choices=[
            "opened",
            "synchronize",
            "reopened",
            "closed",
            "edited",
            "labeled",
            "unlabeled",
        ],
        help="Action to simulate after fetching the PR",
    )
    handle_pr.add_argument("--delivery-id", default="", help="Jenkins delivery/build id")
    handle_pr.set_defaults(func=cmd_handle_pr)

    state_prune = sub.add_parser("state-prune", help="Prune old cleaned syncs, deliveries, orphan pending")
    state_prune.add_argument(
        "--days",
        type=int,
        default=None,
        help="Retention window in days (default: BOT1_STATE_PRUNE_RETENTION_DAYS or 5)",
    )
    state_prune.add_argument("--dry-run", action="store_true", help="Report only, do not write state")
    state_prune.add_argument(
        "--skip-orphan-pending",
        action="store_true",
        help="Skip GitHub API checks for orphan pending entries",
    )
    state_prune.set_defaults(func=cmd_state_prune)

    state_canonicalize = sub.add_parser(
        "state-canonicalize",
        help="Rewrite former-name state keys to current BOT_MIRROR_MAP names",
    )
    state_canonicalize.add_argument(
        "--dry-run",
        action="store_true",
        help="Report only, do not write state",
    )
    state_canonicalize.set_defaults(func=cmd_state_canonicalize)

    cleanup_sweep = sub.add_parser(
        "cleanup-sweep",
        help="Close mirror MRs left open after their GitHub PR closed/merged",
    )
    cleanup_sweep.add_argument(
        "--github-repo",
        default="",
        help="Limit sweep to one mapped github org/repo (default: all mapped repos)",
    )
    cleanup_sweep.add_argument(
        "--scan-mirrors",
        action="store_true",
        help="Scan open GitCode mirror MRs (bot1 metadata) instead of state records",
    )
    cleanup_sweep.add_argument(
        "--dry-run",
        action="store_true",
        help="Report dangling mirrors without closing them",
    )
    cleanup_sweep.set_defaults(func=cmd_cleanup_sweep)

    query = sub.add_parser("query", help="Query sync state (for Bot 2)")
    query.add_argument("--github-repo", help="e.g. org/repo")
    query.add_argument("--github-pr", type=int, help="GitHub PR number")
    query.add_argument("--head-sha", help="Last synced head SHA")
    query.set_defaults(func=cmd_query)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

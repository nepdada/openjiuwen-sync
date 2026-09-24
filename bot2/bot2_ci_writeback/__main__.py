"""CLI: poll, scan once, webhook serve."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from bot2_ci_writeback.comment_sync_probe import main as probe_comments_main
from bot2_ci_writeback.config import load_config, resolve_probe_state_file
from bot2_ci_writeback.health import HealthServer
from bot2_ci_writeback.poller import Poller
from bot2_ci_writeback.processor import CIResultProcessor
from bot2_ci_writeback.scanner.gitcode_scanner import GitCodeScanner
from bot2_ci_writeback.state.store import StateStore
from bot2_ci_writeback.webhook import (
    is_github_comment_mutation_event,
    is_github_review_thread_event,
    parse_github_comment_mutation,
    parse_github_review_thread_mutation,
    parse_gitcode_mr_target,
    parse_gitcode_note_mutation,
    start_webhook_server,
)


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


def _unwrap_payload(payload: dict[str, Any]) -> dict[str, Any]:
    nested = payload.get("payload")
    if isinstance(nested, dict):
        return nested
    if isinstance(nested, str):
        try:
            data = json.loads(nested)
        except json.JSONDecodeError:
            return payload
        if isinstance(data, dict):
            return data
    return payload


def _load_payload(path: str) -> dict[str, Any]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("webhook payload must be a JSON object")
    return _unwrap_payload(payload)


def _github_event_name(args: argparse.Namespace) -> str:
    return (
        args.github_event
        or os.getenv("GITHUB_EVENT_NAME", "")
        or os.getenv("GITHUB_EVENT", "")
        or os.getenv("X_GITHUB_EVENT", "")
        or os.getenv("HTTP_X_GITHUB_EVENT", "")
    ).strip().lower()


def _infer_github_event_name(payload: dict[str, Any]) -> str:
    if isinstance(payload.get("thread"), dict):
        return "pull_request_review_thread"
    if isinstance(payload.get("review"), dict) and isinstance(payload.get("pull_request"), dict):
        return "pull_request_review"
    if isinstance(payload.get("comment"), dict):
        issue = payload.get("issue")
        if isinstance(issue, dict) and isinstance(issue.get("pull_request"), dict):
            return "issue_comment"
        if isinstance(payload.get("pull_request"), dict):
            return "pull_request_review_comment"
    return ""


def _print_outcomes(outcomes: list) -> None:
    print(
        json.dumps(
            [item.to_audit_dict() for item in outcomes],
            indent=2,
            ensure_ascii=False,
        )
    )


def _print_skipped(reason: str, **extra: object) -> None:
    payload = {"ok": True, "action": "skipped", "reason": reason, **extra}
    print(json.dumps(payload, ensure_ascii=False))


def cmd_handle(args: argparse.Namespace) -> int:
    config = load_config()
    store = StateStore(config.state_file, mirror_map=config.mirror_map)
    payload = _load_payload(args.event_file)
    source = args.source
    event_name = _github_event_name(args) or _infer_github_event_name(payload)

    with CIResultProcessor(config, store) as processor:
        if source in {"auto", "github"} and event_name:
            if is_github_review_thread_event(event_name, payload):
                if not config.enable_github_comment_sync:
                    _print_skipped("github_comment_sync_disabled", source="github")
                    return 0
                mutation = parse_github_review_thread_mutation(event_name, payload)
                if mutation is None:
                    _print_skipped("no_review_thread_target", source="github", event=event_name)
                    return 0
                outcomes = processor.run_github_review_thread_resolve(
                    github_repo=mutation["github_repo"],
                    github_pr=mutation["github_pr"],
                    github_comment_id=mutation["github_comment_id"],
                    resolved=mutation["action"] == "resolved",
                    thread_id=mutation.get("thread_id") or "",
                )
                store.save()
                _print_outcomes(outcomes)
                return 0

            if is_github_comment_mutation_event(event_name, payload):
                if not config.enable_github_comment_sync:
                    _print_skipped("github_comment_sync_disabled", source="github")
                    return 0
                mutation = parse_github_comment_mutation(event_name, payload)
                if mutation is None:
                    _print_skipped("no_pr_target", source="github", event=event_name)
                    return 0
                if mutation["action"] == "created" or mutation.get("is_review_submission"):
                    outcomes = processor.run_for_github_pr(
                        mutation["github_repo"],
                        mutation["github_pr"],
                    )
                else:
                    outcomes = processor.run_github_comment_mutation(
                        github_repo=mutation["github_repo"],
                        github_pr=mutation["github_pr"],
                        action=mutation["action"],
                        github_comment_id=mutation["github_comment_id"],
                        body=mutation["body"],
                        author=mutation["author"],
                        is_review_comment=mutation["is_review_comment"],
                    )
                store.save()
                _print_outcomes(outcomes)
                return 0

            if source == "github":
                _print_skipped("unsupported_github_event", source="github", event=event_name)
                return 0

        if source in {"auto", "gitcode"}:
            if not config.enable_gitcode_to_github_sync:
                _print_skipped("gitcode_to_github_sync_disabled", source="gitcode")
                return 0
            target = parse_gitcode_mr_target(payload)
            if target is None:
                _print_skipped("no_mr_target", source="gitcode")
                return 0
            owner, repo, mr = target
            note_mut = parse_gitcode_note_mutation(payload)
            if (
                config.enable_github_comment_sync
                and note_mut is not None
                and note_mut["action"] in {"edited", "deleted"}
            ):
                outcomes = processor.run_gitcode_note_mutation(
                    gitcode_owner=owner,
                    gitcode_repo=repo,
                    gitcode_pr=mr,
                    action=note_mut["action"],
                    gitcode_note_id=note_mut["gitcode_note_id"],
                    body=note_mut["body"],
                )
            else:
                outcomes = processor.run_for_gitcode_pr(owner, repo, mr)
            store.save()
            _print_outcomes(outcomes)
            return 0

    _print_skipped("unable_to_detect_source")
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
    parser = argparse.ArgumentParser(description="Bot 2: GitHub PR comments → GitCode")
    sub = parser.add_subparsers(dest="command", required=True)

    poll = sub.add_parser("poll", help="Polling loop (no webhook; not used in production)")
    poll.set_defaults(func=cmd_poll)

    once = sub.add_parser("once", help="Scan and process one iteration")
    once.add_argument("--gitcode-pr", type=int, help="Process a single mirror PR number")
    once.set_defaults(func=cmd_once)

    handle = sub.add_parser("handle", help="Process one GitCode/GitHub webhook JSON file")
    handle.add_argument("event_file", help="Path to webhook JSON")
    handle.add_argument(
        "--source",
        choices=["auto", "gitcode", "github"],
        default="auto",
    )
    handle.add_argument("--github-event", default="", help="GitHub event name")
    handle.set_defaults(func=cmd_handle)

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

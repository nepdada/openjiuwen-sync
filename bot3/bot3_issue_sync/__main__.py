"""Command-line interface for Bot3."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from .logutil import log

from .config import load_config
from .events import parse_gitcode_webhook
from .gitcode_client import GitCodeIssuesClient
from .github_events import parse_github_webhook
from .github_app_auth import GitHubAppAuth
from .github_client import GitHubIssuesClient
from .processor import IssueSyncProcessor
from .reverse_processor import ReverseIssueSyncProcessor
from .server import start_server
from .state import StateStore, get_state_store


def cmd_state_canonicalize(args: argparse.Namespace) -> int:
    import json

    config = load_config()
    store = get_state_store(
        config.state_file,
        reload_on_save=config.state_reload_on_save,
        pretty_json=config.state_pretty_json,
        pending_webhook_max=config.pending_webhook_max,
        mirror_map=config.mirror_map,
    )
    stats = store.canonicalize_all(dry_run=args.dry_run)
    print(json.dumps(stats, indent=2, ensure_ascii=False))
    return 0


def _log_reconcile_todo(command: str) -> int:
    log("bot3", f"{command}: reconciliation is not implemented yet")
    return 0


def cmd_once(_: argparse.Namespace) -> int:
    return _log_reconcile_todo("once")


def cmd_poll(_: argparse.Namespace) -> int:
    return _log_reconcile_todo("poll")


def _load_headers(path: str) -> dict[str, str]:
    if not path:
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return {}
    return {str(key): str(value) for key, value in data.items()}


def _source_from_payload(payload: dict, event_name: str) -> str:
    if event_name in {"issues", "issue_comment"}:
        return "github"
    if payload.get("object_kind") or payload.get("event_type") or payload.get("project"):
        return "gitcode"
    if isinstance(payload.get("repository"), dict) and isinstance(payload.get("issue"), dict):
        repo = str(payload["repository"].get("full_name") or "")
        if "github.com" in str(payload.get("issue")) or payload.get("sender"):
            return "github"
        if repo:
            return "gitcode"
    return ""


def _default_github_event_name(payload: dict, event_name: str) -> str:
    if event_name:
        return event_name
    return "issue_comment" if isinstance(payload.get("comment"), dict) else "issues"


def cmd_handle(args: argparse.Namespace) -> int:
    payload = json.loads(Path(args.event_file).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        print(json.dumps({"ok": False, "reason": "payload_not_object"}))
        return 2
    headers = _load_headers(args.headers_file)
    event_name = (
        args.github_event
        or os.getenv("GITHUB_EVENT_NAME", "")
        or os.getenv("X_GITHUB_EVENT", "")
        or headers.get("X-GitHub-Event", "")
    ).strip().lower()
    source = args.source if args.source != "auto" else _source_from_payload(payload, event_name)
    if source not in {"gitcode", "github"}:
        print(json.dumps({"ok": False, "reason": "unable_to_detect_source"}))
        return 2
    if source == "github":
        event_name = _default_github_event_name(payload, event_name)

    # One-shot Jenkins handling is GitHub -> GitCode by default and therefore
    # must not require a GitHub App. The legacy GitCode source checks for App
    # credentials below only when that direction is explicitly enabled.
    config = load_config(require_github_app=False)
    if source == "gitcode" and not config.enable_gitcode_to_github_sync:
        print(
            json.dumps(
                {
                    "ok": True,
                    "source": "gitcode",
                    "action": "skipped",
                    "reason": "gitcode_to_github_sync_disabled",
                }
            )
        )
        return 0
    store = get_state_store(
        config.state_file,
        reload_on_save=config.state_reload_on_save,
        pretty_json=config.state_pretty_json,
        pending_webhook_max=config.pending_webhook_max,
        mirror_map=config.mirror_map,
    )
    auth = None
    github = None
    if source == "gitcode":
        if config.github_app is None:
            print(json.dumps({"ok": False, "reason": "github_app_missing"}))
            return 2
        auth = GitHubAppAuth(config.github_app)
        github = GitHubIssuesClient(
            auth.get_token,
            timeout=config.api_timeout_seconds,
            retry_attempts=config.api_retry_attempts,
        )
    gitcode = None
    if config.gitcode_token:
        gitcode = GitCodeIssuesClient(
            config.gitcode_token,
            web_token=config.gitcode_web_token,
            web_refresh_token=config.gitcode_web_refresh_token,
            web_auth_store=config.data_dir / "gitcode-web-auth.json",
            timeout=config.api_timeout_seconds,
            retry_attempts=config.api_retry_attempts,
        )
    try:
        if source == "github":
            if gitcode is None:
                print(json.dumps({"ok": False, "reason": "gitcode_token_missing"}))
                return 2
            event = parse_github_webhook(event_name, payload, headers=headers)
            if event is None:
                print(json.dumps({"ok": True, "action": "skipped", "source": "github"}))
                return 0
            action = ReverseIssueSyncProcessor(config, store, gitcode).process(event)
        else:
            if github is None:
                print(json.dumps({"ok": False, "reason": "github_app_missing"}))
                return 2
            event = parse_gitcode_webhook(payload, headers=headers)
            if event is None:
                print(json.dumps({"ok": True, "action": "skipped", "source": "gitcode"}))
                return 0
            action = IssueSyncProcessor(config, store, github, gitcode).process(event)
        store.save_if_dirty()
        print(json.dumps({"ok": True, "source": source, "action": action}, ensure_ascii=False))
        return 0
    finally:
        if github is not None:
            github.close()
        if gitcode is not None:
            gitcode.close()
        if auth is not None:
            auth.close()


def cmd_serve(_: argparse.Namespace) -> int:
    config = load_config()
    store = get_state_store(
        config.state_file,
        reload_on_save=config.state_reload_on_save,
        pretty_json=config.state_pretty_json,
        pending_webhook_max=config.pending_webhook_max,
        mirror_map=config.mirror_map,
    )
    auth = GitHubAppAuth(config.github_app)
    client = GitHubIssuesClient(
        auth.get_token,
        timeout=config.api_timeout_seconds,
        retry_attempts=config.api_retry_attempts,
    )
    gitcode_client = None
    if config.gitcode_token:
        gitcode_client = GitCodeIssuesClient(
            config.gitcode_token,
            web_token=config.gitcode_web_token,
            web_refresh_token=config.gitcode_web_refresh_token,
            web_auth_store=config.data_dir / "gitcode-web-auth.json",
            timeout=config.api_timeout_seconds,
            retry_attempts=config.api_retry_attempts,
        )
        if not config.gitcode_web_token:
            log(
                "bot3",
                "GITCODE_WEB_TOKEN not set; reverse issue type sync disabled "
                "(labels/title still work via PAT)",
            )
    else:
        log(
            "bot3",
            "GITCODE_TOKEN not set; reverse GitHub issue sync is disabled",
        )
    processor = IssueSyncProcessor(config, store, client, gitcode_client)
    reverse_processor = (
        ReverseIssueSyncProcessor(config, store, gitcode_client)
        if gitcode_client is not None
        else None
    )
    if reverse_processor is not None and not config.github_webhook_secret:
        log(
            "bot3",
            "WARNING: reverse GitHub issue sync is enabled but "
            "BOT3_GITHUB_WEBHOOK_SECRET is empty; /github/webhook accepts "
            "UNAUTHENTICATED requests that perform GitCode writes. Set "
            "BOT3_GITHUB_WEBHOOK_SECRET in production.",
        )
    server = start_server(config, store, processor, reverse_processor)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("bot3", "shutdown")
    finally:
        server.shutdown()
        server.server_close()
        client.close()
        if gitcode_client is not None:
            gitcode_client.close()
        auth.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bot 3: GitHub issues to GitCode")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command, handler, help_text in (
        ("serve", cmd_serve, "Run the GitCode webhook HTTP server"),
        ("once", cmd_once, "Reconcile once (not implemented yet)"),
        ("poll", cmd_poll, "Poll for reconciliation (not implemented yet)"),
    ):
        subparser = subparsers.add_parser(command, help=help_text)
        subparser.set_defaults(func=handler)
    handle = subparsers.add_parser(
        "handle",
        help="Process one GitCode/GitHub issue webhook JSON file",
    )
    handle.add_argument("event_file", help="Path to webhook JSON")
    handle.add_argument(
        "--source",
        choices=["auto", "gitcode", "github"],
        default="auto",
    )
    handle.add_argument("--github-event", default="", help="GitHub event name")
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

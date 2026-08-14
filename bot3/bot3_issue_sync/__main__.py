"""Command-line interface for Bot3."""

from __future__ import annotations

import argparse

from .logutil import log

from .config import load_config
from .gitcode_client import GitCodeIssuesClient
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
    parser = argparse.ArgumentParser(description="Bot 3: GitCode issues to GitHub")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command, handler, help_text in (
        ("serve", cmd_serve, "Run the GitCode webhook HTTP server"),
        ("once", cmd_once, "Reconcile once (not implemented yet)"),
        ("poll", cmd_poll, "Poll for reconciliation (not implemented yet)"),
    ):
        subparser = subparsers.add_parser(command, help=help_text)
        subparser.set_defaults(func=handler)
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

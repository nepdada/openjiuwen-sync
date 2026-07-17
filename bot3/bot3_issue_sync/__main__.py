"""Command-line interface for Bot3."""

from __future__ import annotations

import argparse

from shared.logging.console import log

from .config import load_config
from .gitcode_client import GitCodeIssuesClient
from .github_app_auth import GitHubAppAuth
from .github_client import GitHubIssuesClient
from .processor import IssueSyncProcessor
from .server import start_server
from .state import StateStore


def _log_reconcile_todo(command: str) -> int:
    log("bot3", f"{command}: reconciliation is not implemented yet")
    return 0


def cmd_once(_: argparse.Namespace) -> int:
    return _log_reconcile_todo("once")


def cmd_poll(_: argparse.Namespace) -> int:
    return _log_reconcile_todo("poll")


def cmd_serve(_: argparse.Namespace) -> int:
    config = load_config()
    store = StateStore(config.state_file)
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
            timeout=config.api_timeout_seconds,
            retry_attempts=config.api_retry_attempts,
        )
    else:
        log(
            "bot3",
            "GITCODE_TOKEN not set; skipping field/comment backfill on issue create",
        )
    processor = IssueSyncProcessor(config, store, client, gitcode_client)
    server = start_server(config, store, processor)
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
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

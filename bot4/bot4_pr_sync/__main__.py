"""Command-line interface for Bot4."""

from __future__ import annotations

import argparse

from gitcode_api import GitCode

from shared.logging.console import log

from .config import load_config
from .github_app_auth import GitHubAppAuth
from .github_client import GitHubSyncClient
from .processor import PrSyncProcessor
from .server import start_server
from .state import StateStore


def cmd_serve(_: argparse.Namespace) -> int:
    config = load_config()
    store = StateStore(config.state_file)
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
    processor = PrSyncProcessor(
        config,
        store,
        gitcode=gitcode,
        github=github,
        github_fork=github_fork,
    )
    if not config.webhook_secret:
        log(
            "bot4",
            "WARNING: BOT4_WEBHOOK_SECRET is empty; /gitcode/webhook accepts "
            "UNAUTHENTICATED requests. Set BOT4_WEBHOOK_SECRET in production.",
        )
    server = start_server(config, processor)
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bot 4: GitCode open PR to GitHub PR")
    subparsers = parser.add_subparsers(dest="command", required=True)
    serve = subparsers.add_parser("serve", help="Run the GitCode webhook HTTP server")
    serve.set_defaults(func=cmd_serve)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

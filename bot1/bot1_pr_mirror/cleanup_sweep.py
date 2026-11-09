#!/usr/bin/env python3
"""Bot1 cleanup sweep: close mirror MRs whose GitHub PR is already closed.

Webhook outages or lost ``pull_request.closed`` deliveries leave mirror MRs
open after the upstream GitHub PR was merged/closed. Those dangling mirrors
show merge conflicts against the freshly synced base branch. This sweep:

1. scans Bot1 state for ``active`` sync records,
2. fetches the GitHub PR state,
3. re-runs the normal ``closed`` cleanup (close mirror MR + delete branch)
   for every PR that is no longer open on GitHub.

Usage (from repo root, with bot1 env loaded):
    python -m bot1_pr_mirror.cleanup_sweep --github-repo mindspore-ai/hyper-parallel
    python -m bot1_pr_mirror.cleanup_sweep --github-repo mindspore-ai/hyper-parallel --dry-run
"""

from __future__ import annotations

import argparse
import json

import httpx

from bot1_pr_mirror.config import load_config
from bot1_pr_mirror.github_client import GitHubPRClient
from bot1_pr_mirror.github_retry import github_token_for_repo
from bot1_pr_mirror.handler import PREventHandler
from bot1_pr_mirror.models.events import pull_request_event_from_api
from bot1_pr_mirror.models.state import MirrorSyncRecord
from bot1_pr_mirror.state import JsonFileStateStore
from shared.logging.console import log


def _github_pr_is_closed(config, record: MirrorSyncRecord) -> bool | None:
    """True/False when GitHub PR state is known; None on transient errors."""
    owner, repo = GitHubPRClient.split_repo(record.github_repo)
    token = github_token_for_repo(config, record.github_repo)
    try:
        with GitHubPRClient(token, timeout=config.github_api_timeout_seconds) as client:
            raw = client.get_pull_request(owner, repo, record.github_pr)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            return True
        log(
            "bot1",
            f"cleanup sweep fetch failed for {record.state_key}: {exc}",
        )
        return None
    except httpx.RequestError as exc:
        log(
            "bot1",
            f"cleanup sweep fetch error for {record.state_key}: {exc}",
        )
        return None
    return str(raw.get("state") or "").lower() != "open"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--github-repo",
        default="",
        help="Limit the sweep to one mapped github org/repo (default: all mapped repos)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Report only, do not clean")
    args = parser.parse_args(argv)

    config = load_config()
    repos = config.mirror_map.mapped_github_repos()
    if args.github_repo:
        if config.mirror_map.resolve(args.github_repo) is None:
            print(
                json.dumps(
                    {"ok": False, "error": f"github repo {args.github_repo} not in BOT_MIRROR_MAP"},
                    indent=2,
                )
            )
            return 2
        repos = [args.github_repo]

    store = JsonFileStateStore(config.state_file, mirror_map=config.mirror_map)
    candidates: list[MirrorSyncRecord] = []
    for record in store.list_active_syncs():
        if not any(config.mirror_map.same_github(record.github_repo, repo) for repo in repos):
            continue
        candidates.append(record)

    report: list[dict[str, object]] = []
    closed_count = 0
    with PREventHandler(config, store) as handler:
        for record in sorted(candidates, key=lambda item: item.state_key):
            state = _github_pr_is_closed(config, record)
            if state is None:
                report.append(
                    {
                        "state_key": record.state_key,
                        "status": "skipped",
                        "reason": "github_fetch_failed",
                    }
                )
                continue
            if not state:
                report.append(
                    {
                        "state_key": record.state_key,
                        "status": "up_to_date",
                        "reason": "github_pr_open",
                    }
                )
                continue

            if args.dry_run:
                report.append(
                    {
                        "state_key": record.state_key,
                        "status": "needs_cleanup",
                        "reason": "github_pr_closed",
                    }
                )
                continue

            owner, repo = GitHubPRClient.split_repo(record.github_repo)
            token = github_token_for_repo(config, record.github_repo)
            with GitHubPRClient(token, timeout=config.github_api_timeout_seconds) as client:
                raw = client.get_pull_request(owner, repo, record.github_pr)
            event = pull_request_event_from_api(
                raw,
                action="closed",
                repository={"full_name": record.github_repo},
            )
            result = handler.handle(event)
            log("bot1", f"cleanup sweep {record.state_key} ({result.reason})")
            if result.reason == "cleaned":
                closed_count += 1
            report.append(
                {
                    "state_key": record.state_key,
                    "status": "cleaned" if result.reason == "cleaned" else "skipped",
                    "reason": result.reason,
                }
            )

    print(
        json.dumps(
            {
                "github_repo": args.github_repo or "all",
                "scanned": len(candidates),
                "cleaned": closed_count,
                "dry_run": args.dry_run,
                "records": report,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

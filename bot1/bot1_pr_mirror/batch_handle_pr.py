#!/usr/bin/env python3
"""Batch-drive Bot1 ``handle-pr`` over many GitHub PRs (backlog catch-up).

Reuse in-process helpers instead of shelling out so one process can share the
GitHub token mint path. Active records are deliberately rechecked: the normal
handler compares the live GitHub head with the GitCode branch and performs an
idempotent no-op when they already match. Concurrency is opt-in; each worker
re-reads state under the store's file lock, so two PRs never clobber each other.

Usage (from repo root, with bot1 env loaded as in Jenkins):
    python -m bot1_pr_mirror.batch_handle_pr \
        --github-repo mindspore-ai/hyper-parallel \
        --pr 11 12 13
    python -m bot1_pr_mirror.batch_handle_pr \
        --github-repo mindspore-ai/hyper-parallel --all-open \
        --workers 4 --dry-run
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

from shared.logging.console import log

from bot1_pr_mirror.config import load_config
from bot1_pr_mirror.github_client import GitHubPRClient
from bot1_pr_mirror.github_retry import call_github_with_retry, resolve_github_token
from bot1_pr_mirror.handler import PREventHandler
from bot1_pr_mirror.models.events import pull_request_event_from_api
from bot1_pr_mirror.poller import PendingMirrorPoller
from bot1_pr_mirror.state import JsonFileStateStore


@dataclass
class PrOutcome:
    github_repo: str
    github_pr: int
    status: str
    detail: str = ""


def _resolve_pr_numbers(
    config, github_repo: str, pr_numbers: list[int], all_open: bool
) -> tuple[list[int], str]:
    """Return explicit PR numbers, or discover all open PRs when ``all_open``."""
    if pr_numbers:
        return sorted(set(pr_numbers)), "explicit"
    if not all_open:
        return [], "none"
    owner, repo = GitHubPRClient.split_repo(github_repo)
    with GitHubPRClient(
        resolve_github_token(config, github_repo),
        timeout=config.github_api_timeout_seconds,
    ) as client:
        pulls = client.list_open_pull_requests(owner, repo)
    return sorted(int(pull["number"]) for pull in pulls), "all_open"


def _process_one(config, github_repo: str, pr_number: int, action: str) -> PrOutcome:
    outcome = PrOutcome(github_repo=github_repo, github_pr=pr_number, status="error")
    try:
        store = JsonFileStateStore(config.state_file, mirror_map=config.mirror_map)
        owner, repo = GitHubPRClient.split_repo(github_repo)
        payload = call_github_with_retry(
            config,
            lambda t: GitHubPRClient(
                t, timeout=config.github_api_timeout_seconds
            ).get_pull_request(owner, repo, pr_number),
            log_label=f"batch handle-pr fetch {github_repo}#{pr_number}",
            github_repo=github_repo,
        )

        event = pull_request_event_from_api(
            payload,
            action=action,
            delivery_id=f"batch-{github_repo}#{pr_number}",
            repository={"full_name": github_repo},
        )
        with PREventHandler(config, store) as handler:
            if event.is_cleanup:
                result = handler.handle(event)
            else:
                result = handler.enqueue_sync(event)
                poller = PendingMirrorPoller(config, github_scan=False)
                poll_outcome = poller.process_state_key(event.state_key)
        if not event.is_cleanup and poll_outcome is not None:
            outcome.status = poll_outcome.status
            outcome.detail = poll_outcome.reason
        else:
            outcome.status = "skipped" if result.skipped else result.action
            outcome.detail = result.reason
    except Exception as exc:  # noqa: BLE001 - batch runner keeps going
        outcome.detail = f"{type(exc).__name__}: {exc}"
    return outcome


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--github-repo", required=True, help="e.g. org/repo")
    parser.add_argument("--pr", type=int, nargs="*", default=[], help="PR numbers")
    parser.add_argument(
        "--all-open",
        action="store_true",
        help="Discover all open PRs in the repo (ignores --pr)",
    )
    parser.add_argument(
        "--action",
        default="synchronize",
        choices=["opened", "synchronize", "reopened", "edited"],
        help="Action to simulate (closed is per-PR cleanup, not batch)",
    )
    parser.add_argument(
        "--workers", type=int, default=1, help="Parallel workers (default 1)"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List target PRs and active state without processing",
    )
    args = parser.parse_args(argv)

    config = load_config()
    pr_numbers, source = _resolve_pr_numbers(
        config, args.github_repo, list(args.pr), args.all_open
    )
    if not pr_numbers:
        print(
            json.dumps({"error": "no PRs selected", "source": source}),
            file=sys.stderr,
        )
        return 2

    print(
        json.dumps(
            {
                "github_repo": args.github_repo,
                "source": source,
                "selected": len(pr_numbers),
                "dry_run": args.dry_run,
                "workers": args.workers,
            },
            indent=2,
        )
    )

    if args.dry_run:
        store = JsonFileStateStore(config.state_file, mirror_map=config.mirror_map)
        active = {
            record.state_key
            for record in store.list_active_syncs()
        }
        rows = [
            {
                "pr": number,
                "state_key": f"{args.github_repo}#{number}",
                "already_active": f"{args.github_repo}#{number}" in active,
            }
            for number in pr_numbers
        ]
        print(json.dumps(rows, indent=2))
        return 0

    outcomes: list[PrOutcome] = []
    if args.workers <= 1:
        for number in pr_numbers:
            outcomes.append(
                _process_one(config, args.github_repo, number, args.action)
            )
            log(
                "bot1",
                f"batch {outcomes[-1].status} {args.github_repo}#{number} "
                f"{outcomes[-1].detail}",
            )
    else:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = [
                pool.submit(_process_one, config, args.github_repo, number, args.action)
                for number in pr_numbers
            ]
            for future in as_completed(futures):
                outcomes.append(future.result())

    summary: dict[str, int] = {}
    for item in outcomes:
        summary[item.status] = summary.get(item.status, 0) + 1
    print(
        json.dumps(
            {
                "summary": summary,
                "outcomes": [
                    {
                        "pr": item.github_pr,
                        "status": item.status,
                        "detail": item.detail,
                    }
                    for item in sorted(outcomes, key=lambda o: o.github_pr)
                ],
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    failed = summary.get("error", 0)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

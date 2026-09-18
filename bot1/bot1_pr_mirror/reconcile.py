#!/usr/bin/env python3
"""Bot1 reconcile sweep: ensure every open GitHub PR's mirror is current.

Detects two drift classes that webhook outages cause:
  1. STALE — the GitCode mirror branch (``github-pr-N``) head differs from the
     GitHub PR head (CI gate keeps running old code).
  2. MISSING — no mirror branch at all for an open PR whose gate would apply.

For every drifted PR a fresh ``synchronize``-shaped event is enqueued through
the normal gate + pending pipeline (``batch_handle_pr``-style), so retries,
CLA gating and state bookkeeping all behave exactly like a webhook delivery.

Usage (from repo root, with bot1 env loaded):
    python -m bot1_pr_mirror.reconcile \
        --github-repo mindspore-ai/hyper-parallel \
        --dry-run
    python -m bot1_pr_mirror.reconcile --github-repo mindspore-ai/hyper-parallel
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field

from bot1_pr_mirror.batch_handle_pr import _process_one
from bot1_pr_mirror.config import load_config
from bot1_pr_mirror.github_client import GitHubPRClient
from bot1_pr_mirror.github_retry import resolve_github_token
from bot1_pr_mirror.naming import mirror_branch_name
from bot1_pr_mirror.state import JsonFileStateStore
from shared.logging.console import log


@dataclass
class ReconcileReport:
    github_repo: str
    scanned: int = 0
    up_to_date: int = 0
    stale: list[int] = field(default_factory=list)
    missing: list[int] = field(default_factory=list)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--github-repo", required=True, help="e.g. mindspore-ai/hyper-parallel")
    parser.add_argument(
        "--action",
        default="synchronize",
        choices=["synchronize", "reopened"],
        help="Action to simulate for re-enqueued PRs (default synchronize)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Report drift only")
    args = parser.parse_args(argv)

    config = load_config()
    owner, repo = GitHubPRClient.split_repo(args.github_repo)
    target = config.mirror_map.resolve_github_repo(args.github_repo)
    if target is None:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": (
                        f"github repo {args.github_repo} not in BOT_MIRROR_MAP; "
                        "nothing to reconcile"
                    ),
                },
                indent=2,
            )
        )
        return 2

    # Reuse the handler's mirror service construction (token/scope handling
    # identical to the webhook path) without a full webhook flow.
    from bot1_pr_mirror.handler import PREventHandler

    store = JsonFileStateStore(config.state_file, mirror_map=config.mirror_map)
    with PREventHandler(config, store) as handler:
        mirror = handler._mirror_service(target)

        with GitHubPRClient(
            resolve_github_token(config, args.github_repo),
            timeout=config.github_api_timeout_seconds,
        ) as gh_client:
            pulls = gh_client.list_open_pull_requests(owner, repo)

        report = ReconcileReport(github_repo=args.github_repo)
        report.scanned = len(pulls)
        drifted: list[int] = []

        for pull in pulls:
            number = int(pull["number"])
            gh_head = str((pull.get("head") or {}).get("sha") or "").strip().lower()
            if not gh_head:
                continue
            branch = mirror_branch_name(number)
            try:
                if not mirror.mirror_branch_exists(branch):
                    report.missing.append(number)
                    drifted.append(number)
                    log("bot1", f"reconcile #{number}: mirror branch {branch} MISSING")
                    continue
                if not mirror.branch_points_to_sha(branch, gh_head):
                    report.stale.append(number)
                    drifted.append(number)
                    log("bot1", f"reconcile #{number}: mirror branch {branch} STALE (gh={gh_head[:7]})")
                    continue
            except Exception as exc:  # noqa: BLE001 - per-PR resilience
                # Mirror lookup failure must not abort the sweep; treat as
                # drifted so the re-enqueue path retries with full logging.
                log(
                    "bot1",
                    f"reconcile #{number}: mirror lookup failed ({type(exc).__name__}: "
                    f"{str(exc)[:120]}); treating as drifted",
                )
                drifted.append(number)
                continue
            report.up_to_date += 1

    print(
        json.dumps(
            {
                "github_repo": args.github_repo,
                "scanned_open_prs": report.scanned,
                "up_to_date": report.up_to_date,
                "stale": report.stale,
                "missing": report.missing,
                "dry_run": args.dry_run,
            },
            indent=2,
        )
    )

    if args.dry_run or not drifted:
        return 0

    store = JsonFileStateStore(config.state_file, mirror_map=config.mirror_map)
    outcomes = []
    for number in drifted:
        log("bot1", f"reconcile re-enqueue {args.github_repo}#{number}")
        outcome = _process_one(config, args.github_repo, number, args.action)
        outcomes.append({"pr": number, "status": outcome.status, "detail": outcome.detail})
        log("bot1", f"reconcile {outcome.status} #{number}: {outcome.detail}")

    print(
        json.dumps(
            {
                "reconciled": len(outcomes),
                "outcomes": outcomes,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    failed = sum(1 for o in outcomes if o["status"] == "error")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

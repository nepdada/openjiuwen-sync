#!/usr/bin/env python3
"""Bot1 cleanup sweep: close mirror MRs whose GitHub PR is already closed.

Webhook outages or lost ``pull_request.closed`` deliveries leave mirror MRs
open after the upstream GitHub PR was merged/closed. Those dangling mirrors
show merge conflicts against the freshly synced base branch. This sweep:

1. scans Bot1 state for ``active`` sync records,
2. fetches the GitHub PR state,
3. re-runs the normal ``closed`` cleanup (close mirror MR + delete branch)
   for every PR that is no longer open on GitHub.

With ``--scan-mirrors`` it instead scans all open GitCode mirror MRs carrying
bot1 metadata (across mapped repos) and closes those whose GitHub PR is
closed — covering dangling mirrors whose state record is already gone.

Usage (from repo root, with bot1 env loaded):
    python -m bot1_pr_mirror.cleanup_sweep --github-repo mindspore-ai/hyper-parallel
    python -m bot1_pr_mirror.cleanup_sweep --github-repo mindspore-ai/hyper-parallel --dry-run
    python -m bot1_pr_mirror.cleanup_sweep --scan-mirrors --dry-run
"""

from __future__ import annotations

import argparse
import json
from dataclasses import replace

import httpx

from bot1_pr_mirror.config import load_config
from bot1_pr_mirror.github_client import GitHubPRClient
from bot1_pr_mirror.github_retry import github_token_for_repo
from bot1_pr_mirror.handler import PREventHandler
from bot1_pr_mirror.models.events import pull_request_event_from_api
from bot1_pr_mirror.models.state import MirrorSyncRecord
from bot1_pr_mirror.state import JsonFileStateStore
from shared.logging.console import log

_TRANSIENT_GITHUB_STATUS = frozenset({429, 500, 502, 503, 504})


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


def _raw_github_pr(config, github_repo: str, github_pr: int):
    owner, repo = GitHubPRClient.split_repo(github_repo)
    token = github_token_for_repo(config, github_repo)
    with GitHubPRClient(token, timeout=config.github_api_timeout_seconds) as client:
        return client.get_pull_request(owner, repo, github_pr)


def _sweep_state_records(
    config,
    repos: list[str],
    candidates: list[MirrorSyncRecord],
    handler: PREventHandler,
    dry_run: bool,
) -> tuple[list[dict[str, object]], int]:
    report: list[dict[str, object]] = []
    closed_count = 0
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

        if dry_run:
            report.append(
                {
                    "state_key": record.state_key,
                    "status": "needs_cleanup",
                    "reason": "github_pr_closed",
                }
            )
            continue

        raw = _raw_github_pr(config, record.github_repo, record.github_pr)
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
    return report, closed_count


def _sweep_open_mirrors(
    config,
    repos: list[str],
    handler: PREventHandler,
    dry_run: bool,
) -> tuple[list[dict[str, object]], int]:
    """Scan open mirror MRs with bot1 meta; close those whose GitHub PR closed."""
    from bot1_pr_mirror.gitcode_mirror import GitCodeMirrorService

    report: list[dict[str, object]] = []
    closed_count = 0
    for github_repo in repos:
        target = config.mirror_map.resolve(github_repo)
        if target is None:
            continue
        mirror = GitCodeMirrorService(
            handler._gitcode(target),
            branch_client=(
                handler._gitcode_branch(target)
                if target.uses_external_branch_repo
                else None
            ),
            mr_owner=target.gitcode_owner,
            mr_repo=target.gitcode_repo,
            branch_owner=target.branch_repo_owner,
            branch_repo=target.branch_repo_name,
            codearts_test_env=config.codearts_test_env,
            gitcode_testers=config.gitcode_testers,
        )
        try:
            metas = mirror.list_all_open_mirror_metas()
        except Exception as exc:  # noqa: BLE001 - per-repo resilience
            log("bot1", f"cleanup sweep mirror scan failed for {github_repo}: {exc}")
            report.append(
                {
                    "github_repo": github_repo,
                    "status": "skipped",
                    "reason": "gitcode_scan_failed",
                }
            )
            continue

        log("bot1", f"cleanup sweep mirror scan {github_repo}: {len(metas)} open mirror MR(s)")
        # GitHub PR numbers may repeat across duplicate mirrors; dedupe.
        seen: set[tuple[int, int]] = set()
        for mr_number, github_pr, _head_sha in sorted(metas, key=lambda m: m[1]):
            if (github_pr, mr_number) in seen:
                continue
            seen.add((github_pr, mr_number))
            state_key = f"{github_repo}#{github_pr}"

            # Skip PRs that still have an active state record — the
            # state-record sweep owns them and keeps the record bookkeeping.
            if handler._store.get_sync(state_key) is not None and (
                handler._store.get_sync(state_key).status == "active"
            ):
                report.append(
                    {
                        "state_key": state_key,
                        "gitcode_mr": mr_number,
                        "status": "up_to_date",
                        "reason": "managed_by_state_sweep",
                    }
                )
                continue

            try:
                raw = _raw_github_pr(config, github_repo, github_pr)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in _TRANSIENT_GITHUB_STATUS:
                    report.append(
                        {
                            "state_key": state_key,
                            "gitcode_mr": mr_number,
                            "status": "skipped",
                            "reason": "github_fetch_failed",
                        }
                    )
                    continue
                raise
            if str(raw.get("state") or "").lower() == "open":
                report.append(
                    {
                        "state_key": state_key,
                        "gitcode_mr": mr_number,
                        "status": "up_to_date",
                        "reason": "github_pr_open",
                    }
                )
                continue

            if dry_run:
                report.append(
                    {
                        "state_key": state_key,
                        "gitcode_mr": mr_number,
                        "status": "needs_cleanup",
                        "reason": "github_pr_closed",
                    }
                )
                continue

            event = pull_request_event_from_api(
                raw,
                action="closed",
                repository={"full_name": github_repo},
            )
            result = handler.handle(event)
            log("bot1", f"cleanup sweep {state_key} MR!{mr_number} ({result.reason})")
            if result.reason == "cleaned":
                closed_count += 1
            report.append(
                {
                    "state_key": state_key,
                    "gitcode_mr": mr_number,
                    "status": "cleaned" if result.reason == "cleaned" else "skipped",
                    "reason": result.reason,
                }
            )
    return report, closed_count


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--github-repo",
        default="",
        help="Limit the sweep to one mapped github org/repo (default: all mapped repos)",
    )
    parser.add_argument(
        "--scan-mirrors",
        action="store_true",
        help=(
            "Scan open GitCode mirror MRs (bot1 metadata) instead of state "
            "records; closes mirrors whose GitHub PR is closed even when the "
            "state record is missing"
        ),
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
    # Swept PRs were merged long ago; GitCode's auto-merge window has passed, so
    # check the mirror MR state once instead of waiting for it.
    sweep_config = replace(config, merged_verify_timeout_seconds=0.0)
    with PREventHandler(sweep_config, store) as handler:
        if args.scan_mirrors:
            report, closed_count = _sweep_open_mirrors(
                config, repos, handler, args.dry_run
            )
            scanned = sum(
                1
                for item in report
                if item.get("status") in {"cleaned", "up_to_date", "needs_cleanup"}
            )
        else:
            candidates: list[MirrorSyncRecord] = []
            for record in store.list_active_syncs():
                if not any(
                    config.mirror_map.same_github(record.github_repo, repo)
                    for repo in repos
                ):
                    continue
                candidates.append(record)
            report, closed_count = _sweep_state_records(
                config, repos, candidates, handler, args.dry_run
            )
            scanned = len(candidates)

    print(
        json.dumps(
            {
                "github_repo": args.github_repo or "all",
                "scan_mirrors": args.scan_mirrors,
                "scanned": scanned,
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


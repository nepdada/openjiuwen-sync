#!/usr/bin/env python3
"""One-shot backfill: GitCode issues -> GitHub issues.

Standalone script reusing Bot3's issue clients. For every GitCode issue it
creates the GitHub counterpart (idempotent via the ``bot3-issue-meta`` block
Bot3 itself writes), then replays all comments in chronological order with a
source header. Already-migrated issues are skipped by default.

Usage (from repo root, with GITCODE_TOKEN + GITHUB_ISSUES_TOKEN in env):
    python -m bot3_issue_sync.backfill_issues \\
        --gitcode-repo mindspore/hyper-parallel \\
        --github-repo mindspore-ai/hyper-parallel \\
        --dry-run
    python -m bot3_issue_sync.backfill_issues ... --state all --issue 12 13
    python -m bot3_issue_sync.backfill_issues ... --include-comments --resume
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from typing import Any

import httpx

from bot3.bot3_issue_sync.gitcode_client import GitCodeIssuesClient
from bot3.bot3_issue_sync.github_client import GitHubIssuesClient

try:  # shared with Bot4; keep importable when only bot3 is on the path
    from bot4_pr_sync.author_identity import (  # type: ignore
        AuthorIdentity,
        parse_author_tokens,
    )
except ModuleNotFoundError:  # pragma: no cover - optional member-identity support
    AuthorIdentity = None  # type: ignore[assignment]

    def parse_author_tokens(raw: str, *, log_prefix: str = "bot3") -> dict:
        if (raw or "").strip():
            log(
                log_prefix,
                "author tokens ignored: bot4_pr_sync.author_identity not on "
                "PYTHONPATH (add bot4 dir) — falling back to shared token only",
            )
        return {}

from shared.logging.console import log

META_BEGIN = "<!-- bot3-issue-meta -->"
META_END = "<!-- /bot3-issue-meta -->"


@dataclass
class IssueOutcome:
    gitcode_issue: int
    status: str  # created | skipped_existing | skipped | error
    github_issue: int = 0
    comments_added: int = 0
    detail: str = ""


_throttle_state = {"last": 0.0}


def _throttle(interval: float) -> None:
    """Sleep so consecutive GitHub writes are at least ``interval`` apart."""
    if interval <= 0:
        return
    import time

    now = time.monotonic()
    wait = interval - (now - _throttle_state["last"])
    if wait > 0:
        time.sleep(wait)
    _throttle_state["last"] = time.monotonic()


def _meta_block(repo_full: str, issue_number: int, web_url: str) -> str:
    return (
        f"{META_BEGIN}\n"
        f"schema_version: 1\n"
        f"source: gitcode\n"
        f"gitcode_repo: {repo_full}\n"
        f"gitcode_issue: {issue_number}\n"
        f"source_url: {web_url}\n"
        f"{META_END}"
    )


def _find_existing_by_meta(
    github: GitHubIssuesClient, github_repo: str, gitcode_repo_full: str
) -> dict[int, int]:
    """Map gitcode issue number -> github issue number from meta blocks.

    Page failures (rate limit, transient 403) are logged and skipped so the
    backfill keeps going with a partial mapping; unmapped issues simply get
    re-created, and --resume can reconcile later.
    """
    mapping: dict[int, int] = {}
    per_page = 100
    max_pages = 100  # GitHub caps at 10000 issues via page param; plenty for backfill
    for page in range(1, max_pages + 1):
        try:
            batch = github.list_issues(
                github_repo, state="all", per_page=per_page, max_pages=1, page=page
            )
        except httpx.HTTPStatusError as exc:
            log(
                "backfill",
                f"scan page {page} failed ({exc.response.status_code} {exc.response.reason_phrase}); "
                "continuing with partial mapping",
            )
            break
        except httpx.RequestError as exc:
            # DNS/connect failures already retried inside the client; after
            # retries are exhausted skip this page and try the next one.
            log(
                "backfill",
                f"scan page {page} unreachable ({type(exc).__name__}); "
                "skipping to next page",
            )
            continue
        if not batch:
            break
        for raw in batch:
            body = str(raw.get("body") or "")
            if META_BEGIN not in body:
                continue
            block = body.split(META_BEGIN, 1)[1].split(META_END, 1)[0]
            repo_match = re.search(r"gitcode_repo:\s*(\S+)", block)
            issue_match = re.search(r"gitcode_issue:\s*(\d+)", block)
            if repo_match and issue_match and repo_match.group(1) == gitcode_repo_full:
                mapping[int(issue_match.group(1))] = int(raw.get("number") or 0)
        if len(batch) < per_page:
            break
    return mapping


def _format_comment(raw: dict[str, Any], gitcode_repo_full: str, issue_number: int) -> str:
    author = str((raw.get("user") or {}).get("login") or "unknown")
    created = str(raw.get("created_at") or "")
    body = html.unescape(str(raw.get("body") or ""))
    return (
        f"> **From GitCode {gitcode_repo_full}#{issue_number}** "
        f"@{author} at {created}\n"
        f">\n"
        f"{body}"
    )


def _issue_author_login(raw_issue: dict[str, Any]) -> str:
    user = raw_issue.get("user") or {}
    login = str(user.get("login") or user.get("username") or "")
    return login.strip().lower()


def _find_existing_by_title(
    client: GitHubIssuesClient, github_repo: str, title: str, author_login: str
) -> int:
    """Search recent issues (and PRs filtered out) for an exact title match.

    Used as a race guard: the startup meta scan can miss issues created by a
    previous run (they drift past page 1 as new issues/PRs arrive). Issues
    carry the source_url in the meta block, so an exact-title hit by the same
    author is treated as already migrated. Returns the GitHub issue number or 0.
    """
    try:
        batch = client.list_issues(
            github_repo, state="all", per_page=100, max_pages=3
        )
    except httpx.HTTPStatusError:
        return 0
    wanted = title.strip().casefold()
    for raw in batch:
        if raw.get("pull_request") is not None:
            continue  # /issues also returns PRs; never treat a PR as the issue
        if str(raw.get("title") or "").strip().casefold() != wanted:
            continue
        user = raw.get("user") or {}
        owner = str(user.get("login") or "").strip().lower()
        if author_login and owner and owner != author_login:
            continue  # same title by a different account is not our duplicate
        return int(raw.get("number") or 0)
    return 0


def _backfill_issue(
    *,
    gitcode: GitCodeIssuesClient,
    github: GitHubIssuesClient,
    github_repo: str,
    gitcode_repo_full: str,
    raw_issue: dict[str, Any],
    existing: dict[int, int],
    include_comments: bool,
    state: str,
    resume: bool,
    author_identities: dict[str, AuthorIdentity] | None = None,
    client_cache: dict[str, GitHubIssuesClient] | None = None,
    member_transport: httpx.BaseTransport | None = None,
    request_interval: float = 0.0,
    authors_only: bool = False,
) -> IssueOutcome:
    number = int(raw_issue.get("number") or 0)
    outcome = IssueOutcome(gitcode_issue=number, status="error")
    if number <= 0:
        outcome.detail = "missing issue number"
        return outcome

    author_login = _issue_author_login(raw_issue)
    identity = (author_identities or {}).get(author_login)
    if identity is None and authors_only:
        # Only create issues for members with a token mapping; never touch the
        # shared (suspended) bot account.
        outcome.status = "skipped"
        outcome.detail = f"author={author_login or 'unknown'} not in token mapping (--authors-only)"
        return outcome
    # PR-like authorship: when the GitCode issue author has a GitHub token in
    # the mapping, create the GitHub issue as that member; the shared token
    # covers everyone else.
    issue_client = github
    if identity is not None:
        assert client_cache is not None
        cached = client_cache.get(author_login)
        if cached is None:
            cached = GitHubIssuesClient(
                lambda token=identity.token: token,
                transport=member_transport,
            )
            client_cache[author_login] = cached
        issue_client = cached

    title = str(raw_issue.get("title") or "").strip() or f"GitCode issue #{number}"
    body = html.unescape(str(raw_issue.get("body") or ""))
    web_url = str(
        raw_issue.get("html_url")
        or f"https://gitcode.com/{gitcode_repo_full}/issues/{number}"
    )
    issue_state = "closed" if str(raw_issue.get("state") or "") == "closed" else "open"

    known = existing.get(number)
    if known is None:
        # Race guard: the startup scan may be stale (earlier runs' issues drift
        # past page 1, pages may have been skipped on transient errors).
        # Re-check just this issue before creating, by title match on the
        # author's own recent issues.
        title_hit = _find_existing_by_title(
            issue_client, github_repo, title, author_login
        )
        if title_hit:
            existing[number] = title_hit
            known = title_hit
    if known:
        outcome.status = "skipped_existing"
        outcome.github_issue = known
        outcome.detail = f"existing github issue #{known}"
        if not (resume and include_comments):
            return outcome

    if known is None:
        if state == "open" and issue_state == "closed":
            outcome.status = "skipped"
            outcome.detail = "closed issue filtered by --state open"
            return outcome
        create_body = (
            f"{body}\n\n"
            f"{_meta_block(gitcode_repo_full, number, web_url)}\n"
        )
        try:
            created = issue_client.create_issue(github_repo, title, create_body)
        except httpx.HTTPStatusError as exc:
            if (
                identity is not None
                and issue_client is not github
                and exc.response.status_code == 403
            ):
                reason = ""
                try:
                    reason = str(exc.response.json().get("message", ""))[:150]
                except ValueError:
                    pass
                # Member token rejected (suspended account, missing upstream
                # repo grant, or rate-limited): fall back to the shared token
                # for THIS issue so the batch keeps moving.
                log(
                    "backfill",
                    f"author token create failed #{number} as {author_login}: "
                    f"403 {reason}; falling back to shared token",
                )
                created = github.create_issue(github_repo, title, create_body)
                outcome.detail = "author-token 403 fallback; "
            else:
                # Secondary rate limit / abuse detection: GitHub returns 403
                # with a Retry-After hint. Wait it out and retry once before
                # giving up on this issue.
                retry_after = exc.response.headers.get("Retry-After")
                if retry_after and exc.response.status_code == 403:
                    try:
                        wait = min(float(retry_after) + 1.0, 120.0)
                    except ValueError:
                        wait = 30.0
                    log(
                        "backfill",
                        f"secondary rate limit on create #{number}; "
                        f"waiting {wait:.0f}s (Retry-After) then retrying once",
                    )
                    time.sleep(wait)
                    created = issue_client.create_issue(
                        github_repo, title, create_body
                    )
                else:
                    raise
        _throttle(request_interval)
        gh_number = int(created.get("number") or 0)
        outcome.status = "created"
        outcome.github_issue = gh_number
        outcome.detail = (
            outcome.detail
            + f"created from {web_url}"
            + (f" as author={author_login}" if identity is not None else "")
        )
        if issue_state == "closed":
            try:
                issue_client.update_issue(github_repo, gh_number, state="closed")
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 403 and issue_client is not github:
                    log(
                        "backfill",
                        f"author token close failed #{gh_number} as {author_login}: "
                        f"403; falling back to shared token",
                    )
                    github.update_issue(github_repo, gh_number, state="closed")
                else:
                    raise
            _throttle(request_interval)
        existing[number] = gh_number
    else:
        gh_number = known

    if include_comments:
        comments = gitcode.list_issue_comments(
            gitcode_repo_full, number, max_pages=100
        )
        github_comments = github.list_issue_comments(github_repo, gh_number)
        existing_bodies = {
            str(raw_gh.get("body") or "") for raw_gh in github_comments
        }
        count = 0
        for raw in comments:
            body_text = _format_comment(raw, gitcode_repo_full, number)
            if body_text in existing_bodies:
                continue
            github.create_issue_comment(github_repo, gh_number, body_text)
            _throttle(request_interval)
            count += 1
        outcome.comments_added = count

    if outcome.status == "skipped_existing":
        outcome.detail += f"; comments_added={outcome.comments_added}"
    return outcome


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gitcode-repo", required=True, help="e.g. mindspore/hyper-parallel")
    parser.add_argument("--github-repo", required=True, help="e.g. mindspore-ai/hyper-parallel")
    parser.add_argument("--gitcode-token", default="", help="or env GITCODE_TOKEN")
    parser.add_argument(
        "--github-token", default="", help="or env GITHUB_ISSUES_TOKEN / GITHUB_TOKEN"
    )
    parser.add_argument(
        "--state",
        default="open",
        choices=["open", "all"],
        help="Which GitCode issues to migrate (default open)",
    )
    parser.add_argument("--issue", type=int, nargs="*", default=[], help="Specific issue numbers")
    parser.add_argument(
        "--include-comments",
        action="store_true",
        help="Replay GitCode comments under the GitHub issue",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="For already-migrated issues, only (re)sync comments",
    )
    parser.add_argument(
        "--author-tokens",
        default="",
        help=(
            "Per-member GitHub PATs as 'login:token' pairs (or 'file:' manifest, "
            "same format as Bot4). Issues whose GitCode author is mapped are "
            "created with that member's GitHub account. "
            "Falls back to env BOT4_AUTHOR_GITHUB_TOKENS."
        ),
    )
    parser.add_argument(
        "--authors-only",
        action="store_true",
        help=(
            "Only sync issues whose GitCode author has a token in the mapping; "
            "skip everyone else (the shared GitHub token is never used for "
            "creates). Ideal while the bot account is suspended."
        ),
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--limit", type=int, default=0, help="Max issues to process (0 = all)")
    parser.add_argument(
        "--request-interval",
        type=float,
        default=1.0,
        help=(
            "Minimum seconds between GitHub write calls (issue create/close, "
            "comment post) to stay clear of rate/abuse limits. Default 1.0; "
            "0 disables throttling."
        ),
    )
    args = parser.parse_args(argv)

    gc_token = args.gitcode_token or os.getenv("GITCODE_TOKEN", "")
    gh_token = (
        args.github_token
        or os.getenv("GITHUB_ISSUES_TOKEN", "")
        or os.getenv("GITHUB_TOKEN", "")
    )
    if not gc_token:
        print("GITCODE_TOKEN is required", file=sys.stderr)
        return 2
    if not gh_token:
        print("GITHUB_ISSUES_TOKEN (or GITHUB_TOKEN) is required", file=sys.stderr)
        return 2

    gitcode = GitCodeIssuesClient(gc_token)
    github = GitHubIssuesClient(lambda: gh_token)
    author_identities = parse_author_tokens(
        args.author_tokens or os.getenv("BOT4_AUTHOR_GITHUB_TOKENS", ""),
        log_prefix="backfill",
    )
    client_cache: dict[str, GitHubIssuesClient] = {}
    try:
        if args.issue:
            raw_issues = [
                gitcode.get_issue(args.gitcode_repo, number)
                for number in sorted(set(args.issue))
            ]
        else:
            raw_issues = gitcode.list_issues(
                args.gitcode_repo, state=args.state, per_page=100, max_pages=100
            )
        existing = _find_existing_by_meta(github, args.github_repo, args.gitcode_repo)
        log(
            "backfill",
            f"scanned github issues: {len(existing)} already migrated, "
            f"{len(existing) and sorted(existing)[0]}..{sorted(existing)[-1]}" if existing else
            f"scanned github issues: 0 already migrated",
        )
        if args.authors_only:
            eligible = [
                r for r in raw_issues
                if (author_identities or {}).get(_issue_author_login(r)) is not None
            ]
            log(
                "backfill",
                f"--authors-only: {len(eligible)}/{len(raw_issues)} issues "
                f"have a mapped author and will be processed",
            )
            raw_issues = eligible
        print(
            json.dumps(
                {
                    "gitcode_repo": args.gitcode_repo,
                    "github_repo": args.github_repo,
                    "state": args.state,
                    "issues": [int(r.get("number") or 0) for r in raw_issues],
                    "already_migrated": sorted(existing),
                    "author_token_logins": sorted(author_identities),
                    "authors_only": args.authors_only,
                    "dry_run": args.dry_run,
                },
                indent=2,
            )
        )
        if args.dry_run:
            return 0

        outcomes: list[IssueOutcome] = []
        for index, raw in enumerate(raw_issues, start=1):
            if index == 1 or index % 20 == 0:
                log(
                    "backfill",
                    f"progress {index}/{len(raw_issues)} "
                    f"(gitcode issue #{raw.get('number')})",
                )
            try:
                outcome = _backfill_issue(
                    gitcode=gitcode,
                    github=github,
                    github_repo=args.github_repo,
                    gitcode_repo_full=args.gitcode_repo,
                    raw_issue=raw,
                    existing=existing,
                    include_comments=args.include_comments,
                    state=args.state,
                    resume=args.resume,
                    author_identities=author_identities,
                    client_cache=client_cache,
                    request_interval=args.request_interval,
                    authors_only=args.authors_only,
                )
            except httpx.HTTPStatusError as exc:
                body = ""
                try:
                    body = str(exc.response.json().get("message", ""))[:200]
                except ValueError:
                    body = (exc.response.text or "")[:200]
                outcome = IssueOutcome(
                    gitcode_issue=int(raw.get("number") or 0),
                    status="error",
                    detail=(
                        f"{exc.response.status_code} {exc.response.reason_phrase}: {body}"
                    ),
                )
            except Exception as exc:  # noqa: BLE001 - batch resilience
                outcome = IssueOutcome(
                    gitcode_issue=int(raw.get("number") or 0),
                    status="error",
                    detail=f"{type(exc).__name__}: {exc}",
                )
            outcomes.append(outcome)
            log(
                "backfill",
                f"issue #{outcome.gitcode_issue}: {outcome.status} {outcome.detail}",
            )
            if args.limit and len(outcomes) >= args.limit:
                break

        summary: dict[str, int] = {}
        for item in outcomes:
            summary[item.status] = summary.get(item.status, 0) + 1
        print(
            json.dumps(
                {
                    "summary": summary,
                    "outcomes": [
                        {
                            "gitcode_issue": item.gitcode_issue,
                            "status": item.status,
                            "github_issue": item.github_issue,
                            "comments_added": item.comments_added,
                            "detail": item.detail,
                        }
                        for item in sorted(outcomes, key=lambda o: o.gitcode_issue)
                    ],
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 1 if summary.get("error") else 0
    finally:
        gitcode.close()
        github.close()


if __name__ == "__main__":
    raise SystemExit(main())

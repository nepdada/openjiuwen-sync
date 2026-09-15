#!/usr/bin/env python3
"""Close duplicate GitHub issues created by repeated backfill runs.

Detects duplicates by exact title (+ author) among non-PR issues and closes
all but the "best" copy of each group. Keep rule, in order:
  1. the issue with the most comments (has the conversation history)
  2. failing that, the oldest issue
The duplicates get closed and labelled ``backfill-duplicate``; their meta
mapping stays intact (the kept copy still carries gitcode_issue).

Every action is gated: run with --dry-run first (default), then pass --close.

Usage:
    python -m bot3_issue_sync.dedupe_issues \
        --github-repo mindspore-ai/hyper-parallel \
        --github-token "$GITHUB_ISSUES_TOKEN" \
        --dry-run
    python -m bot3_issue_sync.dedupe_issues ... --close --request-interval 1.0
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field

import httpx

from bot4_pr_sync.author_identity import parse_author_tokens
from shared.logging.console import log

# Flaky-network tolerance: DNS failures (gaierror), connect/read timeouts and
# connection resets are retried with backoff before giving up on a request.
_TRANSIENT_NETWORK_ERRORS = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.ReadTimeout,
    httpx.WriteTimeout,
    httpx.PoolTimeout,
    httpx.RemoteProtocolError,
    httpx.ReadError,
    httpx.WriteError,
)


def _request_with_retry(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    attempts: int = 4,
    base_delay: float = 2.0,
    **kwargs,
) -> httpx.Response:
    last_exc: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return client.request(method, url, **kwargs)
        except _TRANSIENT_NETWORK_ERRORS as exc:
            last_exc = exc
            if attempt >= attempts:
                break
            delay = base_delay * (2 ** (attempt - 1))
            log(
                "dedupe",
                f"network error ({type(exc).__name__}), retry {attempt}/{attempts - 1} "
                f"in {delay:.0f}s: {str(exc)[:120]}",
            )
            time.sleep(delay)
    assert last_exc is not None
    raise last_exc


class GitHubRaw:
    """Minimal GitHub issues client for the cleanup (listing + close + label)."""

    def __init__(self, token: str, *, timeout: float = 60.0) -> None:
        self._http = httpx.Client(
            base_url="https://api.github.com",
            timeout=timeout,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": "2026-03-10",
            },
        )

    def close(self) -> None:
        self._http.close()

    def list_issues(self, repo: str, *, max_pages: int = 100) -> list[dict]:
        """List all non-PR issues, all states, newest first.

        A 403 mid-scan (rate limit / revoked shared token) ends the scan and
        returns what was collected so far — enough for a partial dedupe pass.
        Network errors are retried; if a page still fails it is skipped so
        the scan continues with the next page.
        """
        owner, name = repo.split("/", 1)
        results: list[dict] = []
        for page in range(1, max_pages + 1):
            try:
                response = _request_with_retry(
                    self._http,
                    "GET",
                    f"/repos/{owner}/{name}/issues",
                    params={
                        "state": "all",
                        "per_page": "100",
                        "page": str(page),
                    },
                )
            except _TRANSIENT_NETWORK_ERRORS as exc:
                log(
                    "dedupe",
                    f"scan page {page} unreachable after retries "
                    f"({type(exc).__name__}); skipping to next page",
                )
                continue
            if response.status_code == 403:
                log(
                    "dedupe",
                    f"scan stopped at page {page} (403; shared token rate-limited "
                    f"or unauthorized): partial scan with {len(results)} issues",
                )
                break
            response.raise_for_status()
            batch = response.json()
            if not isinstance(batch, list) or not batch:
                break
            results.extend(item for item in batch if isinstance(item, dict))
            if len(batch) < 100:
                break
        return [item for item in results if item.get("pull_request") is None]

    def close_issue(self, repo: str, number: int, label: str) -> None:
        owner, name = repo.split("/", 1)
        label_response = _request_with_retry(
            self._http,
            "POST",
            f"/repos/{owner}/{name}/issues/{int(number)}/labels",
            json={"labels": [label]},
        )
        label_response.raise_for_status()
        response = _request_with_retry(
            self._http,
            "PATCH",
            f"/repos/{owner}/{name}/issues/{int(number)}",
            json={"state": "closed", "state_reason": "not_planned"},
        )
        response.raise_for_status()


@dataclass
class DupGroup:
    title: str
    author: str
    issues: list[dict] = field(default_factory=list)

    def keep(self) -> dict:
        return max(self.issues, key=lambda i: (int(i.get("comments") or 0), -int(i.get("number") or 0)))


def _group_duplicates(issues: list[dict], *, require_author: bool) -> list[DupGroup]:
    groups: dict[tuple[str, str], DupGroup] = {}
    for raw in issues:
        # Already-closed issues need no action (they were handled in a
        # previous run, or closed manually) — never re-close them.
        if str(raw.get("state") or "") == "closed":
            continue
        title = str(raw.get("title") or "").strip().casefold()
        if not title:
            continue
        author = str((raw.get("user") or {}).get("login") or "").strip().lower()
        key = (title, author if require_author else "")
        groups.setdefault(key, DupGroup(title=title, author=author)).issues.append(raw)
    return [g for g in groups.values() if len(g.issues) > 1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--github-repo", required=True, help="e.g. mindspore-ai/hyper-parallel")
    parser.add_argument("--github-token", default="", help="Shared token fallback (or env GITHUB_ISSUES_TOKEN / GITHUB_TOKEN)")
    parser.add_argument(
        "--author-tokens",
        default="",
        help=(
            "Per-member GitHub PATs as 'login:token' pairs (or 'file:' manifest, "
            "same format as Bot4). Each duplicate is closed with ITS AUTHOR's "
            "token when mapped; --github-token is only a fallback. "
            "Falls back to env BOT4_AUTHOR_GITHUB_TOKENS."
        ),
    )
    parser.add_argument(
        "--close",
        action="store_true",
        help="Actually close duplicates (default is a dry-run report only)",
    )
    parser.add_argument(
        "--same-author",
        action="store_true",
        default=True,
        help="Only group issues by the same author (default; different authors are distinct)",
    )
    parser.add_argument(
        "--label",
        default="backfill-duplicate",
        help="Label applied to closed duplicates (default backfill-duplicate)",
    )
    parser.add_argument(
        "--request-interval",
        type=float,
        default=1.0,
        help="Seconds between write calls (default 1.0)",
    )
    args = parser.parse_args(argv)

    shared_token = (
        args.github_token
        or os.getenv("GITHUB_ISSUES_TOKEN", "")
        or os.getenv("GITHUB_TOKEN", "")
    )
    if not shared_token:
        print("GITHUB_ISSUES_TOKEN (or --github-token) is required", file=sys.stderr)
        return 2

    # Close identity: use the duplicate author's own token when mapped (same
    # txt as Bot4/backfill) so no suspended-bot credentials are ever used.
    author_identities = parse_author_tokens(
        args.author_tokens or os.getenv("BOT4_AUTHOR_GITHUB_TOKENS", ""),
        log_prefix="dedupe",
    )
    member_tokens = {login: idn.token for login, idn in author_identities.items()}
    member_clients: dict[str, GitHubRaw] = {}

    def client_for(author: str) -> GitHubRaw:
        login = (author or "").strip().lower()
        token = member_tokens.get(login)
        if token:
            cached = member_clients.get(login)
            if cached is None:
                cached = GitHubRaw(token)
                member_clients[login] = cached
                log("dedupe", f"closing as author={login} (per-member token)")
            return cached
        return shared_client

    shared_client = GitHubRaw(shared_token)
    client = GitHubRaw(shared_token)  # listing prefers the shared token (read-only)
    try:
        issues = client.list_issues(args.github_repo)
        if not issues and member_tokens:
            # Shared token may be rate-limited/suspended (403 from page 1);
            # retry the scan with the first member token so --close still works.
            fallback_login = sorted(member_tokens)[0]
            log(
                "dedupe",
                f"shared token scan empty; retrying scan as author={fallback_login} "
                "(per-member token)",
            )
            client = member_clients.setdefault(fallback_login, GitHubRaw(member_tokens[fallback_login]))
            issues = client.list_issues(args.github_repo)
        log("dedupe", f"scanned {len(issues)} issues (PRs excluded)")
        groups = _group_duplicates(issues, require_author=args.same_author)
        if not groups:
            print(json.dumps({"duplicates": []}, indent=2))
            return 0

        report = []
        to_close: list[tuple[int, str, int]] = []  # (duplicate_number, author, keep_number)
        for group in groups:
            keep = group.keep()
            dups = [i for i in group.issues if i.get("number") != keep.get("number")]
            report.append(
                {
                    "title": group.title[:80],
                    "author": group.author,
                    "keep": {"number": keep.get("number"), "comments": keep.get("comments")},
                    "duplicates": [
                        {"number": d.get("number"), "comments": d.get("comments")}
                        for d in dups
                    ],
                }
            )
            for d in dups:
                to_close.append(
                    (int(d.get("number") or 0), group.author, int(keep.get("number") or 0))
                )

        print(json.dumps({"mode": "close" if args.close else "dry-run", "groups": report}, indent=2, ensure_ascii=False))

        if not args.close:
            log("dedupe", f"dry-run: {len(to_close)} duplicates would be closed; pass --close to apply")
            return 0

        failed = 0
        for number, author, keep_number in to_close:
            closer = client_for(author)
            try:
                closer.close_issue(args.github_repo, number, args.label)
                log("dedupe", f"closed #{number} (kept #{keep_number})")
            except httpx.HTTPStatusError as exc:
                failed += 1
                detail = ""
                try:
                    detail = str(exc.response.json().get("message", ""))
                except ValueError:
                    pass
                log(
                    "dedupe",
                    f"close failed #{number} as {author or 'unknown'}: "
                    f"{exc.response.status_code} {detail} (kept #{keep_number})",
                )
            except _TRANSIENT_NETWORK_ERRORS as exc:
                failed += 1
                log(
                    "dedupe",
                    f"close failed #{number} (network, {type(exc).__name__}); "
                    "moving on to next issue",
                )
            if args.request_interval > 0:
                time.sleep(args.request_interval)
        log(
            "dedupe",
            f"done: {len(to_close) - failed}/{len(to_close)} closed, "
            f"{failed} failed (rerun to retry failures)",
        )
        return 0
    finally:
        client.close()
        shared_client.close()
        for cached in member_clients.values():
            cached.close()


if __name__ == "__main__":
    raise SystemExit(main())

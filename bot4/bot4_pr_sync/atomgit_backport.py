#!/usr/bin/env python3
"""One-shot backport: GitCode-hosted MRs -> GitHub PRs (fork branch + cross-fork PR).

Standalone script: talks to the GitCode v5 REST API with httpx and reuses
Bot4's fork client for GitHub-side push/PR creation. Git layer only -- no SDK.

GitCode v5-style API:
    GET /api/v5/repos/{owner}/{repo}/pulls            list MRs
    GET /api/v5/repos/{owner}/{repo}/pulls/{number}   MR detail

Clone (token auth): https://oauth2:{token}@gitcode.com/{owner}/{repo}.git

Usage:
    python -m bot4_pr_sync.atomgit_backport \
        --atomgit-repo mindspore/hyper-parallel \
        --github-upstream mindspore-ai/hyper-parallel \
        --github-fork mindspore-ai-bot/hyper-parallel \
        --dry-run
    python -m bot4_pr_sync.atomgit_backport ... --mr 1361 1373
    python -m bot4_pr_sync.atomgit_backport ... --all-open
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import httpx

from bot4_pr_sync.github_client import GitHubSyncClient
from bot4_pr_sync.github_fork_repo import ensure_github_fork_repo
from shared.logging.console import log

ATOMGIT_API_BASE = "https://api.gitcode.com/api/v5"
ATOMGIT_CLONE_TEMPLATE = "https://oauth2:{token}@gitcode.com/{owner}/{repo}.git"
ATOMGIT_WEB_BASE = "https://gitcode.com"


class AtomGitError(RuntimeError):
    pass


@dataclass
class AtomGitMr:
    number: int
    title: str
    body: str
    head_sha: str
    source_branch: str
    target_branch: str
    web_url: str
    # AtomGit login of the MR author -- matched (lowercase) against the
    # per-member token map so the GitHub PR author is the real contributor.
    author_login: str = ""

    @classmethod
    def from_api(cls, raw: dict, repo_full: str) -> "AtomGitMr":
        head = raw.get("head") or {}
        base = raw.get("base") or {}
        user = raw.get("user") or {}
        login = ""
        if isinstance(user, dict):
            login = str(user.get("login") or user.get("username") or "")
        return cls(
            number=int(raw.get("number") or raw.get("iid") or 0),
            title=str(raw.get("title") or ""),
            body=str(raw.get("body") or ""),
            head_sha=str(head.get("sha") or raw.get("merge_commit_sha") or ""),
            source_branch=str(head.get("ref") or ""),
            target_branch=str(base.get("ref") or ""),
            web_url=str(
                raw.get("html_url")
                or raw.get("web_url")
                or f"{ATOMGIT_WEB_BASE}/{repo_full}/pulls/{raw.get('number') or raw.get('iid')}"
            ),
            author_login=login.strip().lower(),
        )


@dataclass
class BackportOutcome:
    mr: int
    status: str  # created | skipped | error
    github_pr: int = 0
    branch: str = ""
    detail: str = ""


@dataclass
class _GitWorkdir:
    path: Path
    atomgit_url: str
    fork_url: str
    remotes_added: bool = field(default=False)

    def _run(self, args: list[str]) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=self.path,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            stderr = (result.stderr or result.stdout or "").strip()
            raise RuntimeError(f"git {' '.join(args)} failed: {stderr}")
        return (result.stdout or "").strip()

    def ensure(self) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        if (self.path / ".git").exists():
            return
        self._run(["init"])
        self._run(["remote", "add", "atomgit", self.atomgit_url])
        self._run(["remote", "add", "fork", self.fork_url])
        self.remotes_added = True

    def push_mr_head(self, mr: AtomGitMr, branch: str, *, force: bool = True) -> str:
        self.ensure()
        self._run(["fetch", "atomgit", mr.head_sha])
        push_args = ["push", "fork", f"{mr.head_sha}:refs/heads/{branch}"]
        if force:
            push_args.insert(1, "--force")
        self._run(push_args)
        return mr.head_sha


class AtomGitClient:
    def __init__(self, token: str, *, timeout: float = 60.0) -> None:
        self._http = httpx.Client(
            base_url=ATOMGIT_API_BASE,
            timeout=timeout,
            headers={"Authorization": f"Bearer {token}"},
        )

    def close(self) -> None:
        self._http.close()

    def _get(self, path: str, params: Optional[dict] = None) -> object:
        response = self._http.get(path, params=params or {})
        if response.status_code == 404:
            raise AtomGitError(f"404 for {path}")
        response.raise_for_status()
        return response.json()

    def list_open_mrs(self, owner: str, repo: str) -> list[AtomGitMr]:
        mrs: list[AtomGitMr] = []
        page = 1
        while True:
            batch = self._get(
                f"/repos/{owner}/{repo}/pulls",
                params={"state": "open", "per_page": 50, "page": page},
            )
            rows = batch if isinstance(batch, list) else []
            if not rows:
                break
            for raw in rows:
                if isinstance(raw, dict):
                    mrs.append(AtomGitMr.from_api(raw, f"{owner}/{repo}"))
            if len(rows) < 50:
                break
            page += 1
        return mrs

    def get_mr(self, owner: str, repo: str, number: int) -> AtomGitMr:
        raw = self._get(f"/repos/{owner}/{repo}/pulls/{number}")
        if not isinstance(raw, dict):
            raise AtomGitError(f"unexpected MR payload for #{number}")
        return AtomGitMr.from_api(raw, f"{owner}/{repo}")


def _parse_author_token_pairs(raw: str, mapping: dict[str, str]) -> None:
    """Merge "login:token" pairs (space/comma/semicolon separated) into mapping."""
    for chunk in (raw or "").replace(",", " ").replace(";", " ").split():
        login, sep, value = chunk.partition(":")
        if not sep or not login or not value:
            continue
        if value.startswith("file:"):
            try:
                value = Path(value[len("file:"):]).read_text(encoding="utf-8").strip()
            except OSError as exc:
                log("backport", f"author token file read failed {login}: {exc}")
                continue
        if value:
            mapping[login.strip().lower()] = value.strip()


def _parse_author_token_line(line: str, mapping: dict[str, str]) -> bool:
    """Parse one manifest line; True when a mapping entry was produced.

    Falls back to whole-line "login : value" parsing when space-splitting
    yields no valid pair (e.g. ``lisi : ghp_xxx`` with padded colons).
    """
    before = dict(mapping)
    _parse_author_token_pairs(line, mapping)
    if mapping != before:
        return True
    login, sep, value = line.partition(":")
    if not sep or not login.strip() or not value.strip():
        return False
    value = value.strip()
    if value.startswith("file:"):
        try:
            value = Path(value[len("file:"):]).read_text(encoding="utf-8").strip()
        except OSError as exc:
            log("backport", f"author token file read failed {login.strip()}: {exc}")
            return False
    if not value:
        return False
    mapping[login.strip().lower()] = value.strip()
    return True


def _parse_author_token_manifest(path: str) -> dict[str, str]:
    """Parse a multi-line token manifest: one "name:token" per line.

    Blank lines and lines starting with ``#`` are skipped.
    """
    mapping: dict[str, str] = {}
    text = Path(path).read_text(encoding="utf-8")
    for line_no, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not _parse_author_token_line(stripped, mapping):
            log("backport", f"author token manifest line {line_no} ignored: {stripped[:40]}...")
    return mapping


def _parse_author_tokens(raw: str) -> dict[str, str]:
    """Parse 'login:token' pairs, or a whole manifest via a leading 'file:'."""
    raw = (raw or "").strip()
    if not raw:
        return {}
    if raw.startswith("file:"):
        return _parse_author_token_manifest(raw[len("file:"):])
    mapping: dict[str, str] = {}
    _parse_author_token_pairs(raw, mapping)
    return mapping


def _author_create_retryable(exc: httpx.HTTPStatusError) -> bool:
    """True when PR create failed on author identity, not the payload.

    GitHub returns 403 for permission errors and 422 with
    ``must be a collaborator`` when the head repo belongs to a third party
    the author cannot reach -- both are safe to retry as the bot.
    """
    if exc.response.status_code == 403:
        return True
    if exc.response.status_code != 422:
        return False
    text = ""
    try:
        payload = exc.response.json()
        if isinstance(payload, dict):
            text = str(payload.get("errors", ""))
    except ValueError:
        text = ""
    return "must be a collaborator" in (text or str(exc)).lower()


def _backport_one(
    *,
    atomgit: AtomGitClient,
    fork_pat: str,
    github_upstream: str,
    github_fork: str,
    workdir: _GitWorkdir,
    mr: AtomGitMr,
    dry_run: bool,
    author_tokens: dict[str, str] | None = None,
) -> BackportOutcome:
    outcome = BackportOutcome(mr=mr.number, status="error")
    if not mr.head_sha:
        outcome.status = "skipped"
        outcome.detail = "no head sha"
        return outcome
    if dry_run:
        outcome.status = "skipped"
        outcome.detail = (
            f"dry-run: would push {mr.head_sha[:7]} ({mr.source_branch}) "
            f"-> sync/pr-{mr.number}, base={mr.target_branch}"
            + (
                f" as author={mr.author_login}"
                if (author_tokens or {}).get(mr.author_login)
                else ""
            )
        )
        return outcome

    # PR create identity: the MR author's own PAT when mapped (PR author field
    # shows the real contributor); the bot PAT otherwise. Fork pushes always
    # use the bot PAT.
    author_token = (author_tokens or {}).get(mr.author_login, "")
    author_client: GitHubSyncClient | None = (
        GitHubSyncClient(author_token, timeout=60.0) if author_token else None
    )
    client = GitHubSyncClient(fork_pat, timeout=60.0)
    try:
        ensure_github_fork_repo(
            client, upstream_repo=github_upstream, fork_repo=github_fork
        )
        branch = f"sync/pr-{mr.number}"
        workdir.push_mr_head(mr, branch)
        fork_owner, _ = GitHubSyncClient.split_repo(github_fork)
        head = f"{fork_owner}:{branch}"

        existing = client.find_pull_request_by_head(github_upstream, head)
        if existing is not None:
            outcome.status = "skipped"
            outcome.github_pr = existing
            outcome.detail = f"existing open PR #{existing}"
            return outcome

        body = (
            f"{mr.body}\n\n"
            f"<!-- atomgit-backport-meta -->\n"
            f"atomgit_repo: mindspore/hyper-parallel\n"
            f"atomgit_mr: {mr.number}\n"
            f"source_branch: {mr.source_branch}\n"
            f"source_url: {mr.web_url}\n"
            f"<!-- /atomgit-backport-meta -->\n"
        )
        try:
            github_pr = (author_client or client).create_pull_request(
                github_upstream,
                title=mr.title or f"Backport AtomGit MR !{mr.number}",
                body=body,
                head=head,
                base=mr.target_branch,
            )
        except httpx.HTTPStatusError as exc:
            if author_client is not None and _author_create_retryable(exc):
                log(
                    "backport",
                    f"MR !{mr.number}: author token create failed "
                    f"({mr.author_login}); falling back to bot identity",
                )
                github_pr = client.create_pull_request(
                    github_upstream,
                    title=mr.title or f"Backport AtomGit MR !{mr.number}",
                    body=body,
                    head=head,
                    base=mr.target_branch,
                )
            else:
                raise
        outcome.status = "created"
        outcome.github_pr = github_pr
        outcome.branch = branch
        outcome.detail = (
            f"github PR #{github_pr} from {mr.head_sha[:7]}"
            + (f" as author={mr.author_login}" if author_client is not None else "")
        )
        return outcome
    finally:
        client.close()
        if author_client is not None:
            author_client.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--atomgit-repo", required=True, help="e.g. mindspore/hyper-parallel")
    parser.add_argument("--github-upstream", required=True, help="e.g. mindspore-ai/hyper-parallel")
    parser.add_argument("--github-fork", required=True, help="fork repo, e.g. mindspore-ai-bot/hyper-parallel")
    parser.add_argument("--atomgit-token", default="", help="AtomGit token (or env ATOMGIT_TOKEN)")
    parser.add_argument("--github-fork-token", default="", help="GitHub PAT (or env GITHUB_FORK_TOKEN)")
    parser.add_argument(
        "--author-tokens",
        default="",
        help=(
            "Per-member GitHub PATs as 'atomgit_login:token' pairs (comma/space "
            "separated); 'file:' prefix reads a Secret-mounted token file. "
            "Falls back to env BOT4_AUTHOR_GITHUB_TOKENS."
        ),
    )
    parser.add_argument("--mr", type=int, nargs="*", default=[], help="Specific MR numbers")
    parser.add_argument("--all-open", action="store_true", help="Backport all open MRs")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--workdir", default="", help="Git scratch dir (default: tempdir)")
    args = parser.parse_args(argv)

    token = args.atomgit_token or os.getenv("ATOMGIT_TOKEN", "")
    fork_pat = args.github_fork_token or os.getenv("GITHUB_FORK_TOKEN", "")
    if not token:
        print("ATOMGIT_TOKEN is required", file=sys.stderr)
        return 2
    if not fork_pat and not args.dry_run:
        print("GITHUB_FORK_TOKEN is required (unless --dry-run)", file=sys.stderr)
        return 2

    author_tokens = _parse_author_tokens(
        args.author_tokens or os.getenv("BOT4_AUTHOR_GITHUB_TOKENS", "")
    )

    owner, repo = args.atomgit_repo.split("/", 1)
    atomgit = AtomGitClient(token)
    try:
        if args.mr:
            mrs = [atomgit.get_mr(owner, repo, number) for number in sorted(set(args.mr))]
        elif args.all_open:
            mrs = atomgit.list_open_mrs(owner, repo)
        else:
            print("specify --mr numbers or --all-open", file=sys.stderr)
            return 2
    finally:
        atomgit.close()

    print(
        json.dumps(
            {
                "atomgit_repo": args.atomgit_repo,
                "github_upstream": args.github_upstream,
                "github_fork": args.github_fork,
                "mrs": [m.number for m in mrs],
                "dry_run": args.dry_run,
                "workers": args.workers,
            },
            indent=2,
        )
    )

    workroot = Path(args.workdir) if args.workdir else Path(tempfile.mkdtemp(prefix="atomgit-backport-"))
    atomgit_url = ATOMGIT_CLONE_TEMPLATE.format(token=token, owner=owner, repo=repo)
    fork_owner, fork_name = args.github_fork.split("/", 1)
    fork_url = f"https://x-access-token:{fork_pat}@github.com/{fork_owner}/{fork_name}.git"
    workdir = _GitWorkdir(path=workroot, atomgit_url=atomgit_url, fork_url=fork_url)

    outcomes: list[BackportOutcome] = []
    if author_tokens:
        print(
            json.dumps(
                {
                    "author_token_logins": sorted(author_tokens),
                },
                indent=2,
            )
        )
    for mr in mrs:
        outcome = _backport_one(
            atomgit=atomgit,
            fork_pat=fork_pat,
            github_upstream=args.github_upstream,
            github_fork=args.github_fork,
            workdir=workdir,
            mr=mr,
            dry_run=args.dry_run,
            author_tokens=author_tokens,
        )
        outcomes.append(outcome)
        log("backport", f"MR !{outcome.mr}: {outcome.status} {outcome.detail}")

    summary: dict[str, int] = {}
    for item in outcomes:
        summary[item.status] = summary.get(item.status, 0) + 1
    print(
        json.dumps(
            {
                "summary": summary,
                "outcomes": [
                    {
                        "mr": item.mr,
                        "status": item.status,
                        "github_pr": item.github_pr,
                        "branch": item.branch,
                        "detail": item.detail,
                    }
                    for item in sorted(outcomes, key=lambda o: o.mr)
                ],
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 1 if summary.get("error") else 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Git fetch/push mirror sync between GitHub and GitCode."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

from shared.logging.console import log
from shared.retry import PUSH_RETRY_DELAYS, is_transient_git_sync_error
from shared.utils.sha import normalize_sha


class GitSyncError(RuntimeError):
    pass


# Remote URLs already embed the token (x-access-token:{token}@... / oauth2:{token}@...).
# A stale credential helper (e.g. Git Credential Manager on headless Linux) only
# breaks auth with "No credential store has been selected." — disable it per
# invocation. An empty ``-c credential.helper=`` resets all helpers.
_GIT_BASE = ("git", "-c", "credential.helper=")


class GitMirrorSync:
    def __init__(
        self,
        *,
        workdir: Path,
        github_remote_url: str,
        gitcode_remote_url: str,
    ) -> None:
        self._workdir = workdir
        self._github_url = github_remote_url
        self._gitcode_url = gitcode_remote_url

    def _run(self, args: list[str], *, cwd: Path | None = None, retry_push: bool = False) -> str:
        if retry_push:
            return self._run_with_push_retry(args, cwd=cwd)
        return self._run_once(args, cwd=cwd)

    def _run_once(self, args: list[str], *, cwd: Path | None = None) -> str:
        result = subprocess.run(
            [*_GIT_BASE, *args],
            cwd=cwd or self._workdir,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            stderr = (result.stderr or result.stdout or "").strip()
            raise GitSyncError(f"git {' '.join(args)} failed: {stderr}")
        return (result.stdout or "").strip()

    def _run_with_push_retry(self, args: list[str], *, cwd: Path | None = None) -> str:
        last_exc: GitSyncError | None = None
        for attempt, delay in enumerate(PUSH_RETRY_DELAYS, start=1):
            try:
                return self._run_once(args, cwd=cwd)
            except GitSyncError as exc:
                last_exc = exc
                if not is_transient_git_sync_error(str(exc)) or attempt >= len(PUSH_RETRY_DELAYS):
                    raise
                log(
                    "bot1",
                    f"git push transient error (attempt {attempt}/{len(PUSH_RETRY_DELAYS)}): {exc}; "
                    f"retry in {delay:.0f}s",
                )
                time.sleep(delay)
        assert last_exc is not None
        raise last_exc

    def ensure_repo(self) -> None:
        self._workdir.mkdir(parents=True, exist_ok=True)
        if not (self._workdir / ".git").exists():
            self._run(["init"], cwd=self._workdir)
            self._run(["remote", "add", "github", self._github_url])
            self._run(["remote", "add", "gitcode", self._gitcode_url])
        else:
            self._run(["remote", "set-url", "github", self._github_url])
            self._run(["remote", "set-url", "gitcode", self._gitcode_url])

    def _is_shallow(self) -> bool:
        return (self._workdir / ".git" / "shallow").exists()

    def _ensure_not_shallow(self) -> None:
        # GitCode (and most hosts) reject pushes from shallow clones.
        if self._is_shallow():
            self._run(["fetch", "--unshallow", "github"])

    def fetch_pr_head_sha(self, github_pr: int, *, expected_sha: str | None = None) -> str:
        """Fetch ``refs/pull/<pr>/head`` from upstream and return the resolved HEAD SHA."""
        self.ensure_repo()
        self._ensure_not_shallow()
        self._run(["fetch", "github", f"pull/{github_pr}/head"])
        resolved = normalize_sha(self._run(["rev-parse", "FETCH_HEAD"]))
        if expected_sha and normalize_sha(expected_sha) != resolved:
            log(
                "bot1",
                f"pull/{github_pr}/head resolved {resolved[:7]} "
                f"differs from webhook head_sha {normalize_sha(expected_sha)[:7]}; using fetched",
            )
        return resolved

    def push_pr_head_to_mirror_branch(self, branch: str) -> None:
        """Push the last fetched PR head (FETCH_HEAD) to a GitCode mirror branch.

        Push order, per target-hook reality:
        1. plain push — works when the PR head fast-forwards the mirror;
        2. ``--force`` — when the mirror diverged (author rebased/force-pushed
           the GitHub PR). The main ``mindspore/hyper-parallel`` repo denies
           force-pushes via hooks, but the external branch repo
           (``mindspore-ci-bot/...``) allows them, so this rescue path is
           expected to succeed there.
        A plain-push rejection for any other reason (auth, hook policy on the
        main repo) surfaces unchanged.
        """
        self.ensure_repo()
        self._ensure_not_shallow()
        spec = f"FETCH_HEAD:refs/heads/{branch}"
        try:
            self._run(["push", "gitcode", spec], retry_push=True)
        except GitSyncError as exc:
            text = str(exc).lower()
            # Git reports the same stale/diverged remote condition with
            # different stable markers depending on the Git version and
            # transport.  In particular, a remote branch that contains a
            # commit absent locally is commonly reported as ``(fetch first)``
            # rather than ``(non-fast-forward)``.
            needs_force = any(
                marker in text
                for marker in (
                    "non-fast-forward",
                    "fetch first",
                    "force-push",
                    "force pushed",
                )
            )
            if not needs_force:
                raise
            log(
                "bot1",
                f"plain push to gitcode:{branch} rejected because the remote "
                "branch diverged; retrying with --force",
            )
            self._run(["push", "--force", "gitcode", spec], retry_push=True)
        resolved = normalize_sha(self._run(["rev-parse", "FETCH_HEAD"]))
        log("bot1", f"pushed pull head ({resolved[:7]}) -> gitcode:{branch}")

    def sync_pr_head_to_mirror(
        self,
        *,
        github_pr: int,
        branch: str,
        expected_sha: str | None = None,
    ) -> str:
        """Fetch upstream ``pull/<pr>/head`` and push it to the GitCode mirror branch."""
        resolved = self.fetch_pr_head_sha(github_pr, expected_sha=expected_sha)
        self.push_pr_head_to_mirror_branch(branch)
        return resolved

    def delete_mirror_branch(self, branch: str) -> None:
        self.ensure_repo()
        try:
            self._run(["push", "gitcode", f":refs/heads/{branch}"])
            log("bot1", f"deleted gitcode branch {branch}")
        except GitSyncError as exc:
            if "remote ref does not exist" in str(exc).lower():
                log("bot1", f"branch {branch} already absent on gitcode")
                return
            raise

"""Git branch synchronization between GitCode and GitHub."""

from __future__ import annotations

import subprocess
from pathlib import Path

from shared.logging.console import log
from shared.utils.sha import normalize_sha


class GitSyncError(RuntimeError):
    pass


class GitSyncTimeoutError(GitSyncError):
    """Raised when a git subprocess exceeds ``command_timeout_seconds``."""


# Remote URLs already embed the token (oauth2:{token}@...). A stale credential
# helper (e.g. Git Credential Manager on headless Linux) only breaks auth with
# "No credential store has been selected." — disable it per-invocation. An
# empty ``-c credential.helper=`` is the documented way to reset all helpers.
_GIT_BASE = ("git", "-c", "credential.helper=")


class GitCodeToGitHubSync:
    def __init__(
        self,
        *,
        workdir: Path,
        github_remote_url: str,
        gitcode_remote_url: str,
        github_fork_remote_url: str | None = None,
        command_timeout_seconds: float = 600.0,
    ) -> None:
        self._workdir = workdir
        self._github_url = github_remote_url
        self._gitcode_url = gitcode_remote_url
        self._github_fork_url = github_fork_remote_url
        self._command_timeout_seconds = float(command_timeout_seconds)

    def _run(self, args: list[str], *, cwd: Path | None = None) -> str:
        timeout = self._command_timeout_seconds if self._command_timeout_seconds > 0 else None
        try:
            result = subprocess.run(
                [*_GIT_BASE, *args],
                cwd=cwd or self._workdir,
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise GitSyncTimeoutError(
                f"git {' '.join(args)} timed out after {self._command_timeout_seconds}s"
            ) from exc
        if result.returncode != 0:
            stderr = (result.stderr or result.stdout or "").strip()
            raise GitSyncError(f"git {' '.join(args)} failed: {stderr}")
        return (result.stdout or "").strip()

    def _ensure_remote(self, name: str, url: str) -> None:
        timeout = self._command_timeout_seconds if self._command_timeout_seconds > 0 else None
        try:
            result = subprocess.run(
                [*_GIT_BASE, "remote"],
                cwd=self._workdir,
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise GitSyncTimeoutError(
                f"git remote timed out after {self._command_timeout_seconds}s"
            ) from exc
        remotes = {line.strip() for line in (result.stdout or "").splitlines() if line.strip()}
        if name in remotes:
            self._run(["remote", "set-url", name, url])
        else:
            self._run(["remote", "add", name, url])

    def ensure_repo(self) -> None:
        self._workdir.mkdir(parents=True, exist_ok=True)
        if not (self._workdir / ".git").exists():
            self._run(["init"], cwd=self._workdir)
            self._run(["remote", "add", "github", self._github_url])
            self._run(["remote", "add", "gitcode", self._gitcode_url])
            if self._github_fork_url:
                self._run(["remote", "add", "github-fork", self._github_fork_url])
        else:
            self._run(["remote", "set-url", "github", self._github_url])
            self._run(["remote", "set-url", "gitcode", self._gitcode_url])
            if self._github_fork_url:
                self._ensure_remote("github-fork", self._github_fork_url)

    def _is_shallow(self) -> bool:
        return (self._workdir / ".git" / "shallow").exists()

    def _ensure_not_shallow(self) -> None:
        if self._is_shallow():
            self._run(["fetch", "--unshallow", "gitcode"])

    def _preserve_unmerged_github_commits(self, branch: str) -> bool:
        """Merge GitHub-only commits into the GitCode lineage before reset-align.

        Scenario: a PR merged on GitHub (but never on GitCode) puts merge
        commits on ``github/{branch}`` that ``gitcode/{branch}`` never saw.
        A hard reset to the GitCode tip would erase those merges from the
        branch history. To prevent that, if ``github/{branch}`` has commits
        that are NOT reachable from ``gitcode/{branch}``, merge the GitHub
        tip into the GitCode tip (no-ff) so both lineages are preserved,
        then push the preservation merge to BOTH remotes (pushing only to
        GitHub would leave GitCode behind and re-trigger a merge on every
        future sync).

        Returns True when a preservation merge commit was created.
        """
        github_sha = self._run(["rev-parse", f"refs/remotes/github/{branch}"])
        gitcode_sha = self._run(["rev-parse", f"refs/remotes/gitcode/{branch}"])
        if github_sha == gitcode_sha:
            return False
        # Is the GitHub tip already contained in the GitCode lineage?
        # merge-base github gitcode == github tip  -> nothing would be lost.
        merge_base = self._run(["merge-base", github_sha, gitcode_sha])
        if merge_base == github_sha:
            return False
        # GitHub has commits GitCode lacks. Preserve them via a merge commit.
        log(
            "bot0",
            f"preserving GitHub-only commits on {branch}: "
            f"github={github_sha[:7]} not contained in gitcode={gitcode_sha[:7]}; "
            "merging before alignment",
        )
        self._run(["checkout", "-B", branch, gitcode_sha])
        try:
            self._run(
                [
                    "-c",
                    "user.name=bot0-sync",
                    "-c",
                    "user.email=bot0-sync@openjiuwen.local",
                    "merge",
                    "--no-ff",
                    "-m",
                    f"Preserve GitHub-only history before GitCode alignment ({github_sha[:7]})",
                    github_sha,
                ]
            )
        except GitSyncError as exc:
            # Conflicts (both sides touched the same file) cannot be resolved
            # automatically: abort the merge and hard-fail the sync instead of
            # silently erasing the GitHub-only commits.
            try:
                self._run(["merge", "--abort"])
            except GitSyncError:
                # No merge in progress (e.g. the failure was pre-merge, like a
                # missing committer identity) — nothing to abort.
                pass
            raise GitSyncError(
                f"preserve-merge on {branch} conflicted; alignment aborted so no "
                f"GitHub-only commits are lost: {exc}"
            ) from exc
        preserved_sha = normalize_sha(self._run(["rev-parse", "HEAD"]))
        # Push the preservation merge back to GitCode too, so both lineages
        # contain it and future syncs see identical tips (idempotent).
        self._run(["push", "gitcode", f"{preserved_sha}:refs/heads/{branch}", "--force"])
        log(
            "bot0",
            f"preservation merge {preserved_sha[:7]} pushed back to gitcode:{branch}",
        )
        return True

    def sync_branch(self, branch: str, *, force_push: bool) -> str:
        """Fetch ``branch`` from GitCode and push it to GitHub."""
        self.ensure_repo()
        self._ensure_not_shallow()
        self._run(["fetch", "gitcode", branch])
        self._run(["fetch", "github", branch])
        if self._preserve_unmerged_github_commits(branch):
            # HEAD now holds gitcode tip + merged GitHub-only history.
            push_args = ["push", "github", "HEAD:refs/heads/" + branch]
            if force_push:
                push_args.insert(1, "--force")
            self._run(push_args)
            sha = normalize_sha(self._run(["rev-parse", "HEAD"]))
            log("bot0", f"synced gitcode:{branch} + preserved github history -> github:{branch} ({sha[:7]})")
            return sha
        self._run(["checkout", "-B", branch])
        self._run(["reset", "--hard", f"gitcode/{branch}"])
        push_args = ["push", "github", branch]
        if force_push:
            push_args.insert(1, "--force")
        self._run(push_args)
        sha = normalize_sha(self._run(["rev-parse", "HEAD"]))
        log("bot0", f"synced gitcode:{branch} -> github:{branch} ({sha[:7]})")
        return sha

    def sync_github_branch_to_gitcode(
        self,
        source_branch: str,
        *,
        target_branch: str | None = None,
        force_push: bool,
    ) -> str:
        """Mirror a GitHub branch to a GitCode branch without creating commits.

        GitHub is the source of truth for this path.  Resolve the fetched
        GitHub tip and push that exact object id to the requested GitCode branch;
        do not checkout, merge, rebase, or alter either history locally.
        """
        gitcode_branch = target_branch or source_branch
        self.ensure_repo()
        self._ensure_not_shallow()
        self._run(["fetch", "github", f"refs/heads/{source_branch}"])
        sha = normalize_sha(self._run(["rev-parse", "FETCH_HEAD"]))
        self._run(["cat-file", "-e", f"{sha}^{{commit}}"])
        push_args = ["push", "gitcode", f"{sha}:refs/heads/{gitcode_branch}"]
        if force_push:
            push_args.insert(1, "--force")
        self._run(push_args)
        log(
            "bot0",
            f"mirrored github:{source_branch} -> gitcode:{gitcode_branch} "
            f"({sha[:7]}, exact sha)",
        )
        return sha

    def push_gitcode_ref_to_github_branch(
        self,
        *,
        fetch_spec: str,
        commit_sha: str,
        github_branch: str,
        force_push: bool = True,
        push_remote: str = "github",
    ) -> str:
        """Fetch a GitCode ref and push its tip commit to a GitHub branch."""
        self.ensure_repo()
        self._ensure_not_shallow()
        self._run(["fetch", "gitcode", fetch_spec])
        normalized = normalize_sha(commit_sha)
        self._run(["cat-file", "-e", f"{normalized}^{{commit}}"])
        push_args = ["push", push_remote, f"{normalized}:refs/heads/{github_branch}"]
        if force_push:
            push_args.insert(1, "--force")
        self._run(push_args)
        log(
            "bot0",
            f"pushed gitcode:{fetch_spec} ({normalized[:7]}) -> {push_remote}:{github_branch}",
        )
        return normalized

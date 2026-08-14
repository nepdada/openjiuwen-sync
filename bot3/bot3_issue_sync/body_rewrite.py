"""Cross-platform issue/PR link rewrite for Bot3 issue and comment bodies."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from shared.bot0_native_export_registry import (
    lookup_gitcode_pr_by_github as lookup_bot0_gitcode_pr,
)
from shared.bot0_native_export_registry import (
    lookup_github_pr_by_gitcode as lookup_bot0_github_pr,
)
from shared.config.mirror_map import (
    optional_canonicalize_gitcode,
    optional_canonicalize_github,
)
from shared.cross_platform_links import (
    MappedGitcodeIssue,
    MappedGitcodePr,
    MappedGithubIssue,
    MappedGithubPr,
    compose_gitcode_pr_lookups,
    compose_github_pr_lookups,
    prepare_gitcode_to_github_body,
    prepare_github_to_gitcode_body,
)

from .state import StateStore

if TYPE_CHECKING:
    from shared.config.mirror_map import MirrorMap


class _Bot1PrIndex:
    """Read-only view of Bot1 ``bot1-state.json`` active PR↔MR mappings."""

    def __init__(
        self,
        path: Optional[Path],
        *,
        mirror_map: "MirrorMap | None" = None,
    ) -> None:
        self._path = path
        self._mirror_map = mirror_map
        self._lock = threading.Lock()
        self._mtime_ns: Optional[int] = None
        self._by_github: dict[tuple[str, int], MappedGitcodePr] = {}
        self._by_gitcode: dict[tuple[str, int], MappedGithubPr] = {}

    def lookup_by_github(
        self, github_repo: str, number: int
    ) -> Optional[MappedGitcodePr]:
        self._ensure_loaded()
        key = optional_canonicalize_github(self._mirror_map, github_repo)
        return self._by_github.get((key, int(number)))

    def lookup_by_gitcode(
        self, gitcode_repo: str, number: int
    ) -> Optional[MappedGithubPr]:
        self._ensure_loaded()
        key = optional_canonicalize_gitcode(self._mirror_map, gitcode_repo)
        return self._by_gitcode.get((key, int(number)))

    def _ensure_loaded(self) -> None:
        path = self._path
        if path is None:
            return
        try:
            stat = path.stat()
        except OSError:
            with self._lock:
                self._mtime_ns = None
                self._by_github = {}
                self._by_gitcode = {}
            return

        mtime_ns = getattr(stat, "st_mtime_ns", int(stat.st_mtime * 1_000_000_000))
        with self._lock:
            if self._mtime_ns == mtime_ns:
                return
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                self._mtime_ns = mtime_ns
                self._by_github = {}
                self._by_gitcode = {}
                return
            syncs = raw.get("syncs") if isinstance(raw, dict) else None
            by_gh: dict[tuple[str, int], MappedGitcodePr] = {}
            by_gc: dict[tuple[str, int], MappedGithubPr] = {}
            if isinstance(syncs, dict):
                for item in syncs.values():
                    if not isinstance(item, dict):
                        continue
                    if str(item.get("status") or "active") != "active":
                        continue
                    gh_repo = str(item.get("github_repo") or "").strip()
                    owner = str(item.get("gitcode_owner") or "").strip()
                    repo = str(item.get("gitcode_repo") or "").strip()
                    try:
                        gh_pr = int(item.get("github_pr") or 0)
                        gc_pr = int(item.get("gitcode_pr_number") or 0)
                    except (TypeError, ValueError):
                        continue
                    if not gh_repo or gh_pr <= 0 or not owner or not repo or gc_pr <= 0:
                        continue
                    gh_repo = optional_canonicalize_github(self._mirror_map, gh_repo)
                    gc_full = optional_canonicalize_gitcode(
                        self._mirror_map, f"{owner}/{repo}"
                    )
                    gc_owner, _, gc_name = gc_full.partition("/")
                    if not gc_owner or not gc_name:
                        gc_owner, gc_name = owner, repo
                    by_gh[(gh_repo, gh_pr)] = MappedGitcodePr(
                        gitcode_owner=gc_owner,
                        gitcode_repo=gc_name,
                        gitcode_pr_number=gc_pr,
                    )
                    by_gc[(gc_full, gc_pr)] = MappedGithubPr(
                        github_repo=gh_repo,
                        github_pr=gh_pr,
                    )
            self._by_github = by_gh
            self._by_gitcode = by_gc
            self._mtime_ns = mtime_ns


class _Bot4PrIndex:
    """Read-only view of Bot4 ``bot4-pr-state.json`` GitCode↔GitHub PR mappings."""

    def __init__(
        self,
        path: Optional[Path],
        *,
        mirror_map: "MirrorMap | None" = None,
    ) -> None:
        self._path = path
        self._mirror_map = mirror_map
        self._lock = threading.Lock()
        self._mtime_ns: Optional[int] = None
        self._by_gitcode: dict[tuple[str, int], MappedGithubPr] = {}
        self._by_github: dict[tuple[str, int], MappedGitcodePr] = {}

    def lookup_by_gitcode(
        self, gitcode_repo: str, number: int
    ) -> Optional[MappedGithubPr]:
        self._ensure_loaded()
        key = optional_canonicalize_gitcode(self._mirror_map, gitcode_repo)
        return self._by_gitcode.get((key, int(number)))

    def lookup_by_github(
        self, github_repo: str, number: int
    ) -> Optional[MappedGitcodePr]:
        self._ensure_loaded()
        key = optional_canonicalize_github(self._mirror_map, github_repo)
        return self._by_github.get((key, int(number)))

    def _ensure_loaded(self) -> None:
        path = self._path
        if path is None:
            return
        try:
            stat = path.stat()
        except OSError:
            with self._lock:
                self._mtime_ns = None
                self._by_gitcode = {}
                self._by_github = {}
            return

        mtime_ns = getattr(stat, "st_mtime_ns", int(stat.st_mtime * 1_000_000_000))
        with self._lock:
            if self._mtime_ns == mtime_ns:
                return
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                self._mtime_ns = mtime_ns
                self._by_gitcode = {}
                self._by_github = {}
                return
            mappings = raw.get("mappings") if isinstance(raw, dict) else None
            by_gc: dict[tuple[str, int], MappedGithubPr] = {}
            by_gh: dict[tuple[str, int], MappedGitcodePr] = {}
            if isinstance(mappings, dict):
                for item in mappings.values():
                    if not isinstance(item, dict):
                        continue
                    gc_repo = str(item.get("gitcode_repo") or "").strip()
                    gh_repo = str(item.get("github_repo") or "").strip()
                    try:
                        gc_mr = int(item.get("gitcode_mr") or 0)
                        gh_pr = int(item.get("github_pr") or 0)
                    except (TypeError, ValueError):
                        continue
                    if not gc_repo or gc_mr <= 0 or not gh_repo or gh_pr <= 0:
                        continue
                    if "/" not in gc_repo:
                        continue
                    owner, repo = gc_repo.split("/", 1)
                    owner, repo = owner.strip(), repo.strip()
                    if not owner or not repo:
                        continue
                    gc_repo = optional_canonicalize_gitcode(self._mirror_map, gc_repo)
                    gh_repo = optional_canonicalize_github(self._mirror_map, gh_repo)
                    owner, _, repo = gc_repo.partition("/")
                    by_gc[(gc_repo, gc_mr)] = MappedGithubPr(
                        github_repo=gh_repo,
                        github_pr=gh_pr,
                    )
                    by_gh[(gh_repo, gh_pr)] = MappedGitcodePr(
                        gitcode_owner=owner,
                        gitcode_repo=repo,
                        gitcode_pr_number=gc_mr,
                    )
            self._by_gitcode = by_gc
            self._by_github = by_gh
            self._mtime_ns = mtime_ns


class BodyRewriter:
    """Rewrite issue/PR refs using live Bot3 state and optional Bot1/Bot4/Bot0 PR indexes."""

    def __init__(
        self,
        state: StateStore,
        *,
        bot1_state_file: Optional[Path] = None,
        bot4_state_file: Optional[Path] = None,
        bot0_state_file: Optional[Path] = None,
    ) -> None:
        self._state = state
        mm = state.mirror_map
        self._bot1 = _Bot1PrIndex(bot1_state_file, mirror_map=mm)
        self._bot4 = _Bot4PrIndex(bot4_state_file, mirror_map=mm)
        self._bot0_state_file = bot0_state_file

    def gitcode_to_github(self, body: str, *, github_repo: str) -> str:
        """Normalize-ready GitCode user body → GitHub user body (no meta)."""
        return prepare_gitcode_to_github_body(
            body or "",
            github_repo=github_repo,
            lookup=self._issue_lookup_gitcode,
            pr_lookup=compose_gitcode_pr_lookups(
                self._bot4.lookup_by_gitcode,
                self._bot1.lookup_by_gitcode,
                self._bot0_lookup_gitcode,
            ),
        )

    def github_to_gitcode(self, body: str, *, github_repo: str) -> str:
        """Normalize-ready GitHub user body → GitCode user body (no meta)."""
        return prepare_github_to_gitcode_body(
            body or "",
            github_repo=github_repo,
            lookup=self._issue_lookup_github,
            pr_lookup=compose_github_pr_lookups(
                self._bot1.lookup_by_github,
                self._bot4.lookup_by_github,
                self._bot0_lookup_github,
            ),
        )

    def _issue_lookup_gitcode(
        self, gitcode_repo: str, number: int
    ) -> Optional[MappedGithubIssue]:
        mapping = self._state.get_issue(gitcode_repo, number)
        if mapping is None or not mapping.github_repo or mapping.github_issue_number <= 0:
            return None
        return MappedGithubIssue(
            github_repo=mapping.github_repo,
            github_issue_number=int(mapping.github_issue_number),
        )

    def _issue_lookup_github(
        self, github_repo: str, number: int
    ) -> Optional[MappedGitcodeIssue]:
        mapping = self._state.get_issue_by_github(github_repo, number)
        if (
            mapping is None
            or not mapping.gitcode_repo
            or mapping.gitcode_issue_number <= 0
        ):
            return None
        return MappedGitcodeIssue(
            gitcode_repo=mapping.gitcode_repo,
            gitcode_issue_number=int(mapping.gitcode_issue_number),
        )

    def _bot0_lookup_gitcode(
        self, gitcode_repo: str, number: int
    ) -> Optional[MappedGithubPr]:
        if self._bot0_state_file is None:
            return None
        mapped = lookup_bot0_github_pr(
            self._bot0_state_file,
            gitcode_repo=gitcode_repo,
            gitcode_mr=number,
            log_tag="bot3",
            mirror_map=self._state.mirror_map,
        )
        if mapped is None:
            return None
        return MappedGithubPr(
            github_repo=optional_canonicalize_github(
                self._state.mirror_map, mapped.github_repo
            ),
            github_pr=mapped.github_pr,
        )

    def _bot0_lookup_github(
        self, github_repo: str, number: int
    ) -> Optional[MappedGitcodePr]:
        if self._bot0_state_file is None:
            return None
        mapped = lookup_bot0_gitcode_pr(
            self._bot0_state_file,
            github_repo=github_repo,
            github_pr=number,
            log_tag="bot3",
            mirror_map=self._state.mirror_map,
        )
        if mapped is None:
            return None
        owner, _, repo = mapped.gitcode_repo.partition("/")
        owner, repo = owner.strip(), repo.strip()
        if not owner or not repo:
            return None
        gc_full = optional_canonicalize_gitcode(
            self._state.mirror_map, f"{owner}/{repo}"
        )
        gc_owner, _, gc_name = gc_full.partition("/")
        if not gc_owner or not gc_name:
            gc_owner, gc_name = owner, repo
        return MappedGitcodePr(
            gitcode_owner=gc_owner,
            gitcode_repo=gc_name,
            gitcode_pr_number=mapped.gitcode_mr,
        )

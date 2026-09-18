"""Scan GitCode mirror repo for CI signals in PR comments and labels."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Iterator, Optional

from gitcode_api import GitCode

from bot2_ci_writeback.bot1_registry import load_bot1_last_head_sha, load_gitcode_pr_numbers
from bot2_ci_writeback import bot4_registry
from bot2_ci_writeback.metadata import (
    META_START,
    canonicalize_meta_github_repo,
    latest_meta_comment_sha,
    mirror_metadata_from_bot4,
    parse_mirror_body,
    resolve_mirror_metadata,
)
from shared.bot4_pr_sync import BOT4_META_START
from bot2_ci_writeback.models.ci_state import (
    CIResult,
    CIStatus,
    MirrorPRSnapshot,
    infer_status_from_comment,
    resolve_ci_status,
)
from bot2_ci_writeback.scanner.ci_comment import (
    SYNC_MODE_ALLOWLIST,
    SYNC_MODE_DENYLIST,
    GitCodeComment,
    find_unsynced_comments,
    is_ci_result_comment,
    is_openlibing_ci_author,
    should_sync_comment,
)
from bot2_ci_writeback.scanner.review_comment import is_review_comment_target
from shared.gitcode_comments.loader import list_merge_request_comments
from bot2_ci_writeback.scanner.mirror_filter import (
    has_ci_signal,
    is_bot1_mirror_branch,
    is_probable_bot1_mirror,
    is_syncable_pr_body,
    labels_from_pull,
    pull_body,
    pull_number,
    pull_source_branch,
    pull_title,
)
from shared.config.mirror_map import MirrorMap, MirrorTarget
from shared.logging.console import log

GitHubPROpenChecker = Callable[[str, int], bool]
TrackedPRNumbers = Callable[[str, str, bool], list[int]]
InactiveSkipChecker = Callable[[str], bool]
InactiveSkipMarker = Callable[[str, str], None]


class GitCodeScanner:
    def __init__(
        self,
        client: GitCode,
        target: MirrorTarget,
        *,
        bot1_state_file: Optional[Path] = None,
        bot4_state_file: Optional[Path] = None,
        list_tracked_pr_numbers: Optional[TrackedPRNumbers] = None,
        branch_client: Optional[GitCode] = None,
        comment_sync_mode: str = SYNC_MODE_ALLOWLIST,
        max_comments_per_pr: int = 0,
        is_inactive_skip: Optional[InactiveSkipChecker] = None,
        mark_inactive_skip: Optional[InactiveSkipMarker] = None,
        mirror_map: Optional[MirrorMap] = None,
    ) -> None:
        self._client = client
        self._target = target
        self._bot1_state_file = bot1_state_file
        self._bot4_state_file = bot4_state_file
        self._list_tracked_pr_numbers = list_tracked_pr_numbers
        self._branch_client = branch_client
        self._comment_sync_mode = comment_sync_mode
        self._max_comments_per_pr = max(0, int(max_comments_per_pr))
        self._is_inactive_skip = is_inactive_skip
        self._mark_inactive_skip = mark_inactive_skip
        self._mirror_map = mirror_map

    def list_active_mirror_prs(
        self,
        *,
        github_pr_open: GitHubPROpenChecker,
        synced_comment_ids: Callable[[str, str, int], set[str]],
    ) -> list[MirrorPRSnapshot]:
        """Return open Bot 1 mirror PRs with CI signals and an open GitHub PR."""
        snapshots: list[MirrorPRSnapshot] = []
        for pr_number in self._active_scan_pr_numbers():
            snapshot = self._scan_pr_by_number(
                pr_number,
                github_pr_open=github_pr_open,
                synced_comment_ids=synced_comment_ids,
                require_ci_signal=True,
            )
            if snapshot is None or not snapshot.is_active:
                continue
            snapshots.append(snapshot)
        if snapshots:
            log(
                "bot2",
                f"{self._target.gitcode_owner}/{self._target.gitcode_repo}: "
                f"{len(snapshots)} active bot1 mirror PR(s) with CI signals",
            )
        return snapshots

    def list_cleanup_candidates(
        self,
        *,
        github_pr_open: GitHubPROpenChecker,
        is_cleaned_up: Callable[[str, str, int], bool],
    ) -> list[MirrorPRSnapshot]:
        """Return tracked Bot 1 mirror PRs eligible for deferred cleanup."""
        candidates: list[MirrorPRSnapshot] = []
        for pr_number in self._cleanup_scan_pr_numbers(is_cleaned_up):
            snapshot = self._scan_pr_by_number(
                pr_number,
                github_pr_open=github_pr_open,
                synced_comment_ids=lambda _o, _r, _n: set(),
                require_ci_signal=False,
                for_cleanup=True,
            )
            if snapshot is None:
                continue
            if is_cleaned_up(snapshot.gitcode_owner, snapshot.gitcode_repo, snapshot.gitcode_pr_number):
                continue
            if snapshot.is_merged or not snapshot.github_pr_open:
                candidates.append(snapshot)
        return candidates

    def list_mirror_prs(self) -> list[MirrorPRSnapshot]:
        snapshots: list[MirrorPRSnapshot] = []
        for pr_number in self._active_scan_pr_numbers():
            snapshot = self._scan_pr_by_number(
                pr_number,
                github_pr_open=lambda _repo, _pr: True,
                synced_comment_ids=lambda _o, _r, _n: set(),
                require_ci_signal=False,
            )
            if snapshot is not None:
                snapshots.append(snapshot)
        return snapshots

    def scan_pr(self, pr_number: int) -> Optional[MirrorPRSnapshot]:
        return self._scan_pr_by_number(
            pr_number,
            github_pr_open=lambda _repo, _pr: True,
            synced_comment_ids=lambda _o, _r, _n: set(),
            require_ci_signal=False,
        )

    def scan_pr_for_probe(
        self,
        pr_number: int,
        *,
        synced_comment_ids: set[str] | None = None,
        github_pr_open: GitHubPROpenChecker | None = None,
    ) -> Optional[MirrorPRSnapshot]:
        """Load one mirror MR for manual probe/sync (open or closed, no ci-* gate)."""
        synced = synced_comment_ids or set()
        checker = github_pr_open or (lambda _repo, _pr: True)
        return self._scan_pr_by_number(
            pr_number,
            github_pr_open=checker,
            synced_comment_ids=lambda _o, _r, _n: synced,
            require_ci_signal=False,
        )

    def _active_scan_pr_numbers(self) -> list[int]:
        numbers = set(self._bot1_pr_numbers(active_only=True))
        numbers.update(self._bot4_pr_numbers())
        if self._list_tracked_pr_numbers is not None:
            numbers.update(
                self._list_tracked_pr_numbers(
                    self._target.gitcode_owner,
                    self._target.gitcode_repo,
                    False,
                )
            )
        if self._is_inactive_skip is not None and numbers:
            kept: set[int] = set()
            skipped = 0
            for number in numbers:
                key = (
                    f"{self._target.gitcode_owner}/{self._target.gitcode_repo}#{number}"
                )
                if self._is_inactive_skip(key):
                    skipped += 1
                    continue
                kept.add(number)
            if skipped:
                log(
                    "bot2",
                    f"{self._target.gitcode_owner}/{self._target.gitcode_repo}: "
                    f"skipped {skipped} inactive (merged/closed) PR(s) from cache",
                )
            numbers = kept
        if numbers:
            return sorted(numbers)
        # When Bot1 and/or Bot4 state paths are configured, stay registry-only
        # (do not fall back to listing every open MR).
        if self._bot1_state_file is not None or self._bot4_state_file is not None:
            self._log_tracked_scan_empty()
            return []
        return self._discover_open_mirror_pr_numbers()

    def _log_tracked_scan_empty(self) -> None:
        owner_repo = f"{self._target.gitcode_owner}/{self._target.gitcode_repo}"
        bot1 = self._bot1_state_file
        bot4 = self._bot4_state_file
        if bot1 is not None and not bot1.is_file():
            log(
                "bot2",
                f"{owner_repo}: BOT1_STATE_FILE={bot1} not found in pod — "
                f"mount bot1-data PVC at /data/bot1 (read-only)",
            )
        if bot4 is not None and not bot4.is_file():
            log(
                "bot2",
                f"{owner_repo}: BOT4_STATE_FILE={bot4} not found in pod — "
                f"mount bot4-data PVC at /data/bot4 (read-only)",
            )
        if (bot1 is None or bot1.is_file()) and (bot4 is None or bot4.is_file()):
            log(
                "bot2",
                f"{owner_repo}: no active bot1/bot4 mirror PRs in registry "
                f"and none tracked in bot2 state",
            )

    def _cleanup_scan_pr_numbers(
        self,
        is_cleaned_up: Callable[[str, str, int], bool],
    ) -> list[int]:
        numbers = set(self._bot1_pr_numbers(active_only=False))
        numbers.update(self._bot4_pr_numbers())
        if self._list_tracked_pr_numbers is not None:
            numbers.update(
                self._list_tracked_pr_numbers(
                    self._target.gitcode_owner,
                    self._target.gitcode_repo,
                    True,
                )
            )
        return sorted(
            n
            for n in numbers
            if not is_cleaned_up(self._target.gitcode_owner, self._target.gitcode_repo, n)
        )

    def list_tracked_open_pr_numbers(self) -> list[int]:
        """Return Bot 1 active GitCode PR numbers for this mirror repo."""
        return self._bot1_pr_numbers(active_only=True)

    def list_cla_flip_pr_numbers(self) -> list[int]:
        """PR numbers for CLA no→yes flip during full reconcile.

        Bot1 active mirrors plus Bot4 mappings flagged ``backport_pr`` (title had
        「回合」 when last synced). Comment webhooks still flip via targeted
        path without needing this list.
        """
        numbers = set(self._bot1_pr_numbers(active_only=True))
        if self._bot4_state_file is not None:
            numbers.update(
                bot4_registry.load_gitcode_pr_numbers(
                    self._bot4_state_file,
                    self._target,
                    backport_only=True,
                    active_only=True,
                    quiet=True,
                    mirror_map=self._mirror_map,
                )
            )
        return sorted(numbers)

    def _bot1_pr_numbers(self, *, active_only: bool) -> list[int]:
        if self._bot1_state_file is None:
            return []
        return load_gitcode_pr_numbers(
            self._bot1_state_file,
            self._target,
            active_only=active_only,
            quiet=not active_only,
            mirror_map=self._mirror_map,
        )

    def _bot4_pr_numbers(self) -> list[int]:
        if self._bot4_state_file is None:
            return []
        return bot4_registry.load_gitcode_pr_numbers(
            self._bot4_state_file,
            self._target,
            mirror_map=self._mirror_map,
        )

    def _bot1_last_head_sha(self, gitcode_pr_number: int) -> Optional[str]:
        if self._bot1_state_file is None:
            return None
        return load_bot1_last_head_sha(
            self._bot1_state_file,
            self._target,
            gitcode_pr_number,
            mirror_map=self._mirror_map,
        )

    def _branch_tip_sha(self, branch_name: str) -> str:
        if not branch_name or self._branch_client is None:
            return ""
        # External bot1 branch forks only host github-pr-* mirrors. Looking up
        # Bot4/human branches (fix/..., feature/...) there just 404s.
        if self._target.uses_external_branch_repo and not is_bot1_mirror_branch(
            branch_name
        ):
            return ""
        try:
            detail = self._branch_client.branches.get(
                branch=branch_name,
                owner=self._target.branch_repo_owner,
                repo=self._target.branch_repo_name,
            )
        except Exception as exc:
            log(
                "bot2",
                f"branch tip lookup failed {self._target.branch_full_name}:{branch_name}: {exc}",
            )
            return ""
        commit = getattr(detail, "commit", None)
        if commit is None:
            return ""
        if isinstance(commit, dict):
            return str(commit.get("sha") or commit.get("id") or "").strip()
        return str(getattr(commit, "sha", None) or getattr(commit, "id", None) or "").strip()

    def _latest_meta_comment_sha(self, pr_number: int) -> Optional[str]:
        # Prefer pulls comments — mirror MRs are often not Issues on GitCode.
        try:
            path = self._client._repo_path(  # noqa: SLF001
                "pulls",
                pr_number,
                "comments",
                owner=self._target.gitcode_owner,
                repo=self._target.gitcode_repo,
            )
            raw_comments = self._client.request(
                "GET",
                path,
                params={"per_page": 100, "comment_type": "pr_comment"},
            )
        except Exception as exc:
            log("bot2", f"gitcode PR #{pr_number} meta comment scan failed: {exc}")
            return None
        return latest_meta_comment_sha(raw_comments if isinstance(raw_comments, list) else [])

    def _discover_open_mirror_pr_numbers(self) -> list[int]:
        """Fallback when Bot 1 state is unavailable: page open PRs, keep Bot 1 mirrors only."""
        numbers: list[int] = []
        scanned = 0
        matched = 0
        for pull in self._iter_pull_pages(state="open"):
            scanned += 1
            if not is_probable_bot1_mirror(pull):
                continue
            number = pull_number(pull)
            if number is None:
                continue
            body = pull_body(pull)
            if META_START not in body and BOT4_META_START not in body:
                pull = self._client.pulls.get(
                    number=number,
                    owner=self._target.gitcode_owner,
                    repo=self._target.gitcode_repo,
                )
                body = pull_body(pull)
            if not is_syncable_pr_body(body):
                continue
            matched += 1
            numbers.append(number)
        log(
            "bot2",
            f"{self._target.gitcode_owner}/{self._target.gitcode_repo}: "
            f"discovered {matched} syncable PR(s) from {scanned} open PR(s) "
            f"(fallback open scan — set BOT1_STATE_FILE / BOT4_STATE_FILE "
            f"and mount bot1-data / bot4-data PVC)",
        )
        return sorted(set(numbers))

    def _iter_pull_pages(self, *, state: str) -> Iterator[object]:
        page = 1
        while True:
            pulls = self._client.pulls.list(
                owner=self._target.gitcode_owner,
                repo=self._target.gitcode_repo,
                state=state,
                page=page,
                per_page=100,
            )
            if not isinstance(pulls, list) or not pulls:
                break
            for pull in pulls:
                yield pull
            if len(pulls) < 100:
                break
            page += 1

    def _scan_pr_by_number(
        self,
        pr_number: int,
        *,
        github_pr_open: GitHubPROpenChecker,
        synced_comment_ids: Callable[[str, str, int], set[str]],
        require_ci_signal: bool,
        for_cleanup: bool = False,
    ) -> Optional[MirrorPRSnapshot]:
        if (
            require_ci_signal
            and not for_cleanup
            and self._is_inactive_skip is not None
        ):
            key = f"{self._target.gitcode_owner}/{self._target.gitcode_repo}#{pr_number}"
            if self._is_inactive_skip(key):
                return None
        try:
            pull = self._client.pulls.get(
                number=pr_number,
                owner=self._target.gitcode_owner,
                repo=self._target.gitcode_repo,
            )
        except Exception as exc:
            log(
                "bot2",
                f"gitcode PR #{pr_number} pulls.get failed: {exc}",
            )
            return None
        return self._scan_pull(
            pull,
            github_pr_open=github_pr_open,
            synced_comment_ids=synced_comment_ids,
            require_ci_signal=require_ci_signal,
            for_cleanup=for_cleanup,
        )

    def _remember_inactive(self, pr_number: int, reason: str) -> None:
        if self._mark_inactive_skip is None:
            return
        key = f"{self._target.gitcode_owner}/{self._target.gitcode_repo}#{pr_number}"
        try:
            self._mark_inactive_skip(key, reason)
        except Exception as exc:  # noqa: BLE001
            log("bot2", f"inactive skip cache write failed {key}: {exc}")
        else:
            log(
                "bot2",
                f"gitcode PR #{pr_number}: cached inactive skip reason={reason}",
            )

    def _scan_pull(
        self,
        pull: object,
        *,
        github_pr_open: GitHubPROpenChecker,
        synced_comment_ids: Callable[[str, str, int], set[str]],
        require_ci_signal: bool,
        for_cleanup: bool = False,
    ) -> Optional[MirrorPRSnapshot]:
        body = pull_body(pull)
        if not is_syncable_pr_body(body):
            return None

        meta = parse_mirror_body(body)
        if meta is None:
            meta = mirror_metadata_from_bot4(body, pull=pull)
        if meta is None:
            return None
        meta = canonicalize_meta_github_repo(meta, self._mirror_map)

        number = pull_number(pull)
        if number is None:
            return None

        title = pull_title(pull)
        branch = pull_source_branch(pull)
        gitcode_state = _pull_state(pull)

        # Active reconcile: terminal GitCode states are cached and skipped before
        # expensive branch-tip / comment fan-out.
        if require_ci_signal and not for_cleanup and not _is_gitcode_open(gitcode_state):
            self._remember_inactive(int(number), gitcode_state or "closed")
            return None

        # Cleanup only needs identity + open/merged flags; skip tip lookup so
        # already-deleted github-pr-* branches don't spam 404 every reconcile.
        meta_comment_sha = (
            None if for_cleanup else self._latest_meta_comment_sha(int(number))
        )
        meta = resolve_mirror_metadata(
            meta,
            pull=pull,
            bot1_last_head_sha=(
                None if for_cleanup else self._bot1_last_head_sha(int(number))
            ),
            branch_tip_sha="" if for_cleanup else self._branch_tip_sha(branch),
            meta_comment_sha=meta_comment_sha,
            gitcode_pr_number=int(number),
        )

        github_open = github_pr_open(meta.github_repo, meta.github_pr)
        if require_ci_signal and not github_open:
            self._remember_inactive(int(number), "github_closed")
            return None

        if for_cleanup:
            return MirrorPRSnapshot(
                gitcode_owner=self._target.gitcode_owner,
                gitcode_repo=self._target.gitcode_repo,
                gitcode_pr_number=int(number),
                source_branch=branch,
                title=title,
                body=body,
                metadata=meta,
                gitcode_state=gitcode_state,
                github_pr_open=github_open,
                labels=labels_from_pull(pull),
                comments=[],
                ci_results=[],
                ci_result=None,
            )

        labels = self._list_labels(int(number), pull=pull, fetch_remote=True)

        if require_ci_signal and not has_ci_signal(labels):
            return None

        comments: list[GitCodeComment] = []
        if has_ci_signal(labels) or not require_ci_signal:
            comments = self._list_comments(int(number))

        synced = synced_comment_ids(
            self._target.gitcode_owner,
            self._target.gitcode_repo,
            int(number),
        )
        ci_results = self._collect_ci_results(
            pr_number=int(number),
            labels=labels,
            comments=comments,
            synced_ids=synced,
        )

        latest = ci_results[-1] if ci_results else None
        return MirrorPRSnapshot(
            gitcode_owner=self._target.gitcode_owner,
            gitcode_repo=self._target.gitcode_repo,
            gitcode_pr_number=int(number),
            source_branch=branch,
            title=title,
            body=body,
            metadata=meta,
            gitcode_state=gitcode_state,
            github_pr_open=github_open,
            labels=labels,
            comments=[item.body for item in comments],
            ci_results=ci_results,
            ci_result=latest,
        )

    def _list_labels(self, pr_number: int, *, pull: object | None = None, fetch_remote: bool = True) -> list[str]:
        """Return PR labels, preferring ``pulls.list_labels`` when requested.

        ``pulls.get`` often embeds a stale or partial label list (e.g. still
        showing ``ci-successful`` after CI flipped to ``ci-running``). When
        ``fetch_remote`` is true we treat the dedicated labels API as source of
        truth and only fall back to the pull embed if that call fails/empty.
        """
        names: list[str] = []
        seen: set[str] = set()

        def add_raw(raw: object | None) -> None:
            if not raw or not isinstance(raw, list):
                return
            for item in raw:
                name = self._label_name(item)
                if name and name not in seen:
                    seen.add(name)
                    names.append(name)

        if fetch_remote:
            try:
                pull_labels = self._client.pulls.list_labels(
                    number=pr_number,
                    owner=self._target.gitcode_owner,
                    repo=self._target.gitcode_repo,
                )
                add_raw(pull_labels)
            except Exception as exc:
                log("bot2", f"gitcode PR #{pr_number} pulls.list_labels failed: {exc}")

        if not names and pull is not None:
            add_raw(labels_from_pull(pull))
            add_raw(getattr(pull, "labels", None))

        if names:
            log("bot2", f"gitcode PR #{pr_number} labels: {names}")
        return names

    @staticmethod
    def _label_name(item: object) -> str:
        if isinstance(item, str):
            return item.strip()
        if isinstance(item, dict):
            return str(item.get("name") or "").strip()
        name = getattr(item, "name", None)
        if name:
            return str(name).strip()
        title = getattr(item, "title", None)
        return str(title or "").strip()

    def _list_comments(self, pr_number: int) -> list[GitCodeComment]:
        comments = list_merge_request_comments(
            self._client,
            owner=self._target.gitcode_owner,
            repo=self._target.gitcode_repo,
            mr_number=pr_number,
            # Mirror MRs are not GitCode Issues; skip that surface to avoid
            # burning the 50 req/min quota on guaranteed 404s.
            include_issue_comments=False,
            max_comments=self._max_comments_per_pr or None,
        )
        if comments:
            ci_matches = sum(
                1 for item in comments if should_sync_comment(item, mode=self._comment_sync_mode)
            )
            reply_matches = sum(1 for item in comments if item.parent_comment_id)
            limit_note = (
                f", capped_to_newest={self._max_comments_per_pr}"
                if self._max_comments_per_pr > 0
                else ""
            )
            log(
                "bot2",
                f"gitcode PR #{pr_number}: {len(comments)} unique comment(s), "
                f"{ci_matches} syncable CI comment(s), {reply_matches} threaded reply note(s)"
                f"{limit_note}",
            )
        return comments

    def _collect_ci_results(
        self,
        *,
        pr_number: int,
        labels: list[str],
        comments: list[GitCodeComment],
        synced_ids: set[str],
    ) -> list[CIResult]:
        unsynced = find_unsynced_comments(comments, synced_ids, mode=self._comment_sync_mode)
        if not unsynced and comments:
            syncable = sum(
                1 for item in comments if should_sync_comment(item, mode=self._comment_sync_mode)
            )
            if syncable:
                log(
                    "bot2",
                    f"gitcode PR #{pr_number}: {syncable} syncable CI comment(s) already synced",
                )
            return []

        results: list[CIResult] = []
        for ci_comment in unsynced:
            result = self._comment_to_ci_result(pr_number=pr_number, labels=labels, comment=ci_comment)
            if result is not None:
                results.append(result)
        return results

    def _comment_to_ci_result(
        self,
        *,
        pr_number: int,
        labels: list[str],
        comment: GitCodeComment,
    ) -> Optional[CIResult]:
        openlibing = is_openlibing_ci_author(comment.author)

        if self._comment_sync_mode == SYNC_MODE_DENYLIST:
            # Blacklist mode: mirror any non-noise comment. Only attach CI
            # status/labels when the comment itself is CI output — never tag a
            # human comment just because the MR carries a ci-* label.
            inferred = infer_status_from_comment(comment.body)
            is_ci = inferred is not None or is_ci_result_comment(comment.body)
            if is_ci:
                status = resolve_ci_status(labels=labels)
                if inferred is not None and inferred.is_terminal:
                    if status in {CIStatus.UNKNOWN, CIStatus.RUNNING}:
                        status = inferred
                elif status == CIStatus.UNKNOWN and inferred is not None:
                    status = inferred
                result_labels = _terminal_labels(labels)
            else:
                status = CIStatus.UNKNOWN
                result_labels = ()
            log(
                "bot2",
                f"gitcode PR #{pr_number}: queued comment id={comment.comment_id} "
                f"source={comment.source} author={comment.author or '-'} "
                f"status={status.value} ci={is_ci} (denylist)",
            )
            return CIResult(
                status=status,
                comment_body=comment.body,
                labels=result_labels,
                gitcode_comment_id=comment.comment_id,
                parent_gitcode_comment_id=comment.parent_comment_id or None,
                file_path=comment.file_path,
                line=comment.line,
                start_line=comment.start_line,
                commit_sha=comment.commit_sha,
                review_side=comment.review_side,
                has_suggestion=comment.has_suggestion,
                use_review_comment=is_review_comment_target(comment),
                note_type=comment.note_type,
                source=comment.source,
                author=comment.author,
                author_id=comment.author_id,
                created_at=comment.created_at,
                is_openlibing_ci=openlibing,
                force_sync=True,
            )

        status = resolve_ci_status(labels=labels)
        inferred = infer_status_from_comment(comment.body)
        # CodeArts often posts the FAILED/SUCCESS HTML before (or while) labels
        # finish flipping. A stale ``ci-running`` embed must not beat the comment.
        if inferred is not None and inferred.is_terminal:
            if status in {CIStatus.UNKNOWN, CIStatus.RUNNING}:
                log(
                    "bot2",
                    f"gitcode PR #{pr_number}: inferred status={inferred.value} "
                    f"from CI comment (labels were {status.value})",
                )
                status = inferred
        elif status == CIStatus.UNKNOWN and inferred is not None:
            log(
                "bot2",
                f"gitcode PR #{pr_number}: inferred status={inferred.value} from CI comment",
            )
            status = inferred

        log(
            "bot2",
            f"gitcode PR #{pr_number}: queued CI comment id={comment.comment_id} "
            f"source={comment.source} author={comment.author or '-'} status={status.value}",
        )
        return CIResult(
            status=status,
            comment_body=comment.body,
            labels=_terminal_labels(labels),
            gitcode_comment_id=comment.comment_id,
            parent_gitcode_comment_id=comment.parent_comment_id or None,
            file_path=comment.file_path,
            line=comment.line,
            start_line=comment.start_line,
            commit_sha=comment.commit_sha,
            review_side=comment.review_side,
            has_suggestion=comment.has_suggestion,
            use_review_comment=is_review_comment_target(comment),
            note_type=comment.note_type,
            source=comment.source,
            author=comment.author,
            author_id=comment.author_id,
            created_at=comment.created_at,
            is_openlibing_ci=openlibing,
        )


def _pull_state(pull: object) -> str:
    if isinstance(pull, dict):
        state = str(pull.get("state") or "").strip().lower()
        merged_at = pull.get("merged_at")
        merged_flag = pull.get("merged")
    else:
        state = str(getattr(pull, "state", None) or "").strip().lower()
        merged_at = getattr(pull, "merged_at", None)
        merged_flag = getattr(pull, "merged", None)

    if merged_at or merged_flag in {True, 1, "1", "true"}:
        return "merged"
    if state in {"merged", "merge"}:
        return "merged"
    if state in {"closed", "close"}:
        return "closed"
    return state or "open"


def _is_gitcode_open(state: str) -> bool:
    normalized = (state or "").strip().lower()
    return normalized in {"", "open", "opened", "active", "locked"}


def _terminal_labels(labels: list[str]) -> tuple[str, ...]:
    """Pick CI labels to mirror onto the GitHub PR.

    Includes GitCode's own pipeline gate label (``ci-pipeline-passed``, set
    once the MR has passed the project gate) alongside the classic ci-* trio.
    """
    synced = {"ci-successful", "ci-failed", "ci-running", "ci-pipeline-passed"}
    return tuple(label for label in labels if label in synced)

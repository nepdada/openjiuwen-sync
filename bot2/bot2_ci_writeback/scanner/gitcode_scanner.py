"""Scan GitCode mirror repo for CI signals in PR comments and labels."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Iterable, Iterator, Optional
from urllib.parse import quote

from gitcode_api import GitCode

from bot2_ci_writeback.bot1_registry import load_bot1_last_head_sha, load_gitcode_pr_numbers
from bot2_ci_writeback.metadata import META_START, latest_meta_comment_sha, parse_mirror_body, resolve_mirror_metadata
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
from bot2_ci_writeback.scanner.review_comment import (
    has_suggestion_payload,
    is_review_comment_target,
    parse_review_anchor,
)
from bot2_ci_writeback.scanner.mirror_filter import (
    has_ci_signal,
    is_bot1_mirror_body,
    is_probable_bot1_mirror,
    labels_from_pull,
    pull_body,
    pull_number,
    pull_source_branch,
    pull_title,
)
from shared.config.mirror_map import MirrorTarget
from shared.logging.console import log

GitHubPROpenChecker = Callable[[str, int], bool]
TrackedPRNumbers = Callable[[str, str, bool], list[int]]


class GitCodeScanner:
    def __init__(
        self,
        client: GitCode,
        target: MirrorTarget,
        *,
        bot1_state_file: Optional[Path] = None,
        list_tracked_pr_numbers: Optional[TrackedPRNumbers] = None,
        branch_client: Optional[GitCode] = None,
        comment_sync_mode: str = SYNC_MODE_ALLOWLIST,
    ) -> None:
        self._client = client
        self._target = target
        self._bot1_state_file = bot1_state_file
        self._list_tracked_pr_numbers = list_tracked_pr_numbers
        self._branch_client = branch_client
        self._comment_sync_mode = comment_sync_mode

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
        if self._list_tracked_pr_numbers is not None:
            numbers.update(
                self._list_tracked_pr_numbers(
                    self._target.gitcode_owner,
                    self._target.gitcode_repo,
                    False,
                )
            )
        if numbers:
            return sorted(numbers)
        if self._bot1_state_file is not None:
            self._log_tracked_scan_empty()
            return []
        return self._discover_open_mirror_pr_numbers()

    def _log_tracked_scan_empty(self) -> None:
        owner_repo = f"{self._target.gitcode_owner}/{self._target.gitcode_repo}"
        path = self._bot1_state_file
        if path is None:
            return
        if not path.is_file():
            log(
                "bot2",
                f"{owner_repo}: BOT1_STATE_FILE={path} not found in pod — "
                f"mount bot1-data PVC at /data/bot1 (read-only)",
            )
            return
        log(
            "bot2",
            f"{owner_repo}: no active bot1 mirror PRs in {path} and none tracked in bot2 state",
        )

    def _cleanup_scan_pr_numbers(
        self,
        is_cleaned_up: Callable[[str, str, int], bool],
    ) -> list[int]:
        numbers = set(self._bot1_pr_numbers(active_only=False))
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

    def _bot1_pr_numbers(self, *, active_only: bool) -> list[int]:
        if self._bot1_state_file is None:
            return []
        return load_gitcode_pr_numbers(
            self._bot1_state_file,
            self._target,
            active_only=active_only,
            quiet=not active_only,
        )

    def _bot1_last_head_sha(self, gitcode_pr_number: int) -> Optional[str]:
        if self._bot1_state_file is None:
            return None
        return load_bot1_last_head_sha(
            self._bot1_state_file,
            self._target,
            gitcode_pr_number,
        )

    def _branch_tip_sha(self, branch_name: str) -> str:
        if not branch_name or self._branch_client is None:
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
        try:
            raw_comments = self._client.issues.list_comments(
                number=pr_number,
                owner=self._target.gitcode_owner,
                repo=self._target.gitcode_repo,
                per_page=100,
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
            if META_START not in body:
                pull = self._client.pulls.get(
                    number=number,
                    owner=self._target.gitcode_owner,
                    repo=self._target.gitcode_repo,
                )
                body = pull_body(pull)
            if not is_bot1_mirror_body(body):
                continue
            matched += 1
            numbers.append(number)
        log(
            "bot2",
            f"{self._target.gitcode_owner}/{self._target.gitcode_repo}: "
            f"discovered {matched} bot1 mirror PR(s) from {scanned} open PR(s) "
            f"(fallback open scan — set BOT1_STATE_FILE and mount bot1-data PVC)",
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
        if not is_bot1_mirror_body(body):
            return None

        meta = parse_mirror_body(body)
        if meta is None:
            return None

        number = pull_number(pull)
        if number is None:
            return None

        title = pull_title(pull)
        branch = pull_source_branch(pull)
        meta_comment_sha = self._latest_meta_comment_sha(int(number))
        meta = resolve_mirror_metadata(
            meta,
            pull=pull,
            bot1_last_head_sha=self._bot1_last_head_sha(int(number)),
            branch_tip_sha=self._branch_tip_sha(branch),
            meta_comment_sha=meta_comment_sha,
            gitcode_pr_number=int(number),
        )
        gitcode_state = _pull_state(pull)
        if not _is_gitcode_open(gitcode_state):
            if require_ci_signal:
                return None

        github_open = github_pr_open(meta.github_repo, meta.github_pr)
        if require_ci_signal and not github_open:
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

        labels = self._list_labels(int(number), pull=pull, fetch_remote=False)
        if not labels:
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

        if pull is not None:
            add_raw(labels_from_pull(pull))
            add_raw(getattr(pull, "labels", None))

        if names or not fetch_remote:
            if names:
                log("bot2", f"gitcode PR #{pr_number} labels: {names}")
            return names

        try:
            pull_labels = self._client.pulls.list_labels(
                number=pr_number,
                owner=self._target.gitcode_owner,
                repo=self._target.gitcode_repo,
            )
            add_raw(pull_labels)
        except Exception as exc:
            log("bot2", f"gitcode PR #{pr_number} pulls.list_labels failed: {exc}")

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
        merged: dict[str, GitCodeComment] = {}

        for source, batch in (
            ("issues", self._fetch_issue_comments(pr_number)),
            ("pulls", self._fetch_pull_comments(pr_number, comment_type="pr_comment")),
            ("pulls-diff", self._fetch_pull_comments(pr_number, comment_type="diff_comment")),
            ("pulls-all", self._fetch_pull_comments(pr_number)),
            ("discussions-v4", self._fetch_v4_discussion_notes(pr_number)),
        ):
            for comment in batch:
                existing = merged.get(comment.comment_id)
                if existing is None:
                    merged[comment.comment_id] = comment
                    continue
                merged[comment.comment_id] = _merge_comment(existing, comment)
            if batch:
                log("bot2", f"gitcode PR #{pr_number}: loaded {len(batch)} comment(s) from {source}")

        comments = list(merged.values())
        if comments:
            ci_matches = sum(
                1 for item in comments if should_sync_comment(item, mode=self._comment_sync_mode)
            )
            reply_matches = sum(1 for item in comments if item.parent_comment_id)
            log(
                "bot2",
                f"gitcode PR #{pr_number}: {len(comments)} unique comment(s), "
                f"{ci_matches} syncable CI comment(s), {reply_matches} threaded reply note(s)",
            )
        return comments

    def _fetch_issue_comments(self, pr_number: int) -> list[GitCodeComment]:
        try:
            raw_comments = self._client.issues.list_comments(
                number=pr_number,
                owner=self._target.gitcode_owner,
                repo=self._target.gitcode_repo,
                per_page=100,
            )
        except Exception as exc:
            if _is_issue_not_found(exc):
                return []
            log("bot2", f"gitcode PR #{pr_number} issues.list_comments failed: {exc}")
            return []
        return self._normalize_comments(raw_comments, source="issues")

    def _fetch_pull_comments(
        self,
        pr_number: int,
        *,
        comment_type: Optional[str] = None,
    ) -> list[GitCodeComment]:
        params: dict[str, object] = {"per_page": 100}
        if comment_type:
            params["comment_type"] = comment_type
        source = f"pulls:{comment_type or 'all'}"
        try:
            path = self._client._repo_path(  # noqa: SLF001
                "pulls",
                pr_number,
                "comments",
                owner=self._target.gitcode_owner,
                repo=self._target.gitcode_repo,
            )
            raw_comments = self._client.request("GET", path, params=params)
        except Exception as exc:
            log("bot2", f"gitcode PR #{pr_number} pulls comments ({source}) failed: {exc}")
            return []
        if not isinstance(raw_comments, list):
            return []
        return self._normalize_comments(raw_comments, source=source)

    def _fetch_v4_discussion_notes(self, pr_number: int) -> list[GitCodeComment]:
        """Load threaded MR notes via GitCode's GitLab-compatible v4 discussions API."""
        host = self._client.base_url.split("/api/", maxsplit=1)[0]
        project = quote(
            f"{self._target.gitcode_owner}/{self._target.gitcode_repo}",
            safe="",
        )
        path = f"{host}/api/v4/projects/{project}/merge_requests/{pr_number}/discussions"
        comments: list[GitCodeComment] = []
        end_id: Optional[str] = None
        while True:
            params: dict[str, object] = {"per_page": 100}
            if end_id:
                params["end_id"] = end_id
            try:
                raw = self._client.request("GET", path, params=params)
            except Exception as exc:
                log("bot2", f"gitcode PR #{pr_number} v4 discussions failed: {exc}")
                break
            if not isinstance(raw, dict):
                break
            discussions = raw.get("data")
            if not isinstance(discussions, list) or not discussions:
                break
            for discussion in discussions:
                comments.extend(
                    self._parse_v4_discussion_notes(discussion, source="discussions-v4")
                )
            next_end_id = raw.get("end_id")
            if not next_end_id or next_end_id == end_id or len(discussions) < 100:
                break
            end_id = str(next_end_id)
        return comments

    @staticmethod
    def _parse_v4_discussion_notes(discussion: object, *, source: str) -> list[GitCodeComment]:
        if not isinstance(discussion, dict):
            return []
        discussion_id = str(discussion.get("id") or "").strip()
        notes = discussion.get("notes")
        if not isinstance(notes, list):
            return []

        root_id = ""
        parsed: list[GitCodeComment] = []
        for note in notes:
            if not isinstance(note, dict):
                continue
            if note.get("system"):
                continue
            comment = _parse_v4_note(
                note,
                source=source,
                discussion_id=discussion_id,
                root_id=root_id,
            )
            if comment is None:
                continue
            if not root_id:
                root_id = comment.comment_id
            parsed.append(comment)
        return parsed

    def _normalize_comments(self, raw_comments: Iterable[object], *, source: str) -> list[GitCodeComment]:
        if not isinstance(raw_comments, list):
            raw_comments = list(raw_comments)
        comments: list[GitCodeComment] = []
        for comment in raw_comments:
            parsed = self._parse_comment(comment, source=source)
            if parsed is not None:
                comments.append(parsed)
        return comments

    @staticmethod
    def _parse_comment(comment: object, *, source: str) -> Optional[GitCodeComment]:
        raw: dict[str, object] = {}
        if isinstance(comment, dict):
            raw = comment
            body = comment.get("body") or comment.get("note") or comment.get("content") or ""
            comment_id = comment.get("id")
            created_at = comment.get("created_at") or ""
            author = _comment_author(comment.get("author")) or _comment_author(comment.get("user"))
            author_id = _comment_author_fields(comment.get("author"))[1] or _comment_author_fields(
                comment.get("user")
            )[1]
            discussion_id = str(comment.get("discussion_id") or "").strip()
            note_type = str(comment.get("comment_type") or comment.get("type") or "").strip()
        else:
            body = getattr(comment, "body", None) or getattr(comment, "note", None) or ""
            comment_id = getattr(comment, "id", None)
            created_at = getattr(comment, "created_at", None) or ""
            author = _comment_author(getattr(comment, "author", None)) or _comment_author(
                getattr(comment, "user", None)
            )
            author_id = _comment_author_fields(getattr(comment, "author", None))[1] or _comment_author_fields(
                getattr(comment, "user", None)
            )[1]
            discussion_id = str(getattr(comment, "discussion_id", None) or "").strip()
            note_type = str(getattr(comment, "comment_type", None) or getattr(comment, "type", None) or "").strip()
            position = getattr(comment, "position", None)
            if position is not None:
                raw["position"] = position
            for key in ("diff_file", "file_path", "line", "new_line", "start_new_line", "commit_id", "commit_sha"):
                value = getattr(comment, key, None)
                if value is not None:
                    raw[key] = value

        if not body or comment_id is None:
            return None

        file_path, line, start_line, commit_sha, has_suggestion = _review_fields_from_raw(
            raw,
            body=str(body),
        )
        return GitCodeComment(
            comment_id=str(comment_id),
            body=str(body),
            created_at=str(created_at),
            source=source,
            author=author,
            author_id=author_id,
            discussion_id=discussion_id,
            note_type=note_type,
            file_path=file_path,
            line=line,
            start_line=start_line,
            commit_sha=commit_sha,
            has_suggestion=has_suggestion,
        )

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
                if status == CIStatus.UNKNOWN and inferred is not None:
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
        if status == CIStatus.UNKNOWN:
            inferred = infer_status_from_comment(comment.body)
            if inferred is not None:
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
            has_suggestion=comment.has_suggestion,
            use_review_comment=is_review_comment_target(comment),
            note_type=comment.note_type,
            source=comment.source,
            author=comment.author,
            author_id=comment.author_id,
            created_at=comment.created_at,
            is_openlibing_ci=openlibing,
        )


def _review_fields_from_raw(
    raw: dict[str, object],
    *,
    body: str,
) -> tuple[str, int, int, str, bool]:
    anchor = parse_review_anchor(
        position=raw.get("position"),
        diff_file=str(raw.get("diff_file") or raw.get("file_path") or ""),
        line=raw.get("line"),
        new_line=raw.get("new_line"),
        start_new_line=raw.get("start_new_line"),
        commit_id=str(raw.get("commit_id") or raw.get("commit_sha") or ""),
    )
    has_suggestion = has_suggestion_payload(body, raw.get("suggestions"))
    if anchor is None:
        return "", 0, 0, "", has_suggestion
    return (
        anchor.file_path,
        anchor.line,
        anchor.start_line,
        anchor.commit_sha,
        has_suggestion,
    )


def _merge_comment(existing: GitCodeComment, incoming: GitCodeComment) -> GitCodeComment:
    """Prefer richer thread metadata while keeping the longest body."""
    body = existing.body
    if len(incoming.body) > len(body):
        body = incoming.body
    return GitCodeComment(
        comment_id=existing.comment_id,
        body=body,
        created_at=existing.created_at or incoming.created_at,
        source=existing.source or incoming.source,
        author=existing.author or incoming.author,
        author_id=existing.author_id or incoming.author_id,
        discussion_id=existing.discussion_id or incoming.discussion_id,
        parent_comment_id=existing.parent_comment_id or incoming.parent_comment_id,
        is_reply=existing.is_reply or incoming.is_reply,
        note_type=existing.note_type or incoming.note_type,
        file_path=existing.file_path or incoming.file_path,
        line=existing.line or incoming.line,
        start_line=existing.start_line or incoming.start_line,
        commit_sha=existing.commit_sha or incoming.commit_sha,
        has_suggestion=existing.has_suggestion or incoming.has_suggestion,
    )


def _parse_v4_note(
    note: dict[str, object],
    *,
    source: str,
    discussion_id: str,
    root_id: str,
) -> Optional[GitCodeComment]:
    body = _format_v4_note_body(note)
    comment_id = note.get("id")
    if not body or comment_id is None:
        return None
    is_reply = bool(note.get("is_reply"))
    parent_comment_id = root_id if is_reply and root_id else ""
    file_path, line, start_line, commit_sha, has_suggestion = _review_fields_from_raw(
        note,
        body=body,
    )
    author, author_id = _comment_author_fields(note.get("author"))
    return GitCodeComment(
        comment_id=str(comment_id),
        body=body,
        created_at=str(note.get("created_at") or ""),
        source=source,
        author=author,
        author_id=author_id,
        discussion_id=discussion_id or str(note.get("discussion_id") or "").strip(),
        parent_comment_id=parent_comment_id,
        is_reply=is_reply,
        note_type=str(note.get("type") or "").strip(),
        file_path=file_path,
        line=line,
        start_line=start_line,
        commit_sha=commit_sha,
        has_suggestion=has_suggestion,
    )


def _format_v4_note_body(note: dict[str, object]) -> str:
    body = str(note.get("body") or "").strip()
    suggestions = note.get("suggestions")
    if not isinstance(suggestions, list) or not suggestions:
        return body
    blocks: list[str] = []
    if body:
        blocks.append(body)
    for item in suggestions:
        if not isinstance(item, dict):
            continue
        suggested = str(item.get("to") or item.get("from") or "").strip()
        if not suggested:
            continue
        blocks.append(f"```suggestion\n{suggested}\n```")
    return "\n\n".join(blocks)


def _comment_author_fields(raw: object | None) -> tuple[str, str]:
    if raw is None:
        return "", ""
    if isinstance(raw, str):
        return raw.strip(), ""
    if isinstance(raw, dict):
        username = ""
        for key in ("username", "name", "login"):
            value = raw.get(key)
            if value:
                username = str(value).strip()
                break
        user_id = raw.get("id")
        return username, str(user_id).strip() if user_id is not None else ""
    username = ""
    for attr in ("username", "name", "login"):
        value = getattr(raw, attr, None)
        if value:
            username = str(value).strip()
            break
    user_id = getattr(raw, "id", None)
    return username, str(user_id).strip() if user_id is not None else ""


def _comment_author(raw: object | None) -> str:
    username, _ = _comment_author_fields(raw)
    return username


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
    terminal = [label for label in labels if label in {"ci-successful", "ci-failed", "ci-running"}]
    return tuple(terminal)


def _is_issue_not_found(exc: Exception) -> bool:
    text = str(exc).lower()
    return "404" in text and ("issue not found" in text or "not found" in text)

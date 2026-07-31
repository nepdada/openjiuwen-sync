"""JSON-backed issue/comment mapping state for Bot3."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional, TypeVar

MAX_PROCESSED_DELIVERIES = 2000

T = TypeVar("T")


class StateCorruptedError(Exception):
    """Raised when the state file exists but cannot be parsed."""


@dataclass
class IssueMapping:
    gitcode_repo: str
    gitcode_issue_number: int
    github_repo: str
    github_issue_number: int
    gitcode_issue_id: str = ""
    github_issue_node_id: str = ""
    created_at: str = ""
    updated_at: str = ""
    last_synced_gitcode_updated_at: str = ""
    body_hash: str = ""
    last_write_source: str = ""
    last_write_at: str = ""
    # Sticky: set from webhook when issue becomes security/confidential; cleared
    # when webhook shows a non-security type or explicit non-hole. While True,
    # content/comment sync is halted (type + close/reopen still sync).
    security_sync_halted: bool = False


@dataclass
class CommentMapping:
    gitcode_repo: str
    gitcode_issue_number: int
    gitcode_comment_id: str
    github_repo: str
    github_issue_number: int
    github_comment_id: int
    created_at: str = ""
    updated_at: str = ""
    last_synced_gitcode_updated_at: str = ""
    body_hash: str = ""
    last_write_source: str = ""
    last_write_at: str = ""


@dataclass
class _Bot3State:
    issues: dict[str, IssueMapping] = field(default_factory=dict)
    issue_id_index: dict[str, str] = field(default_factory=dict)
    github_issue_index: dict[str, str] = field(default_factory=dict)
    comments: dict[str, CommentMapping] = field(default_factory=dict)
    github_comment_index: dict[str, str] = field(default_factory=dict)
    processed_deliveries: list[str] = field(default_factory=list)


def issue_key(gitcode_repo: str, number: int) -> str:
    return f"{gitcode_repo}#{number}"


def comment_key(gitcode_repo: str, issue_number: int, comment_id: str) -> str:
    return f"{gitcode_repo}#{issue_number}#{comment_id}"


def _issue_id_index_key(gitcode_repo: str, issue_id: str) -> str:
    return f"{gitcode_repo}#{issue_id}"


def github_issue_index_key(github_repo: str, github_issue_number: int) -> str:
    return f"{github_repo}#{github_issue_number}"


def github_comment_index_key(github_repo: str, github_comment_id: int) -> str:
    return f"{github_repo}#{github_comment_id}"


def _rebuild_indexes(state: _Bot3State) -> None:
    state.issue_id_index = {}
    state.github_issue_index = {}
    state.github_comment_index = {}
    for key, mapping in state.issues.items():
        if mapping.gitcode_issue_id:
            state.issue_id_index[
                _issue_id_index_key(mapping.gitcode_repo, mapping.gitcode_issue_id)
            ] = key
        if mapping.github_repo and mapping.github_issue_number:
            gh_key = github_issue_index_key(
                mapping.github_repo, mapping.github_issue_number
            )
            state.github_issue_index[gh_key] = key
    for key, mapping in state.comments.items():
        if mapping.github_repo and mapping.github_comment_id:
            gh_key = github_comment_index_key(
                mapping.github_repo, mapping.github_comment_id
            )
            state.github_comment_index[gh_key] = key


def _rebuild_github_indexes(state: _Bot3State) -> None:
    """Backward-compatible alias used by older tests/callers."""
    _rebuild_indexes(state)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _prefer_newer(disk_item: T, memory_item: T) -> T:
    disk_updated = str(getattr(disk_item, "updated_at", "") or "")
    memory_updated = str(getattr(memory_item, "updated_at", "") or "")
    return memory_item if memory_updated >= disk_updated else disk_item


def _merge_states(disk: _Bot3State, memory: _Bot3State, *, deleted_comments: set[str]) -> _Bot3State:
    """Union disk + in-memory mutations for cross-process save safety."""
    issues = dict(disk.issues)
    for key, mapping in memory.issues.items():
        existing = issues.get(key)
        issues[key] = mapping if existing is None else _prefer_newer(existing, mapping)

    comments = dict(disk.comments)
    for key, mapping in memory.comments.items():
        existing = comments.get(key)
        comments[key] = mapping if existing is None else _prefer_newer(existing, mapping)
    for key in deleted_comments:
        comments.pop(key, None)

    seen: set[str] = set()
    deliveries: list[str] = []
    for delivery_id in list(memory.processed_deliveries) + list(disk.processed_deliveries):
        if not delivery_id or delivery_id in seen:
            continue
        seen.add(delivery_id)
        deliveries.append(delivery_id)
    overflow = len(deliveries) - MAX_PROCESSED_DELIVERIES
    if overflow > 0:
        del deliveries[:overflow]

    merged = _Bot3State(
        issues=issues,
        comments=comments,
        processed_deliveries=deliveries,
    )
    _rebuild_indexes(merged)
    return merged


class StateStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._lock_path = path.with_suffix(path.suffix + ".lock")
        self._deleted_comments: set[str] = set()
        self._state = self._load_unlocked()

    @contextmanager
    def _exclusive(self) -> Iterator[None]:
        """Process-wide exclusive lock for read-modify-write of the state file."""
        with self._lock:
            self._lock_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self._lock_path, "a+", encoding="utf-8") as lock_file:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def _load_unlocked(self) -> _Bot3State:
        if not self._path.is_file():
            return _Bot3State()
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise StateCorruptedError(
                f"Corrupted state file: {self._path}"
            ) from exc
        if not isinstance(raw, dict):
            raise StateCorruptedError(
                f"Corrupted state file: {self._path}"
            )
        issues = {
            key: IssueMapping(
                **{
                    field_name: value[field_name]
                    for field_name in IssueMapping.__dataclass_fields__
                    if field_name in value
                }
            )
            for key, value in (raw.get("issues") or {}).items()
            if isinstance(value, dict)
        }
        comments = {
            key: CommentMapping(
                **{
                    field_name: value[field_name]
                    for field_name in CommentMapping.__dataclass_fields__
                    if field_name in value
                }
            )
            for key, value in (raw.get("comments") or {}).items()
            if isinstance(value, dict)
        }
        issue_id_index = dict(raw.get("issue_id_index") or {})
        github_issue_index = dict(raw.get("github_issue_index") or {})
        processed_deliveries = list(raw.get("processed_deliveries") or [])
        github_comment_index = dict(raw.get("github_comment_index") or {})
        state = _Bot3State(
            issues=issues,
            issue_id_index=issue_id_index,
            github_issue_index=github_issue_index,
            comments=comments,
            github_comment_index=github_comment_index,
            processed_deliveries=processed_deliveries,
        )
        _rebuild_indexes(state)
        return state

    def _write_unlocked(self, state: _Bot3State) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "issues": {
                key: asdict(mapping) for key, mapping in state.issues.items()
            },
            "issue_id_index": dict(state.issue_id_index),
            "github_issue_index": dict(state.github_issue_index),
            "comments": {
                key: asdict(mapping) for key, mapping in state.comments.items()
            },
            "github_comment_index": dict(state.github_comment_index),
            "processed_deliveries": list(state.processed_deliveries),
        }
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{self._path.name}.", suffix=".tmp", dir=self._path.parent
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                json.dump(payload, tmp_file, indent=2, ensure_ascii=False)
            os.replace(tmp_name, self._path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except FileNotFoundError:
                pass
            raise

    def save(self) -> None:
        with self._exclusive():
            disk = self._load_unlocked()
            self._state = _merge_states(
                disk, self._state, deleted_comments=self._deleted_comments
            )
            self._deleted_comments.clear()
            self._write_unlocked(self._state)

    def get_issue(self, gitcode_repo: str, number: int) -> Optional[IssueMapping]:
        with self._lock:
            return self._state.issues.get(issue_key(gitcode_repo, number))

    def put_issue(self, mapping: IssueMapping) -> None:
        with self._lock:
            key = issue_key(mapping.gitcode_repo, mapping.gitcode_issue_number)
            now = _utc_now()
            if not mapping.created_at:
                mapping.created_at = now
            mapping.updated_at = now
            self._state.issues[key] = mapping
            if mapping.gitcode_issue_id:
                index_key = _issue_id_index_key(
                    mapping.gitcode_repo, mapping.gitcode_issue_id
                )
                self._state.issue_id_index[index_key] = key
            if mapping.github_repo and mapping.github_issue_number:
                gh_key = github_issue_index_key(
                    mapping.github_repo, mapping.github_issue_number
                )
                self._state.github_issue_index[gh_key] = key

    def get_issue_by_github(
        self, github_repo: str, github_issue_number: int
    ) -> Optional[IssueMapping]:
        with self._exclusive():
            disk = self._load_unlocked()
            view = _merge_states(
                disk, self._state, deleted_comments=self._deleted_comments
            )
            gh_key = github_issue_index_key(github_repo, github_issue_number)
            primary_key = view.github_issue_index.get(gh_key)
            if primary_key is None:
                return None
            return view.issues.get(primary_key)

    def set_issue_sync_meta(
        self,
        gitcode_repo: str,
        gitcode_issue_number: int,
        *,
        body_hash: str,
        last_write_source: str,
        last_write_at: str,
    ) -> None:
        with self._lock:
            mapping = self._state.issues.get(issue_key(gitcode_repo, gitcode_issue_number))
            if mapping is None:
                return
            mapping.body_hash = body_hash
            mapping.last_write_source = last_write_source
            mapping.last_write_at = last_write_at
            mapping.updated_at = _utc_now()

    def get_issue_by_id(
        self, gitcode_repo: str, issue_id: str
    ) -> Optional[IssueMapping]:
        with self._exclusive():
            disk = self._load_unlocked()
            view = _merge_states(
                disk, self._state, deleted_comments=self._deleted_comments
            )
            index_key = _issue_id_index_key(gitcode_repo, issue_id)
            primary_key = view.issue_id_index.get(index_key)
            if primary_key is None:
                return None
            return view.issues.get(primary_key)

    def get_comment(
        self, gitcode_repo: str, issue_number: int, comment_id: str
    ) -> Optional[CommentMapping]:
        with self._lock:
            return self._state.comments.get(
                comment_key(gitcode_repo, issue_number, comment_id)
            )

    def put_comment(self, mapping: CommentMapping) -> None:
        with self._lock:
            key = comment_key(
                mapping.gitcode_repo,
                mapping.gitcode_issue_number,
                mapping.gitcode_comment_id,
            )
            existing = self._state.comments.get(key)
            if (
                existing is not None
                and existing.github_repo
                and existing.github_comment_id
                and (
                    existing.github_repo != mapping.github_repo
                    or existing.github_comment_id != mapping.github_comment_id
                )
            ):
                old_gh = github_comment_index_key(
                    existing.github_repo, existing.github_comment_id
                )
                if self._state.github_comment_index.get(old_gh) == key:
                    del self._state.github_comment_index[old_gh]
            now = _utc_now()
            if not mapping.created_at:
                mapping.created_at = now
            mapping.updated_at = now
            self._state.comments[key] = mapping
            self._deleted_comments.discard(key)
            if mapping.github_repo and mapping.github_comment_id:
                gh_key = github_comment_index_key(
                    mapping.github_repo, mapping.github_comment_id
                )
                self._state.github_comment_index[gh_key] = key

    def get_comment_by_github(
        self, github_repo: str, github_comment_id: int
    ) -> Optional[CommentMapping]:
        with self._exclusive():
            disk = self._load_unlocked()
            view = _merge_states(
                disk, self._state, deleted_comments=self._deleted_comments
            )
            gh_key = github_comment_index_key(github_repo, github_comment_id)
            primary_key = view.github_comment_index.get(gh_key)
            if primary_key is None:
                return None
            return view.comments.get(primary_key)

    def delete_comment(
        self, gitcode_repo: str, issue_number: int, comment_id: str
    ) -> None:
        with self._lock:
            key = comment_key(gitcode_repo, issue_number, comment_id)
            mapping = self._state.comments.pop(key, None)
            self._deleted_comments.add(key)
            if mapping is None:
                return
            if mapping.github_repo and mapping.github_comment_id:
                gh_key = github_comment_index_key(
                    mapping.github_repo, mapping.github_comment_id
                )
                if self._state.github_comment_index.get(gh_key) == key:
                    del self._state.github_comment_index[gh_key]

    def set_comment_sync_meta(
        self,
        gitcode_repo: str,
        gitcode_issue_number: int,
        gitcode_comment_id: str,
        *,
        body_hash: str,
        last_write_source: str,
        last_write_at: str,
    ) -> None:
        with self._lock:
            mapping = self._state.comments.get(
                comment_key(gitcode_repo, gitcode_issue_number, gitcode_comment_id)
            )
            if mapping is None:
                return
            mapping.body_hash = body_hash
            mapping.last_write_source = last_write_source
            mapping.last_write_at = last_write_at
            mapping.updated_at = _utc_now()

    def mark_delivery(self, delivery_id: str) -> None:
        with self._lock:
            if not delivery_id:
                return
            deliveries = self._state.processed_deliveries
            if delivery_id in deliveries:
                deliveries.remove(delivery_id)
            deliveries.append(delivery_id)
            overflow = len(deliveries) - MAX_PROCESSED_DELIVERIES
            if overflow > 0:
                del deliveries[:overflow]

    def seen_delivery(self, delivery_id: str) -> bool:
        with self._exclusive():
            if not delivery_id:
                return False
            disk = self._load_unlocked()
            view = _merge_states(
                disk, self._state, deleted_comments=self._deleted_comments
            )
            return delivery_id in view.processed_deliveries

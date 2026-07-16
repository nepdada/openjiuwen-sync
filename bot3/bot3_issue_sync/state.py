"""JSON-backed issue/comment mapping state for Bot3."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

MAX_PROCESSED_DELIVERIES = 2000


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


@dataclass
class _Bot3State:
    issues: dict[str, IssueMapping] = field(default_factory=dict)
    issue_id_index: dict[str, str] = field(default_factory=dict)
    comments: dict[str, CommentMapping] = field(default_factory=dict)
    processed_deliveries: list[str] = field(default_factory=list)


def issue_key(gitcode_repo: str, number: int) -> str:
    return f"{gitcode_repo}#{number}"


def comment_key(gitcode_repo: str, issue_number: int, comment_id: str) -> str:
    return f"{gitcode_repo}#{issue_number}#{comment_id}"


def _issue_id_index_key(gitcode_repo: str, issue_id: str) -> str:
    return f"{gitcode_repo}#{issue_id}"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class StateStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._state = self._load()

    def _load(self) -> _Bot3State:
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
            key: IssueMapping(**value)
            for key, value in (raw.get("issues") or {}).items()
        }
        comments = {
            key: CommentMapping(**value)
            for key, value in (raw.get("comments") or {}).items()
        }
        issue_id_index = dict(raw.get("issue_id_index") or {})
        processed_deliveries = list(raw.get("processed_deliveries") or [])
        return _Bot3State(
            issues=issues,
            issue_id_index=issue_id_index,
            comments=comments,
            processed_deliveries=processed_deliveries,
        )

    def save(self) -> None:
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "issues": {
                    key: asdict(mapping) for key, mapping in self._state.issues.items()
                },
                "issue_id_index": dict(self._state.issue_id_index),
                "comments": {
                    key: asdict(mapping)
                    for key, mapping in self._state.comments.items()
                },
                "processed_deliveries": list(self._state.processed_deliveries),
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

    def get_issue_by_id(
        self, gitcode_repo: str, issue_id: str
    ) -> Optional[IssueMapping]:
        with self._lock:
            index_key = _issue_id_index_key(gitcode_repo, issue_id)
            primary_key = self._state.issue_id_index.get(index_key)
            if primary_key is None:
                return None
            return self._state.issues.get(primary_key)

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
            now = _utc_now()
            if not mapping.created_at:
                mapping.created_at = now
            mapping.updated_at = now
            self._state.comments[key] = mapping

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
        with self._lock:
            if not delivery_id:
                return False
            return delivery_id in self._state.processed_deliveries

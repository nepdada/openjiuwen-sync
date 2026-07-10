"""Persistent dedup and pending retry records."""

from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from bot2_ci_writeback.models.writeback import WritebackPayload


@dataclass
class DedupRecord:
    key: str
    github_repo: str
    github_pr: int
    head_sha: str
    ci_status: str
    written_at: str


@dataclass
class PendingWriteback:
    payload: dict[str, Any]
    gitcode_pr_number: int
    source_branch: str
    attempts: int = 0
    last_error: str = ""
    created_at: str = ""


@dataclass
class GitCodePRSyncState:
    synced_comment_ids: list[str] = field(default_factory=list)
    github_comment_ids: dict[str, int] = field(default_factory=dict)
    github_review_comment_ids: list[str] = field(default_factory=list)
    last_synced_labels: list[str] = field(default_factory=list)
    cleaned_up: bool = False
    cleaned_up_at: str = ""


@dataclass
class Bot2State:
    dedup: dict[str, DedupRecord] = field(default_factory=dict)
    pending: list[PendingWriteback] = field(default_factory=list)
    gitcode_sync: dict[str, GitCodePRSyncState] = field(default_factory=dict)


class StateStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._state = self._load()

    def _load(self) -> Bot2State:
        if not self._path.is_file():
            return Bot2State()
        text = self._path.read_text(encoding="utf-8").strip()
        if not text:
            return Bot2State()
        try:
            raw = json.loads(text)
        except json.JSONDecodeError:
            return Bot2State()
        if not isinstance(raw, dict):
            return Bot2State()
        dedup = {
            key: DedupRecord(**value)
            for key, value in (raw.get("dedup") or {}).items()
        }
        pending = [
            PendingWriteback(
                payload=item["payload"],
                gitcode_pr_number=int(item["gitcode_pr_number"]),
                source_branch=str(item["source_branch"]),
                attempts=int(item.get("attempts") or 0),
                last_error=str(item.get("last_error") or ""),
                created_at=str(item.get("created_at") or ""),
            )
            for item in (raw.get("pending") or [])
        ]
        gitcode_sync = {
            key: GitCodePRSyncState(
                synced_comment_ids=list(value.get("synced_comment_ids") or []),
                github_comment_ids={
                    str(comment_id): int(github_id)
                    for comment_id, github_id in (value.get("github_comment_ids") or {}).items()
                },
                github_review_comment_ids=[
                    str(comment_id)
                    for comment_id in (value.get("github_review_comment_ids") or [])
                ],
                last_synced_labels=list(value.get("last_synced_labels") or []),
                cleaned_up=bool(value.get("cleaned_up", False)),
                cleaned_up_at=str(value.get("cleaned_up_at") or ""),
            )
            for key, value in (raw.get("gitcode_sync") or {}).items()
        }
        return Bot2State(dedup=dedup, pending=pending, gitcode_sync=gitcode_sync)

    def save(self) -> None:
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "dedup": {key: asdict(record) for key, record in self._state.dedup.items()},
                "pending": [
                    {
                        "payload": item.payload,
                        "gitcode_pr_number": item.gitcode_pr_number,
                        "source_branch": item.source_branch,
                        "attempts": item.attempts,
                        "last_error": item.last_error,
                        "created_at": item.created_at,
                    }
                    for item in self._state.pending
                ],
                "gitcode_sync": {
                    key: asdict(state)
                    for key, state in self._state.gitcode_sync.items()
                },
            }
            self._path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    @staticmethod
    def dedup_key(payload: WritebackPayload) -> str:
        if payload.gitcode_comment_id is not None:
            return (
                f"{payload.github_repo}#{payload.github_pr}@"
                f"{payload.head_sha}@gc-comment-{payload.gitcode_comment_id}"
            )
        return (
            f"{payload.github_repo}#{payload.github_pr}@"
            f"{payload.head_sha}@{payload.status.value}"
        )

    @staticmethod
    def gitcode_pr_key(gitcode_owner: str, gitcode_repo: str, gitcode_pr_number: int) -> str:
        return f"{gitcode_owner}/{gitcode_repo}#{gitcode_pr_number}"

    def get_synced_comment_ids(self, gitcode_pr_key: str) -> set[str]:
        with self._lock:
            state = self._state.gitcode_sync.get(gitcode_pr_key)
            if state is None:
                return set()
            return set(state.synced_comment_ids)

    def get_last_synced_labels(self, gitcode_pr_key: str) -> tuple[str, ...]:
        with self._lock:
            state = self._state.gitcode_sync.get(gitcode_pr_key)
            if state is None:
                return ()
            return tuple(state.last_synced_labels)

    def mark_labels_synced(self, gitcode_pr_key: str, labels: tuple[str, ...]) -> None:
        with self._lock:
            state = self._state.gitcode_sync.setdefault(gitcode_pr_key, GitCodePRSyncState())
            state.last_synced_labels = list(labels)

    def get_github_comment_id(self, gitcode_pr_key: str, gitcode_comment_id: str) -> Optional[int]:
        with self._lock:
            state = self._state.gitcode_sync.get(gitcode_pr_key)
            if state is None:
                return None
            value = state.github_comment_ids.get(str(gitcode_comment_id))
            return int(value) if value is not None else None

    def is_github_review_comment(self, gitcode_pr_key: str, gitcode_comment_id: str) -> bool:
        with self._lock:
            state = self._state.gitcode_sync.get(gitcode_pr_key)
            if state is None:
                return False
            return str(gitcode_comment_id) in set(state.github_review_comment_ids)

    def mark_github_comment_id(
        self,
        gitcode_pr_key: str,
        gitcode_comment_id: str,
        github_comment_id: int,
        *,
        kind: str = "issue",
    ) -> None:
        with self._lock:
            state = self._state.gitcode_sync.setdefault(gitcode_pr_key, GitCodePRSyncState())
            state.github_comment_ids[str(gitcode_comment_id)] = int(github_comment_id)
            if kind == "review" and str(gitcode_comment_id) not in state.github_review_comment_ids:
                state.github_review_comment_ids.append(str(gitcode_comment_id))

    def mark_comment_synced(self, gitcode_pr_key: str, comment_id: str) -> None:
        with self._lock:
            state = self._state.gitcode_sync.setdefault(gitcode_pr_key, GitCodePRSyncState())
            if comment_id not in state.synced_comment_ids:
                state.synced_comment_ids.append(comment_id)

    def list_probe_github_comment_ids(self, gitcode_pr_key: str) -> dict[str, int]:
        with self._lock:
            state = self._state.gitcode_sync.get(gitcode_pr_key)
            if state is None:
                return {}
            return dict(state.github_comment_ids)

    def list_probe_github_review_comment_ids(self, gitcode_pr_key: str) -> set[str]:
        with self._lock:
            state = self._state.gitcode_sync.get(gitcode_pr_key)
            if state is None:
                return set()
            return set(state.github_review_comment_ids)

    def clear_probe_comment_record(self, gitcode_pr_key: str, gitcode_comment_id: str) -> Optional[int]:
        """Drop probe sync/dedup state for one GitCode comment; return mapped GitHub id."""
        comment_id = str(gitcode_comment_id)
        github_comment_id: Optional[int] = None
        suffix = f"@gc-comment-{comment_id}"
        with self._lock:
            state = self._state.gitcode_sync.get(gitcode_pr_key)
            if state is not None:
                mapped = state.github_comment_ids.pop(comment_id, None)
                if mapped is not None:
                    github_comment_id = int(mapped)
                if comment_id in state.synced_comment_ids:
                    state.synced_comment_ids = [
                        item for item in state.synced_comment_ids if item != comment_id
                    ]
                if comment_id in state.github_review_comment_ids:
                    state.github_review_comment_ids = [
                        item for item in state.github_review_comment_ids if item != comment_id
                    ]
            self._state.dedup = {
                key: record
                for key, record in self._state.dedup.items()
                if not key.endswith(suffix)
            }
            self._state.pending = [
                item
                for item in self._state.pending
                if str(item.payload.get("gitcode_comment_id") or "") != comment_id
            ]
        self.save()
        return github_comment_id

    def is_cleaned_up(self, gitcode_pr_key: str) -> bool:
        with self._lock:
            state = self._state.gitcode_sync.get(gitcode_pr_key)
            return bool(state and state.cleaned_up)

    def mark_cleaned_up(self, gitcode_pr_key: str, *, cleaned_up_at: str) -> None:
        with self._lock:
            state = self._state.gitcode_sync.setdefault(gitcode_pr_key, GitCodePRSyncState())
            state.cleaned_up = True
            state.cleaned_up_at = cleaned_up_at

    def list_tracked_gitcode_pr_numbers(
        self,
        gitcode_owner: str,
        gitcode_repo: str,
        include_cleaned: bool = False,
    ) -> list[int]:
        prefix = f"{gitcode_owner}/{gitcode_repo}#"
        numbers: list[int] = []
        with self._lock:
            for key, state in self._state.gitcode_sync.items():
                if not key.startswith(prefix):
                    continue
                if not include_cleaned and state.cleaned_up:
                    continue
                try:
                    numbers.append(int(key.rsplit("#", 1)[-1]))
                except ValueError:
                    continue
        return sorted(set(numbers))

    def is_duplicate(self, payload: WritebackPayload) -> bool:
        with self._lock:
            return self.dedup_key(payload) in self._state.dedup

    def mark_written(self, payload: WritebackPayload, *, written_at: str) -> None:
        key = self.dedup_key(payload)
        with self._lock:
            self._state.dedup[key] = DedupRecord(
                key=key,
                github_repo=payload.github_repo,
                github_pr=payload.github_pr,
                head_sha=payload.head_sha,
                ci_status=payload.status.value,
                written_at=written_at,
            )

    def list_pending(self) -> list[PendingWriteback]:
        with self._lock:
            return list(self._state.pending)

    def enqueue_pending(
        self,
        payload: WritebackPayload,
        *,
        gitcode_pr_number: int,
        source_branch: str,
        created_at: str,
        error: str,
    ) -> None:
        key = self.dedup_key(payload)
        with self._lock:
            for item in self._state.pending:
                if self._pending_key(item) == key:
                    item.attempts += 1
                    item.last_error = error
                    return
            self._state.pending.append(
                PendingWriteback(
                    payload=_payload_to_dict(payload),
                    gitcode_pr_number=gitcode_pr_number,
                    source_branch=source_branch,
                    attempts=1,
                    last_error=error,
                    created_at=created_at,
                )
            )

    def remove_pending(self, payload: WritebackPayload) -> None:
        key = self.dedup_key(payload)
        with self._lock:
            self._state.pending = [
                item for item in self._state.pending if self._pending_key(item) != key
            ]

    @staticmethod
    def _pending_key(item: PendingWriteback) -> str:
        payload = _payload_from_dict(item.payload)
        return StateStore.dedup_key(payload)


def _payload_to_dict(payload: WritebackPayload) -> dict[str, Any]:
    return {
        "github_repo": payload.github_repo,
        "github_pr": payload.github_pr,
        "head_sha": payload.head_sha,
        "status": payload.status.value,
        "comment_body": payload.comment_body,
        "labels": list(payload.labels),
        "gitcode_comment_id": payload.gitcode_comment_id,
        "parent_gitcode_comment_id": payload.parent_gitcode_comment_id,
        "in_reply_to": payload.in_reply_to,
        "use_review_comment": payload.use_review_comment,
        "review_path": payload.review_path,
        "review_line": payload.review_line,
        "review_start_line": payload.review_start_line,
        "review_commit_sha": payload.review_commit_sha,
        "gitcode_author": payload.gitcode_author,
        "gitcode_author_id": payload.gitcode_author_id,
        "gitcode_created_at": payload.gitcode_created_at,
        "check_run": payload.check_run,
        "stale": payload.stale,
    }


def _payload_from_dict(data: dict[str, Any]) -> WritebackPayload:
    from bot2_ci_writeback.models.ci_state import CIStatus

    return WritebackPayload(
        github_repo=str(data["github_repo"]),
        github_pr=int(data["github_pr"]),
        head_sha=str(data["head_sha"]),
        status=CIStatus(str(data["status"])),
        comment_body=str(data.get("comment_body") or ""),
        labels=tuple(data.get("labels") or ()),
        gitcode_comment_id=str(data.get("gitcode_comment_id")) if data.get("gitcode_comment_id") is not None else None,
        parent_gitcode_comment_id=(
            str(data.get("parent_gitcode_comment_id"))
            if data.get("parent_gitcode_comment_id") is not None
            else None
        ),
        in_reply_to=int(data["in_reply_to"]) if data.get("in_reply_to") is not None else None,
        use_review_comment=bool(data.get("use_review_comment", False)),
        review_path=str(data.get("review_path") or ""),
        review_line=int(data.get("review_line") or 0),
        review_start_line=int(data.get("review_start_line") or 0),
        review_commit_sha=str(data.get("review_commit_sha") or ""),
        gitcode_author=str(data.get("gitcode_author") or ""),
        gitcode_author_id=str(data.get("gitcode_author_id") or ""),
        gitcode_created_at=str(data.get("gitcode_created_at") or ""),
        check_run=data.get("check_run"),
        stale=bool(data.get("stale", False)),
    )


def pending_to_payload(item: PendingWriteback) -> WritebackPayload:
    return _payload_from_dict(item.payload)

"""Persistent idempotency records for Bot 0."""

from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional


@dataclass
class SyncRecord:
    repo: str
    mr_id: int
    merge_sha: str
    target_branch: str
    github_push_sha: str = ""
    github_repo: str = ""
    github_pr: Optional[int] = None
    processed_at: str = ""
    duration_seconds: float = 0.0


@dataclass
class Bot0State:
    processed: dict[str, SyncRecord] = field(default_factory=dict)


class StateStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._state = self._load()

    def _load(self) -> Bot0State:
        if not self._path.is_file():
            return Bot0State()
        raw = json.loads(self._path.read_text(encoding="utf-8"))
        processed = {
            key: SyncRecord(**value)
            for key, value in (raw.get("processed") or {}).items()
        }
        return Bot0State(processed=processed)

    def save(self) -> None:
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "processed": {key: asdict(record) for key, record in self._state.processed.items()},
            }
            self._path.write_text(
                json.dumps(payload, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )

    @staticmethod
    def dedup_key(*, repo: str, mr_id: int, merge_sha: str) -> str:
        return f"{repo}:{mr_id}:{merge_sha}"

    def is_processed(self, key: str) -> bool:
        with self._lock:
            return key in self._state.processed

    def get_record(self, key: str) -> Optional[SyncRecord]:
        with self._lock:
            return self._state.processed.get(key)

    def mark_processed(self, key: str, record: SyncRecord) -> None:
        with self._lock:
            self._state.processed[key] = record

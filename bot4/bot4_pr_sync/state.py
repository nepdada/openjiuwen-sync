"""JSON-backed PR mapping state for Bot4 (cache; body meta is authoritative)."""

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
from typing import Iterator, Optional


@dataclass
class PrMapping:
    gitcode_repo: str
    gitcode_mr: int
    github_repo: str
    github_pr: int
    github_branch: str
    github_fork_repo: str = ""
    head_sha: str = ""
    updated_at: str = ""


@dataclass
class _Bot4State:
    mappings: dict[str, PrMapping] = field(default_factory=dict)
    processed_deliveries: list[str] = field(default_factory=list)


MAX_PROCESSED_DELIVERIES = 2000


def mapping_key(gitcode_repo: str, gitcode_mr: int) -> str:
    return f"{gitcode_repo}#{int(gitcode_mr)}"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class StateStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._state = _Bot4State()
        self._load()

    @property
    def path(self) -> Path:
        return self._path

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        mappings: dict[str, PrMapping] = {}
        for key, item in (raw.get("mappings") or {}).items():
            if not isinstance(item, dict):
                continue
            try:
                mappings[str(key)] = PrMapping(
                    gitcode_repo=str(item.get("gitcode_repo") or ""),
                    gitcode_mr=int(item.get("gitcode_mr") or 0),
                    github_repo=str(item.get("github_repo") or ""),
                    github_pr=int(item.get("github_pr") or 0),
                    github_branch=str(item.get("github_branch") or ""),
                    github_fork_repo=str(item.get("github_fork_repo") or ""),
                    head_sha=str(item.get("head_sha") or ""),
                    updated_at=str(item.get("updated_at") or ""),
                )
            except (TypeError, ValueError):
                continue
        deliveries = [
            str(item)
            for item in (raw.get("processed_deliveries") or [])
            if str(item).strip()
        ]
        self._state = _Bot4State(mappings=mappings, processed_deliveries=deliveries)

    def _serialize(self) -> dict:
        return {
            "mappings": {key: asdict(value) for key, value in self._state.mappings.items()},
            "processed_deliveries": list(self._state.processed_deliveries),
        }

    def _write_unlocked(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self._serialize(), indent=2, sort_keys=True) + "\n"
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{self._path.name}.",
            dir=str(self._path.parent),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self._path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    @contextmanager
    def _flock(self) -> Iterator[None]:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self._path.with_suffix(self._path.suffix + ".lock")
        with open(lock_path, "a+", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def get_mapping(self, gitcode_repo: str, gitcode_mr: int) -> Optional[PrMapping]:
        with self._lock:
            return self._state.mappings.get(mapping_key(gitcode_repo, gitcode_mr))

    def upsert_mapping(self, mapping: PrMapping) -> PrMapping:
        with self._lock:
            with self._flock():
                self._load()
                key = mapping_key(mapping.gitcode_repo, mapping.gitcode_mr)
                mapping.updated_at = mapping.updated_at or _utc_now()
                self._state.mappings[key] = mapping
                self._write_unlocked()
                return mapping

    def remove_mapping(self, gitcode_repo: str, gitcode_mr: int) -> bool:
        """Remove a PR mapping after cleanup. Returns True when a row was deleted."""
        with self._lock:
            with self._flock():
                self._load()
                key = mapping_key(gitcode_repo, gitcode_mr)
                if key not in self._state.mappings:
                    return False
                del self._state.mappings[key]
                self._write_unlocked()
                return True

    def has_delivery(self, delivery_id: str) -> bool:
        """Return True when ``delivery_id`` was already successfully processed."""
        delivery = (delivery_id or "").strip()
        if not delivery:
            return False
        with self._lock:
            return delivery in self._state.processed_deliveries

    def mark_delivery(self, delivery_id: str) -> bool:
        """Record a delivery id after successful handling. Returns False if already present."""
        delivery = (delivery_id or "").strip()
        if not delivery:
            return True
        with self._lock:
            with self._flock():
                self._load()
                if delivery in self._state.processed_deliveries:
                    return False
                self._state.processed_deliveries.append(delivery)
                if len(self._state.processed_deliveries) > MAX_PROCESSED_DELIVERIES:
                    self._state.processed_deliveries = self._state.processed_deliveries[
                        -MAX_PROCESSED_DELIVERIES :
                    ]
                self._write_unlocked()
                return True

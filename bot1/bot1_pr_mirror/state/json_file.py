"""JSON file backed state store (default)."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from bot1_pr_mirror.models.state import MirrorSyncRecord, PendingPR


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_utc_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _is_older_than(value: Optional[str], cutoff: datetime) -> bool:
    parsed = _parse_utc_iso(value)
    if parsed is None:
        return False
    return parsed < cutoff


def _select_stale_cleaned_syncs(
    syncs: dict[str, dict[str, Any]],
    cutoff: datetime,
) -> set[str]:
    keys: set[str] = set()
    for state_key, raw in syncs.items():
        if str(raw.get("status") or "active") != "cleaned":
            continue
        if _is_older_than(raw.get("last_sync_at"), cutoff):
            keys.add(state_key)
    return keys


def _select_stale_deliveries(
    deliveries: dict[str, dict[str, Any]],
    cutoff: datetime,
) -> set[str]:
    return {
        delivery_id
        for delivery_id, meta in deliveries.items()
        if _is_older_than(meta.get("processed_at"), cutoff)
    }


class JsonFileStateStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._lock_path = path.with_suffix(path.suffix + ".lock")
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._exclusive():
            if not self._path.exists():
                self._write_unlocked(
                    {"version": 1, "deliveries": {}, "syncs": {}, "pending_prs": {}}
                )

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

    def _read_unlocked(self) -> dict[str, Any]:
        if not self._path.exists():
            return {"version": 1, "deliveries": {}, "syncs": {}, "pending_prs": {}}
        return json.loads(self._path.read_text(encoding="utf-8"))

    def _write_unlocked(self, data: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{self._path.name}.",
            suffix=".tmp",
            dir=self._path.parent,
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                json.dump(data, tmp_file, indent=2, ensure_ascii=False)
                tmp_file.write("\n")
            os.replace(tmp_name, self._path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except FileNotFoundError:
                pass
            raise

    def is_delivery_processed(self, delivery_id: str) -> bool:
        if not delivery_id:
            return False
        with self._exclusive():
            return delivery_id in self._read_unlocked().get("deliveries", {})

    def mark_delivery_processed(self, delivery_id: str, *, action: str, state_key: str) -> None:
        if not delivery_id:
            return
        with self._exclusive():
            data = self._read_unlocked()
            deliveries = data.setdefault("deliveries", {})
            deliveries[delivery_id] = {
                "processed_at": _utc_now(),
                "action": action,
                "state_key": state_key,
            }
            self._write_unlocked(data)

    def get_sync(self, state_key: str) -> Optional[MirrorSyncRecord]:
        with self._exclusive():
            raw = self._read_unlocked().get("syncs", {}).get(state_key)
            return MirrorSyncRecord.from_dict(raw) if raw else None

    def upsert_sync(self, record: MirrorSyncRecord) -> None:
        with self._exclusive():
            data = self._read_unlocked()
            syncs = data.setdefault("syncs", {})
            syncs[record.state_key] = record.to_dict()
            self._write_unlocked(data)

    def list_active_syncs(self) -> list[MirrorSyncRecord]:
        with self._exclusive():
            syncs = self._read_unlocked().get("syncs", {})
            records = [MirrorSyncRecord.from_dict(raw) for raw in syncs.values()]
        return [r for r in records if r.status == "active"]

    def find_by_github_pr(self, github_repo: str, github_pr: int) -> Optional[MirrorSyncRecord]:
        key = f"{github_repo}#{github_pr}"
        return self.get_sync(key)

    def add_pending_pr(self, pending: PendingPR) -> None:
        with self._exclusive():
            data = self._read_unlocked()
            pending_prs = data.setdefault("pending_prs", {})
            pending_prs[pending.state_key] = pending.to_dict()
            self._write_unlocked(data)

    def remove_pending_pr(self, state_key: str) -> None:
        if not state_key:
            return
        with self._exclusive():
            data = self._read_unlocked()
            pending_prs = data.setdefault("pending_prs", {})
            if state_key in pending_prs:
                del pending_prs[state_key]
                self._write_unlocked(data)

    def get_pending_pr(self, state_key: str) -> Optional[PendingPR]:
        with self._exclusive():
            raw = self._read_unlocked().get("pending_prs", {}).get(state_key)
            return PendingPR.from_dict(raw) if raw else None

    def list_pending_prs(self) -> list[PendingPR]:
        with self._exclusive():
            pending_prs = self._read_unlocked().get("pending_prs", {})
            return [PendingPR.from_dict(raw) for raw in pending_prs.values()]

    def prune_entries(
        self,
        *,
        sync_keys: set[str],
        pending_keys: set[str],
        delivery_ids: set[str],
    ) -> None:
        if not sync_keys and not pending_keys and not delivery_ids:
            return
        with self._exclusive():
            data = self._read_unlocked()
            changed = False
            syncs = data.setdefault("syncs", {})
            for key in sync_keys:
                if syncs.pop(key, None) is not None:
                    changed = True
            pending_prs = data.setdefault("pending_prs", {})
            for key in pending_keys:
                if pending_prs.pop(key, None) is not None:
                    changed = True
            deliveries = data.setdefault("deliveries", {})
            for delivery_id in delivery_ids:
                if deliveries.pop(delivery_id, None) is not None:
                    changed = True
            if changed:
                self._write_unlocked(data)

    def retention_prune(
        self,
        *,
        cutoff: datetime,
        pending_keys: set[str],
    ) -> tuple[int, int, int]:
        """Remove cleaned syncs and deliveries older than cutoff, plus pending keys."""
        with self._exclusive():
            data = self._read_unlocked()
            sync_keys = _select_stale_cleaned_syncs(data.get("syncs", {}), cutoff)
            delivery_ids = _select_stale_deliveries(data.get("deliveries", {}), cutoff)
            changed = False
            syncs = data.setdefault("syncs", {})
            for key in sync_keys:
                if syncs.pop(key, None) is not None:
                    changed = True
            pending_prs = data.setdefault("pending_prs", {})
            for key in pending_keys:
                if pending_prs.pop(key, None) is not None:
                    changed = True
            deliveries = data.setdefault("deliveries", {})
            for delivery_id in delivery_ids:
                if deliveries.pop(delivery_id, None) is not None:
                    changed = True
            if changed:
                self._write_unlocked(data)
        return len(sync_keys), len(delivery_ids), len(pending_keys)

    def preview_retention_prune(
        self,
        *,
        cutoff: datetime,
        pending_keys: set[str],
    ) -> tuple[int, int, int]:
        with self._exclusive():
            data = self._read_unlocked()
            sync_keys = _select_stale_cleaned_syncs(data.get("syncs", {}), cutoff)
            delivery_ids = _select_stale_deliveries(data.get("deliveries", {}), cutoff)
        return len(sync_keys), len(delivery_ids), len(pending_keys)

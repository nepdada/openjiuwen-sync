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
from typing import TYPE_CHECKING, Any, Iterator, Optional

from bot1_pr_mirror.models.state import MirrorSyncRecord, PendingPR
from shared.logging.console import log

if TYPE_CHECKING:
    from shared.config.mirror_map import MirrorMap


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
    def __init__(self, path: Path, *, mirror_map: "MirrorMap | None" = None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._lock_path = path.with_suffix(path.suffix + ".lock")
        self._mirror_map = mirror_map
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

    def _github_lookup_keys(self, state_key: str) -> tuple[str, ...]:
        repo, sep, pr = state_key.rpartition("#")
        if not sep or not repo:
            return (state_key,)
        mm = self._mirror_map
        if mm is None or not mm.involved_github(repo):
            return (state_key,)
        return tuple(f"{name}#{pr}" for name in mm.lookup_names_github(repo))

    def _canonical_github(self, github_repo: str) -> str:
        mm = self._mirror_map
        if mm is None:
            return github_repo
        return mm.canonicalize_github(github_repo)

    def _canonical_gitcode_parts(self, owner: str, repo: str) -> tuple[str, str]:
        mm = self._mirror_map
        full = f"{owner}/{repo}".strip("/")
        if mm is None or not full:
            return owner, repo
        canonical = mm.canonicalize_gitcode(full)
        left, _, right = canonical.partition("/")
        if not right:
            return owner, repo
        return left, right

    def _rewrite_sync_record(self, record: MirrorSyncRecord) -> MirrorSyncRecord:
        record.github_repo = self._canonical_github(record.github_repo)
        record.gitcode_owner, record.gitcode_repo = self._canonical_gitcode_parts(
            record.gitcode_owner, record.gitcode_repo
        )
        record.state_key = f"{record.github_repo}#{record.github_pr}"
        return record

    def _rewrite_pending(self, pending: PendingPR) -> PendingPR:
        old_repo = pending.github_repo
        pending.github_repo = self._canonical_github(pending.github_repo)
        mm = self._mirror_map
        if mm is not None and mm.same_github(pending.base_repo, old_repo):
            pending.base_repo = pending.github_repo
        pending.state_key = f"{pending.github_repo}#{pending.github_pr}"
        return pending

    def _resolve_aliased_entry(
        self, table: dict[str, Any], state_key: str, *, label: str
    ) -> Optional[tuple[str, str, dict[str, Any]]]:
        keys = self._github_lookup_keys(state_key)
        canonical_key = keys[0]
        found = [key for key in keys if key in table]
        if not found:
            return None
        if canonical_key in table and any(key != canonical_key for key in found):
            log(
                "bot1",
                f"rename_collision {label} {canonical_key} and {found[0]}; keeping both",
            )
            return ("keep", canonical_key, table[canonical_key])
        return ("rewrite", found[0], table[found[0]])

    def get_sync(self, state_key: str) -> Optional[MirrorSyncRecord]:
        with self._exclusive():
            data = self._read_unlocked()
            syncs = data.setdefault("syncs", {})
            resolved = self._resolve_aliased_entry(syncs, state_key, label="sync")
            if resolved is None:
                return None
            action, found_key, stored = resolved
            if action == "keep":
                return MirrorSyncRecord.from_dict(stored)
            record = self._rewrite_sync_record(MirrorSyncRecord.from_dict(stored))
            changed = (
                found_key != record.state_key
                or stored.get("github_repo") != record.github_repo
                or stored.get("gitcode_owner") != record.gitcode_owner
                or stored.get("gitcode_repo") != record.gitcode_repo
            )
            if changed:
                if found_key != record.state_key:
                    syncs.pop(found_key, None)
                    log(
                        "bot1",
                        f"renamed sync mapping {found_key} -> {record.state_key}",
                    )
                syncs[record.state_key] = record.to_dict()
                self._write_unlocked(data)
            return record

    def upsert_sync(self, record: MirrorSyncRecord) -> None:
        with self._exclusive():
            data = self._read_unlocked()
            syncs = data.setdefault("syncs", {})
            record = self._rewrite_sync_record(record)
            for key in self._github_lookup_keys(record.state_key):
                if key != record.state_key:
                    syncs.pop(key, None)
            syncs[record.state_key] = record.to_dict()
            self._write_unlocked(data)

    def list_active_syncs(self) -> list[MirrorSyncRecord]:
        with self._exclusive():
            data = self._read_unlocked()
            syncs = data.setdefault("syncs", {})
            if self._migrate_github_table_unlocked(syncs, label="sync"):
                self._write_unlocked(data)
            records = [MirrorSyncRecord.from_dict(raw) for raw in syncs.values()]
        return [r for r in records if r.status == "active"]

    def find_by_github_pr(self, github_repo: str, github_pr: int) -> Optional[MirrorSyncRecord]:
        key = f"{github_repo}#{github_pr}"
        return self.get_sync(key)

    def add_pending_pr(self, pending: PendingPR) -> None:
        with self._exclusive():
            data = self._read_unlocked()
            pending_prs = data.setdefault("pending_prs", {})
            pending = self._rewrite_pending(pending)
            for key in self._github_lookup_keys(pending.state_key):
                if key != pending.state_key:
                    pending_prs.pop(key, None)
            pending_prs[pending.state_key] = pending.to_dict()
            self._write_unlocked(data)

    def remove_pending_pr(self, state_key: str) -> None:
        if not state_key:
            return
        with self._exclusive():
            data = self._read_unlocked()
            pending_prs = data.setdefault("pending_prs", {})
            changed = False
            for key in self._github_lookup_keys(state_key):
                if pending_prs.pop(key, None) is not None:
                    changed = True
            if changed:
                self._write_unlocked(data)

    def get_pending_pr(self, state_key: str) -> Optional[PendingPR]:
        with self._exclusive():
            data = self._read_unlocked()
            pending_prs = data.setdefault("pending_prs", {})
            resolved = self._resolve_aliased_entry(
                pending_prs, state_key, label="pending"
            )
            if resolved is None:
                return None
            action, found_key, stored = resolved
            if action == "keep":
                return PendingPR.from_dict(stored)
            pending = self._rewrite_pending(PendingPR.from_dict(stored))
            if found_key != pending.state_key:
                pending_prs.pop(found_key, None)
                log("bot1", f"renamed pending PR {found_key} -> {pending.state_key}")
                pending_prs[pending.state_key] = pending.to_dict()
                self._write_unlocked(data)
            return pending

    def list_pending_prs(self) -> list[PendingPR]:
        with self._exclusive():
            data = self._read_unlocked()
            pending_prs = data.setdefault("pending_prs", {})
            if self._migrate_github_table_unlocked(pending_prs, label="pending"):
                self._write_unlocked(data)
            return [PendingPR.from_dict(raw) for raw in pending_prs.values()]

    def canonicalize_all(self, *, dry_run: bool = False) -> dict[str, object]:
        """Move former-name keys to the current map names. ``dry_run`` does not write."""
        stats: dict[str, object] = {
            "moved": 0,
            "collisions": 0,
            "unchanged": 0,
            "dry_run": dry_run,
        }
        with self._exclusive():
            data = self._read_unlocked()
            changed = False
            changed |= self._migrate_github_table_unlocked(
                data.setdefault("syncs", {}), label="sync", stats=stats
            )
            changed |= self._migrate_github_table_unlocked(
                data.setdefault("pending_prs", {}), label="pending", stats=stats
            )
            if changed and not dry_run:
                self._write_unlocked(data)
        return stats

    def _rewrite_sync_raw(self, raw: dict[str, Any]) -> dict[str, Any]:
        return self._rewrite_sync_record(MirrorSyncRecord.from_dict(raw)).to_dict()

    def _rewrite_pending_raw(self, raw: dict[str, Any]) -> dict[str, Any]:
        return self._rewrite_pending(PendingPR.from_dict(raw)).to_dict()

    def _migrate_github_table_unlocked(
        self,
        table: dict[str, Any],
        *,
        label: str,
        stats: Optional[dict[str, object]] = None,
    ) -> bool:
        if stats is None:
            stats = {"moved": 0, "collisions": 0, "unchanged": 0, "dry_run": False}
        rewrite = (
            self._rewrite_sync_raw if label == "sync" else self._rewrite_pending_raw
        )
        return self._canonicalize_github_table(
            table,
            rewrite=rewrite,
            key_of=lambda raw: str(raw.get("state_key") or ""),
            label=label,
            stats=stats,
        )

    def _canonicalize_github_table(
        self,
        table: dict[str, Any],
        *,
        rewrite,
        key_of,
        label: str,
        stats: dict[str, object],
    ) -> bool:
        changed = False
        seen: set[str] = set()
        for key in list(table):
            repo, sep, _pr = key.rpartition("#")
            mm = self._mirror_map
            if not sep or not repo or mm is None or not mm.involved_github(repo):
                stats["unchanged"] = int(stats["unchanged"]) + 1
                continue
            identity = f"{self._canonical_github(repo)}#{_pr}"
            if identity in seen:
                continue
            seen.add(identity)
            keys = self._github_lookup_keys(identity)
            canonical_key = keys[0]
            found = [item for item in keys if item in table]
            if not found:
                stats["unchanged"] = int(stats["unchanged"]) + 1
                continue
            if canonical_key in table and any(item != canonical_key for item in found):
                log(
                    "bot1",
                    f"rename_collision {label} {canonical_key} and {found[0]}; "
                    "keeping both",
                )
                stats["collisions"] = int(stats["collisions"]) + 1
                continue
            found_key = found[0]
            if found_key == canonical_key:
                stored_repo = str(table[found_key].get("github_repo") or repo)
                if stored_repo == self._canonical_github(repo):
                    stats["unchanged"] = int(stats["unchanged"]) + 1
                    continue
            rewritten = rewrite(table[found_key])
            new_key = key_of(rewritten) or canonical_key
            if found_key == new_key and table[found_key] == rewritten:
                stats["unchanged"] = int(stats["unchanged"]) + 1
                continue
            if found_key != new_key:
                table.pop(found_key, None)
                log("bot1", f"renamed {label} {found_key} -> {new_key}")
            table[new_key] = rewritten
            stats["moved"] = int(stats["moved"]) + 1
            changed = True
        return changed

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

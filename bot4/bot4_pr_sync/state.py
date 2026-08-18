"""JSON-backed PR mapping state for Bot4 (cache; body meta is authoritative)."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator, Optional

from shared.logging.console import log

if TYPE_CHECKING:
    from shared.config.mirror_map import MirrorMap


@dataclass
class IssueLinkTombstone:
    github_issue: int
    gitcode_issue: int
    removed_by: str
    removed_at: str
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "github_issue": self.github_issue,
            "gitcode_issue": self.gitcode_issue,
            "removed_by": self.removed_by,
            "removed_at": self.removed_at,
        }
        if self.reason:
            payload["reason"] = self.reason
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "IssueLinkTombstone":
        return cls(
            github_issue=int(data["github_issue"]),
            gitcode_issue=int(data["gitcode_issue"]),
            removed_by=str(data["removed_by"]),
            removed_at=str(data["removed_at"]),
            reason=str(data.get("reason") or ""),
        )


@dataclass
class PendingIssueLink:
    side: str
    issue: int
    reason: str
    first_seen_at: str
    last_attempt_at: str
    attempts: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "side": self.side,
            "issue": self.issue,
            "reason": self.reason,
            "first_seen_at": self.first_seen_at,
            "last_attempt_at": self.last_attempt_at,
            "attempts": self.attempts,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PendingIssueLink":
        return cls(
            side=str(data["side"]),
            issue=int(data["issue"]),
            reason=str(data.get("reason") or ""),
            first_seen_at=str(data.get("first_seen_at") or ""),
            last_attempt_at=str(data.get("last_attempt_at") or ""),
            attempts=int(data.get("attempts") or 1),
        )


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
    # Set when status becomes ``merged`` (body-rewrite tombstone age).
    merged_at: str = ""
    # ``active`` while Bot4 syncs the open MR; ``merged`` after GitCode merge
    # (tombstone kept for body-rewrite PR lookup; issue-link poller skips these).
    status: str = "active"
    known_pairs: list[tuple[int, int]] = field(default_factory=list)
    tombstones: list[dict[str, Any]] = field(default_factory=list)
    pending_issue_links: list[dict[str, Any]] = field(default_factory=list)
    github_managed_block_hash: str = ""
    gitcode_managed_block_hash: str = ""
    last_github_native_issues: list[int] = field(default_factory=list)
    # True when GitCode MR title contains 「回合」 (backport; for Bot2 CLA flip).
    backport_pr: bool = False

    @property
    def is_active(self) -> bool:
        return (self.status or "active").strip().lower() != "merged"


@dataclass
class _Bot4State:
    mappings: dict[str, PrMapping] = field(default_factory=dict)
    processed_deliveries: list[str] = field(default_factory=list)


MAX_PROCESSED_DELIVERIES = 2000


@dataclass
class MergeTombstonePruneStats:
    removed_by_age: int = 0
    removed_by_cap: int = 0
    protected_pending: int = 0
    remaining_merged: int = 0

    @property
    def any_removed(self) -> bool:
        return (self.removed_by_age + self.removed_by_cap) > 0

    def to_dict(self) -> dict[str, int]:
        return {
            "removed_by_age": self.removed_by_age,
            "removed_by_cap": self.removed_by_cap,
            "protected_pending": self.protected_pending,
            "remaining_merged": self.remaining_merged,
        }


def mapping_key(gitcode_repo: str, gitcode_mr: int) -> str:
    return f"{gitcode_repo}#{int(gitcode_mr)}"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_utc_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _merge_timestamp(mapping: PrMapping) -> datetime:
    """Best-effort merge time for tombstone age / cap ordering."""
    for candidate in (mapping.merged_at, mapping.updated_at):
        parsed = _parse_utc_iso(candidate)
        if parsed is not None:
            return parsed
    return datetime.min.replace(tzinfo=timezone.utc)


def _has_pending_issue_links(mapping: PrMapping) -> bool:
    return bool(mapping.pending_issue_links)


def _parse_int_list(raw: object) -> list[int]:
    numbers: list[int] = []
    for item in raw or []:
        try:
            numbers.append(int(item))
        except (TypeError, ValueError):
            continue
    return numbers


def _parse_known_pairs(raw: object) -> list[tuple[int, int]]:
    pairs: list[tuple[int, int]] = []
    for item in raw or []:
        if isinstance(item, dict):
            try:
                pairs.append(
                    (int(item["github_issue"]), int(item["gitcode_issue"]))
                )
            except (KeyError, TypeError, ValueError):
                continue
            continue
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            try:
                pairs.append((int(item[0]), int(item[1])))
            except (TypeError, ValueError):
                continue
    return pairs


def _parse_tombstones(raw: object) -> list[dict[str, Any]]:
    tombstones: list[dict[str, Any]] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        try:
            tombstones.append(IssueLinkTombstone.from_dict(item).to_dict())
        except (KeyError, TypeError, ValueError):
            continue
    return tombstones


def _parse_pending_issue_links(raw: object) -> list[dict[str, Any]]:
    pending: list[dict[str, Any]] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        try:
            pending.append(PendingIssueLink.from_dict(item).to_dict())
        except (KeyError, TypeError, ValueError):
            continue
    return pending


def _pr_mapping_to_dict(mapping: PrMapping) -> dict[str, Any]:
    return {
        "gitcode_repo": mapping.gitcode_repo,
        "gitcode_mr": mapping.gitcode_mr,
        "github_repo": mapping.github_repo,
        "github_pr": mapping.github_pr,
        "github_branch": mapping.github_branch,
        "github_fork_repo": mapping.github_fork_repo,
        "head_sha": mapping.head_sha,
        "updated_at": mapping.updated_at,
        "merged_at": mapping.merged_at,
        "status": mapping.status or "active",
        "known_pairs": [
            [github_issue, gitcode_issue]
            for github_issue, gitcode_issue in mapping.known_pairs
        ],
        "tombstones": list(mapping.tombstones),
        "pending_issue_links": list(mapping.pending_issue_links),
        "github_managed_block_hash": mapping.github_managed_block_hash,
        "gitcode_managed_block_hash": mapping.gitcode_managed_block_hash,
        "last_github_native_issues": list(mapping.last_github_native_issues),
        "backport_pr": bool(mapping.backport_pr),
    }


def _pr_mapping_from_dict(item: dict[str, Any]) -> PrMapping:
    status = str(item.get("status") or "active").strip().lower() or "active"
    if status not in {"active", "merged"}:
        status = "active"
    merged_at = str(item.get("merged_at") or "")
    if status == "merged" and not merged_at:
        # Legacy rows: treat updated_at as merge time for retention.
        merged_at = str(item.get("updated_at") or "")
    return PrMapping(
        gitcode_repo=str(item.get("gitcode_repo") or ""),
        gitcode_mr=int(item.get("gitcode_mr") or 0),
        github_repo=str(item.get("github_repo") or ""),
        github_pr=int(item.get("github_pr") or 0),
        github_branch=str(item.get("github_branch") or ""),
        github_fork_repo=str(item.get("github_fork_repo") or ""),
        head_sha=str(item.get("head_sha") or ""),
        updated_at=str(item.get("updated_at") or ""),
        merged_at=merged_at,
        status=status,
        known_pairs=_parse_known_pairs(item.get("known_pairs")),
        tombstones=_parse_tombstones(item.get("tombstones")),
        pending_issue_links=_parse_pending_issue_links(item.get("pending_issue_links")),
        github_managed_block_hash=str(item.get("github_managed_block_hash") or ""),
        gitcode_managed_block_hash=str(item.get("gitcode_managed_block_hash") or ""),
        last_github_native_issues=_parse_int_list(item.get("last_github_native_issues")),
        backport_pr=bool(item.get("backport_pr")),
    )


class StateStore:
    def __init__(self, path: Path, *, mirror_map: "MirrorMap | None" = None) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._mirror_map = mirror_map
        self._state = _Bot4State()
        self._load()

    @property
    def path(self) -> Path:
        return self._path

    @property
    def mirror_map(self) -> "MirrorMap | None":
        return self._mirror_map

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
                mappings[str(key)] = _pr_mapping_from_dict(item)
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
            "mappings": {
                key: _pr_mapping_to_dict(value)
                for key, value in self._state.mappings.items()
            },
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

    def _gitcode_lookup_keys(self, gitcode_repo: str, gitcode_mr: int) -> tuple[str, ...]:
        mm = self._mirror_map
        if mm is None or not mm.involved_gitcode(gitcode_repo):
            return (mapping_key(gitcode_repo, gitcode_mr),)
        return tuple(
            mapping_key(name, gitcode_mr)
            for name in mm.lookup_names_gitcode(gitcode_repo)
        )

    def _rewrite_mapping(self, mapping: PrMapping) -> PrMapping:
        mm = self._mirror_map
        if mm is None:
            return mapping
        mapping.gitcode_repo = mm.canonicalize_gitcode(mapping.gitcode_repo)
        mapping.github_repo = mm.canonicalize_github(mapping.github_repo)
        return mapping

    def _get_mapping_unlocked(
        self, gitcode_repo: str, gitcode_mr: int, *, persist: bool = True
    ) -> Optional[PrMapping]:
        keys = self._gitcode_lookup_keys(gitcode_repo, gitcode_mr)
        canonical_key = keys[0]
        found = [key for key in keys if key in self._state.mappings]
        if not found:
            return None
        if canonical_key in self._state.mappings and any(
            key != canonical_key for key in found
        ):
            log(
                "bot4",
                f"rename_collision mapping {canonical_key} and {found[0]}; keeping both",
            )
            return self._state.mappings[canonical_key]
        found_key = found[0]
        mapping = self._state.mappings[found_key]
        old_gc = mapping.gitcode_repo
        old_gh = mapping.github_repo
        self._rewrite_mapping(mapping)
        new_key = mapping_key(mapping.gitcode_repo, mapping.gitcode_mr)
        if found_key != new_key:
            self._state.mappings.pop(found_key, None)
            log("bot4", f"renamed PR mapping {found_key} -> {new_key}")
            self._state.mappings[new_key] = mapping
            if persist:
                self._write_unlocked()
        elif mapping.gitcode_repo != old_gc or mapping.github_repo != old_gh:
            if persist:
                self._write_unlocked()
        return mapping

    def canonicalize_all(self, *, dry_run: bool = False) -> dict[str, object]:
        """Move former-name keys to the current map names. ``dry_run`` does not write."""
        stats: dict[str, object] = {
            "moved": 0,
            "collisions": 0,
            "unchanged": 0,
            "dry_run": dry_run,
        }
        with self._lock:
            with self._flock():
                self._load()
                seen: set[str] = set()
                changed = False
                for key in list(self._state.mappings):
                    repo, sep, num_s = key.rpartition("#")
                    if not sep:
                        stats["unchanged"] = int(stats["unchanged"]) + 1
                        continue
                    try:
                        num = int(num_s)
                    except ValueError:
                        stats["unchanged"] = int(stats["unchanged"]) + 1
                        continue
                    mm = self._mirror_map
                    identity = (
                        mapping_key(mm.canonicalize_gitcode(repo), num)
                        if mm is not None
                        else key
                    )
                    if identity in seen:
                        continue
                    seen.add(identity)
                    if mm is None or not mm.involved_gitcode(repo):
                        stats["unchanged"] = int(stats["unchanged"]) + 1
                        continue
                    keys = self._gitcode_lookup_keys(repo, num)
                    canonical_key = keys[0]
                    found = [item for item in keys if item in self._state.mappings]
                    if canonical_key in self._state.mappings and any(
                        item != canonical_key for item in found
                    ):
                        log(
                            "bot4",
                            f"rename_collision mapping {canonical_key} and {found[0]}; "
                            "keeping both",
                        )
                        stats["collisions"] = int(stats["collisions"]) + 1
                        continue
                    before = set(self._state.mappings)
                    self._get_mapping_unlocked(repo, num, persist=False)
                    after = set(self._state.mappings)
                    if before != after:
                        stats["moved"] = int(stats["moved"]) + 1
                        changed = True
                    else:
                        stats["unchanged"] = int(stats["unchanged"]) + 1
                if changed and not dry_run:
                    self._write_unlocked()
                elif dry_run and changed:
                    self._load()
        return stats

    def get_mapping(self, gitcode_repo: str, gitcode_mr: int) -> Optional[PrMapping]:
        with self._lock:
            with self._flock():
                self._load()
                return self._get_mapping_unlocked(gitcode_repo, gitcode_mr)

    def iter_mappings(self) -> list[PrMapping]:
        """Return a snapshot copy of all known mappings, reloaded from disk."""
        with self._lock:
            with self._flock():
                self._load()
                return list(self._state.mappings.values())

    def iter_active_mappings(self) -> list[PrMapping]:
        """Mappings still under open-PR sync (excludes merge tombstones)."""
        return [m for m in self.iter_mappings() if m.is_active]

    def upsert_mapping(self, mapping: PrMapping) -> PrMapping:
        with self._lock:
            with self._flock():
                self._load()
                self._rewrite_mapping(mapping)
                key = mapping_key(mapping.gitcode_repo, mapping.gitcode_mr)
                mapping.updated_at = mapping.updated_at or _utc_now()
                if not (mapping.status or "").strip():
                    mapping.status = "active"
                for old_key in self._gitcode_lookup_keys(
                    mapping.gitcode_repo, mapping.gitcode_mr
                ):
                    if old_key != key:
                        self._state.mappings.pop(old_key, None)
                self._state.mappings[key] = mapping
                self._write_unlocked()
                return mapping

    def tombstone_mapping(self, gitcode_repo: str, gitcode_mr: int) -> bool:
        """Mark a mapping merged but keep ``github_pr`` for body-rewrite lookups.

        Returns True when a row was updated (or already a merge tombstone).
        """
        with self._lock:
            with self._flock():
                self._load()
                mapping = self._get_mapping_unlocked(gitcode_repo, gitcode_mr)
                if mapping is None:
                    return False
                key = mapping_key(mapping.gitcode_repo, mapping.gitcode_mr)
                if mapping.status == "merged":
                    if not mapping.merged_at:
                        mapping.merged_at = mapping.updated_at or _utc_now()
                        self._state.mappings[key] = mapping
                        self._write_unlocked()
                    return True
                now = _utc_now()
                mapping.status = "merged"
                mapping.updated_at = now
                mapping.merged_at = now
                self._state.mappings[key] = mapping
                self._write_unlocked()
                return True

    def prune_merge_tombstones(
        self,
        *,
        retention_days: int = 90,
        max_entries: int = 10000,
        now: Optional[datetime] = None,
    ) -> MergeTombstonePruneStats:
        """Drop old / excess ``status=merged`` mappings used only for body rewrite.

        Never removes:
        - ``active`` mappings
        - merge tombstones that still have ``pending_issue_links``
        """
        stats = MergeTombstonePruneStats()
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        retention = max(0, int(retention_days))
        max_keep = max(1, int(max_entries))
        cutoff = current - timedelta(days=retention)

        with self._lock:
            with self._flock():
                self._load()
                mappings = self._state.mappings
                to_delete: list[str] = []

                merged_keys: list[str] = []
                for key, mapping in mappings.items():
                    if mapping.is_active:
                        continue
                    if _has_pending_issue_links(mapping):
                        stats.protected_pending += 1
                        continue
                    merged_keys.append(key)

                # Phase 1: age-based retention.
                remaining: list[str] = []
                for key in merged_keys:
                    mapping = mappings[key]
                    if _merge_timestamp(mapping) < cutoff:
                        to_delete.append(key)
                        stats.removed_by_age += 1
                    else:
                        remaining.append(key)

                # Phase 2: hard cap — keep newest merge tombstones.
                if len(remaining) > max_keep:
                    remaining.sort(
                        key=lambda k: _merge_timestamp(mappings[k]),
                        reverse=True,
                    )
                    overflow = remaining[max_keep:]
                    to_delete.extend(overflow)
                    stats.removed_by_cap += len(overflow)
                    remaining = remaining[:max_keep]

                if to_delete:
                    for key in to_delete:
                        mappings.pop(key, None)
                    self._write_unlocked()

                stats.remaining_merged = sum(
                    1 for m in mappings.values() if not m.is_active
                )
        return stats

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

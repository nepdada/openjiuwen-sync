"""Persistent dedup and pending retry records."""

from __future__ import annotations

import copy
import json
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from bot2_ci_writeback.models.writeback import WritebackPayload
from shared.logging.console import log

if TYPE_CHECKING:
    from shared.config.mirror_map import MirrorMap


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
    # Reverse sync (GitHub → GitCode)
    synced_github_comment_ids: list[str] = field(default_factory=list)
    gitcode_comment_ids_from_github: dict[str, str] = field(default_factory=dict)
    gitcode_review_comment_ids: list[str] = field(default_factory=list)
    synced_github_review_ids: list[str] = field(default_factory=list)
    # GitCode discussion resolved → last applied to GitHub (discussion_id → bool)
    gitcode_discussion_resolved: dict[str, bool] = field(default_factory=dict)
    # github review comment id → GraphQL thread node id (PRRT_…)
    github_review_thread_ids: dict[str, str] = field(default_factory=dict)
    # Edit/delete LWW meta: keys like "gc:123" / "gh:456"
    comment_sync_meta: dict[str, dict[str, str]] = field(default_factory=dict)
    last_synced_labels: list[str] = field(default_factory=list)
    cleaned_up: bool = False
    cleaned_up_at: str = ""
    # Permanent active-scan skip after GitCode/GitHub terminal state (merged/closed).
    inactive_skip: bool = False
    inactive_skip_reason: str = ""
    inactive_skip_at: str = ""


def _compact_terminal_sync_state(state: GitCodePRSyncState) -> None:
    """Drop heavy per-comment maps; keep terminal tombstone flags only."""
    state.synced_comment_ids = []
    state.github_comment_ids = {}
    state.github_review_comment_ids = []
    state.synced_github_comment_ids = []
    state.gitcode_comment_ids_from_github = {}
    state.gitcode_review_comment_ids = []
    state.synced_github_review_ids = []
    state.gitcode_discussion_resolved = {}
    state.github_review_thread_ids = {}
    state.comment_sync_meta = {}
    state.last_synced_labels = []


def _sync_state_has_heavy_maps(state: GitCodePRSyncState) -> bool:
    """True when any field cleared by ``_compact_terminal_sync_state`` is non-empty."""
    return bool(
        state.synced_comment_ids
        or state.github_comment_ids
        or state.github_review_comment_ids
        or state.synced_github_comment_ids
        or state.gitcode_comment_ids_from_github
        or state.gitcode_review_comment_ids
        or state.synced_github_review_ids
        or state.gitcode_discussion_resolved
        or state.github_review_thread_ids
        or state.comment_sync_meta
        or state.last_synced_labels
    )


@dataclass
class StatePruneStats:
    compacted_syncs: int = 0

    @property
    def any_changed(self) -> bool:
        return self.compacted_syncs > 0


@dataclass
class Bot2State:
    dedup: dict[str, DedupRecord] = field(default_factory=dict)
    pending: list[PendingWriteback] = field(default_factory=list)
    gitcode_sync: dict[str, GitCodePRSyncState] = field(default_factory=dict)


class StateStore:
    def __init__(self, path: Path, *, mirror_map: "MirrorMap | None" = None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._mirror_map = mirror_map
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
                synced_github_comment_ids=[
                    str(comment_id)
                    for comment_id in (value.get("synced_github_comment_ids") or [])
                ],
                gitcode_comment_ids_from_github={
                    str(github_id): str(gitcode_id)
                    for github_id, gitcode_id in (
                        value.get("gitcode_comment_ids_from_github") or {}
                    ).items()
                },
                gitcode_review_comment_ids=[
                    str(comment_id)
                    for comment_id in (value.get("gitcode_review_comment_ids") or [])
                ],
                synced_github_review_ids=[
                    str(review_id)
                    for review_id in (value.get("synced_github_review_ids") or [])
                ],
                gitcode_discussion_resolved={
                    str(disc_id): bool(resolved)
                    for disc_id, resolved in (
                        value.get("gitcode_discussion_resolved") or {}
                    ).items()
                },
                github_review_thread_ids={
                    str(comment_id): str(thread_id)
                    for comment_id, thread_id in (
                        value.get("github_review_thread_ids") or {}
                    ).items()
                    if str(thread_id or "").strip()
                },
                comment_sync_meta={
                    str(meta_key): {
                        str(k): str(v)
                        for k, v in (meta_val or {}).items()
                        if meta_val is not None
                    }
                    for meta_key, meta_val in (value.get("comment_sync_meta") or {}).items()
                    if isinstance(meta_val, dict)
                },
                last_synced_labels=list(value.get("last_synced_labels") or []),
                cleaned_up=bool(value.get("cleaned_up", False)),
                cleaned_up_at=str(value.get("cleaned_up_at") or ""),
                inactive_skip=bool(value.get("inactive_skip", False)),
                inactive_skip_reason=str(value.get("inactive_skip_reason") or ""),
                inactive_skip_at=str(value.get("inactive_skip_at") or ""),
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

    def canonicalize_all(self, *, dry_run: bool = False) -> dict[str, object]:
        """Move former-name keys to the current map names. ``dry_run`` does not write.

        Stop this process before a real write: Bot2 state has no flock.
        """
        stats: dict[str, object] = {
            "moved": 0,
            "collisions": 0,
            "unchanged": 0,
            "dry_run": dry_run,
        }
        should_save = False
        with self._lock:
            snapshot = copy.deepcopy(self._state) if dry_run else None
            seen: set[str] = set()
            for key in list(self._state.gitcode_sync):
                repo, sep, num_s = key.rpartition("#")
                if not sep:
                    stats["unchanged"] = int(stats["unchanged"]) + 1
                    continue
                mm = self._mirror_map
                if mm is None or not mm.involved_gitcode(repo):
                    stats["unchanged"] = int(stats["unchanged"]) + 1
                    continue
                identity = f"{mm.canonicalize_gitcode(repo)}#{num_s}"
                if identity in seen:
                    continue
                seen.add(identity)
                names = mm.lookup_names_gitcode(repo)
                present = [
                    f"{name}#{num_s}"
                    for name in names
                    if f"{name}#{num_s}" in self._state.gitcode_sync
                ]
                if identity in self._state.gitcode_sync and any(
                    item != identity for item in present
                ):
                    log(
                        "bot2",
                        f"rename_collision gitcode_sync {identity} and {present[0]}; "
                        "keeping both",
                    )
                    stats["collisions"] = int(stats["collisions"]) + 1
                    continue
                before = set(self._state.gitcode_sync)
                self._resolve_gitcode_pr_key(key)
                after = set(self._state.gitcode_sync)
                if before != after:
                    stats["moved"] = int(stats["moved"]) + 1
                else:
                    stats["unchanged"] = int(stats["unchanged"]) + 1
            self._canonicalize_dedup_unlocked(stats)
            if dry_run:
                self._state = snapshot  # type: ignore[assignment]
                return stats
            should_save = int(stats["moved"]) > 0
        if should_save:
            self.save()
        return stats

    def _canonicalize_dedup_unlocked(self, stats: dict[str, object]) -> None:
        mm = self._mirror_map
        if mm is None:
            return
        seen: set[str] = set()
        for key in list(self._state.dedup):
            repo, sep, rest = key.partition("#")
            if not sep or not mm.involved_github(repo):
                continue
            canonical = f"{mm.canonicalize_github(repo)}#{rest}"
            if canonical in seen:
                continue
            seen.add(canonical)
            aliases = [
                f"{name}#{rest}"
                for name in mm.lookup_names_github(repo)
                if f"{name}#{rest}" in self._state.dedup
            ]
            if not aliases:
                continue
            if canonical in self._state.dedup and any(
                item != canonical for item in aliases
            ):
                stats["collisions"] = int(stats["collisions"]) + 1
                continue
            found = aliases[0]
            if found == canonical:
                continue
            record = self._state.dedup.pop(found)
            record.key = canonical
            record.github_repo = mm.canonicalize_github(repo)
            self._state.dedup[canonical] = record
            stats["moved"] = int(stats["moved"]) + 1
            log("bot2", f"renamed dedup {found} -> {canonical}")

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

    def _resolve_gitcode_pr_key(self, gitcode_pr_key: str) -> str:
        mm = self._mirror_map
        repo, sep, number = gitcode_pr_key.rpartition("#")
        if not sep or mm is None or not mm.involved_gitcode(repo):
            return gitcode_pr_key
        names = mm.lookup_names_gitcode(repo)
        canonical_key = f"{names[0]}#{number}"
        found = [
            f"{name}#{number}"
            for name in names
            if f"{name}#{number}" in self._state.gitcode_sync
        ]
        if not found:
            return canonical_key
        if canonical_key in self._state.gitcode_sync and any(
            key != canonical_key for key in found
        ):
            log(
                "bot2",
                f"rename_collision gitcode_sync {canonical_key} and {found[0]}; "
                "keeping both",
            )
            return canonical_key
        found_key = found[0]
        if found_key != canonical_key:
            self._state.gitcode_sync[canonical_key] = self._state.gitcode_sync.pop(
                found_key
            )
            log("bot2", f"renamed gitcode_sync {found_key} -> {canonical_key}")
        return canonical_key

    def _gitcode_sync_get(self, gitcode_pr_key: str) -> Optional[GitCodePRSyncState]:
        return self._state.gitcode_sync.get(self._resolve_gitcode_pr_key(gitcode_pr_key))

    def _gitcode_sync_ensure(self, gitcode_pr_key: str) -> GitCodePRSyncState:
        key = self._resolve_gitcode_pr_key(gitcode_pr_key)
        return self._state.gitcode_sync.setdefault(key, GitCodePRSyncState())

    def _dedup_keys(self, payload: WritebackPayload) -> tuple[str, ...]:
        mm = self._mirror_map
        if mm is None or not mm.involved_github(payload.github_repo):
            return (self.dedup_key(payload),)
        keys: list[str] = []
        for name in mm.lookup_names_github(payload.github_repo):
            keys.append(
                self.dedup_key(
                    WritebackPayload(
                        github_repo=name,
                        github_pr=payload.github_pr,
                        head_sha=payload.head_sha,
                        status=payload.status,
                        gitcode_comment_id=payload.gitcode_comment_id,
                    )
                )
            )
        return tuple(keys)

    def get_synced_comment_ids(self, gitcode_pr_key: str) -> set[str]:
        with self._lock:
            state = self._gitcode_sync_get(gitcode_pr_key)
            if state is None:
                return set()
            return set(state.synced_comment_ids)

    def get_last_synced_labels(self, gitcode_pr_key: str) -> tuple[str, ...]:
        with self._lock:
            state = self._gitcode_sync_get(gitcode_pr_key)
            if state is None:
                return ()
            return tuple(state.last_synced_labels)

    def mark_labels_synced(self, gitcode_pr_key: str, labels: tuple[str, ...]) -> None:
        with self._lock:
            state = self._gitcode_sync_ensure(gitcode_pr_key)
            state.last_synced_labels = list(labels)

    def get_github_comment_id(self, gitcode_pr_key: str, gitcode_comment_id: str) -> Optional[int]:
        with self._lock:
            state = self._gitcode_sync_get(gitcode_pr_key)
            if state is None:
                return None
            value = state.github_comment_ids.get(str(gitcode_comment_id))
            return int(value) if value is not None else None

    def is_github_review_comment(self, gitcode_pr_key: str, gitcode_comment_id: str) -> bool:
        with self._lock:
            state = self._gitcode_sync_get(gitcode_pr_key)
            if state is None:
                return False
            gc_id = str(gitcode_comment_id)
            if gc_id in set(state.github_review_comment_ids):
                return True
            # Reverse-synced review comments store github ids in gitcode_review_comment_ids.
            review_github_ids = set(state.gitcode_review_comment_ids)
            for github_id, mapped_gc in state.gitcode_comment_ids_from_github.items():
                if str(mapped_gc) == gc_id and str(github_id) in review_github_ids:
                    return True
            return False

    def mark_github_comment_id(
        self,
        gitcode_pr_key: str,
        gitcode_comment_id: str,
        github_comment_id: int,
        *,
        kind: str = "issue",
    ) -> None:
        with self._lock:
            state = self._gitcode_sync_ensure(gitcode_pr_key)
            state.github_comment_ids[str(gitcode_comment_id)] = int(github_comment_id)
            if kind == "review" and str(gitcode_comment_id) not in state.github_review_comment_ids:
                state.github_review_comment_ids.append(str(gitcode_comment_id))

    def mark_comment_synced(self, gitcode_pr_key: str, comment_id: str) -> None:
        with self._lock:
            state = self._gitcode_sync_ensure(gitcode_pr_key)
            if comment_id not in state.synced_comment_ids:
                state.synced_comment_ids.append(comment_id)

    def get_synced_github_comment_ids(self, gitcode_pr_key: str) -> set[str]:
        with self._lock:
            state = self._gitcode_sync_get(gitcode_pr_key)
            if state is None:
                return set()
            return set(state.synced_github_comment_ids)

    def get_gitcode_comment_id_from_github(
        self, gitcode_pr_key: str, github_comment_id: str | int
    ) -> Optional[str]:
        with self._lock:
            state = self._gitcode_sync_get(gitcode_pr_key)
            if state is None:
                return None
            value = state.gitcode_comment_ids_from_github.get(str(github_comment_id))
            return str(value) if value is not None else None

    def is_gitcode_review_comment_from_github(
        self, gitcode_pr_key: str, github_comment_id: str | int
    ) -> bool:
        with self._lock:
            state = self._gitcode_sync_get(gitcode_pr_key)
            if state is None:
                return False
            return str(github_comment_id) in set(state.gitcode_review_comment_ids)

    def mark_gitcode_comment_from_github(
        self,
        gitcode_pr_key: str,
        github_comment_id: str | int,
        gitcode_comment_id: str,
        *,
        kind: str = "issue",
    ) -> None:
        github_id = str(github_comment_id)
        with self._lock:
            state = self._gitcode_sync_ensure(gitcode_pr_key)
            state.gitcode_comment_ids_from_github[github_id] = str(gitcode_comment_id)
            if github_id not in state.synced_github_comment_ids:
                state.synced_github_comment_ids.append(github_id)
            if kind == "review" and github_id not in state.gitcode_review_comment_ids:
                state.gitcode_review_comment_ids.append(github_id)

    def get_synced_github_review_ids(self, gitcode_pr_key: str) -> set[str]:
        with self._lock:
            state = self._gitcode_sync_get(gitcode_pr_key)
            if state is None:
                return set()
            return set(state.synced_github_review_ids)

    def mark_github_review_synced(
        self,
        gitcode_pr_key: str,
        github_review_id: str | int,
        gitcode_comment_id: str,
    ) -> None:
        review_id = str(github_review_id)
        with self._lock:
            state = self._gitcode_sync_ensure(gitcode_pr_key)
            if review_id not in state.synced_github_review_ids:
                state.synced_github_review_ids.append(review_id)
            # Namespace review submissions so they don't collide with comment ids.
            state.gitcode_comment_ids_from_github[f"review:{review_id}"] = str(
                gitcode_comment_id
            )

    def get_discussion_resolved(
        self, gitcode_pr_key: str, discussion_id: str
    ) -> Optional[bool]:
        with self._lock:
            state = self._gitcode_sync_get(gitcode_pr_key)
            if state is None:
                return None
            key = str(discussion_id)
            if key not in state.gitcode_discussion_resolved:
                return None
            return bool(state.gitcode_discussion_resolved[key])

    def set_discussion_resolved(
        self, gitcode_pr_key: str, discussion_id: str, resolved: bool
    ) -> None:
        with self._lock:
            state = self._gitcode_sync_ensure(gitcode_pr_key)
            state.gitcode_discussion_resolved[str(discussion_id)] = bool(resolved)

    def get_github_review_thread_id(
        self, gitcode_pr_key: str, github_comment_id: str | int
    ) -> Optional[str]:
        with self._lock:
            state = self._gitcode_sync_get(gitcode_pr_key)
            if state is None:
                return None
            value = state.github_review_thread_ids.get(str(github_comment_id))
            return str(value) if value else None

    def set_github_review_thread_id(
        self,
        gitcode_pr_key: str,
        github_comment_id: str | int,
        thread_id: str,
    ) -> None:
        tid = str(thread_id or "").strip()
        if not tid:
            return
        with self._lock:
            state = self._gitcode_sync_ensure(gitcode_pr_key)
            state.github_review_thread_ids[str(github_comment_id)] = tid

    def remap_gitcode_id_from_github(
        self,
        gitcode_pr_key: str,
        *,
        github_comment_id: str | int,
        old_gitcode_comment_id: str,
        new_gitcode_comment_id: str,
    ) -> None:
        """Rewrite reverse map + meta when a discussion hash is resolved to note_id."""
        old_id = str(old_gitcode_comment_id).strip()
        new_id = str(new_gitcode_comment_id).strip()
        if not old_id or not new_id or old_id == new_id:
            return
        github_id = str(github_comment_id)
        with self._lock:
            state = self._gitcode_sync_ensure(gitcode_pr_key)
            state.gitcode_comment_ids_from_github[github_id] = new_id
            mapped_gh = state.github_comment_ids.pop(old_id, None)
            if mapped_gh is not None:
                state.github_comment_ids[new_id] = mapped_gh
            if old_id in state.synced_comment_ids:
                state.synced_comment_ids = [
                    new_id if x == old_id else x for x in state.synced_comment_ids
                ]
            if old_id in state.github_review_comment_ids:
                state.github_review_comment_ids = [
                    new_id if x == old_id else x for x in state.github_review_comment_ids
                ]
            old_meta = state.comment_sync_meta.pop(self.meta_key("gc", old_id), None)
            if old_meta is not None:
                updated = dict(old_meta)
                updated["peer_gc"] = new_id
                state.comment_sync_meta[self.meta_key("gc", new_id)] = updated
                gh_meta = state.comment_sync_meta.get(self.meta_key("gh", github_id))
                if gh_meta is not None:
                    gh_meta["peer_gc"] = new_id

    @staticmethod
    def meta_key(side: str, comment_id: str | int) -> str:
        return f"{side}:{comment_id}"

    def set_comment_sync_meta(
        self,
        gitcode_pr_key: str,
        *,
        gitcode_comment_id: str,
        github_comment_id: str | int,
        body_hash: str,
        last_write_source: str,
        last_write_at: str,
        kind: str = "issue",
    ) -> None:
        gc_key = self.meta_key("gc", gitcode_comment_id)
        gh_key = self.meta_key("gh", github_comment_id)
        payload = {
            "peer_gc": str(gitcode_comment_id),
            "peer_gh": str(github_comment_id),
            "body_hash": body_hash,
            "last_write_source": last_write_source,
            "last_write_at": last_write_at,
            "kind": kind,
        }
        with self._lock:
            state = self._gitcode_sync_ensure(gitcode_pr_key)
            state.comment_sync_meta[gc_key] = dict(payload)
            state.comment_sync_meta[gh_key] = dict(payload)

    def get_comment_sync_meta(
        self, gitcode_pr_key: str, side: str, comment_id: str | int
    ) -> Optional[dict[str, str]]:
        key = self.meta_key(side, comment_id)
        with self._lock:
            state = self._gitcode_sync_get(gitcode_pr_key)
            if state is None:
                return None
            raw = state.comment_sync_meta.get(key)
            return dict(raw) if raw else None

    def clear_comment_pair(
        self,
        gitcode_pr_key: str,
        *,
        gitcode_comment_id: Optional[str] = None,
        github_comment_id: Optional[str | int] = None,
    ) -> None:
        """Remove id maps + meta for a mirrored pair (after delete sync)."""
        with self._lock:
            state = self._gitcode_sync_get(gitcode_pr_key)
            if state is None:
                return
            gc_id = str(gitcode_comment_id) if gitcode_comment_id is not None else ""
            gh_id = str(github_comment_id) if github_comment_id is not None else ""
            if not gc_id and gh_id:
                gc_id = str(state.gitcode_comment_ids_from_github.get(gh_id) or "")
                if not gc_id:
                    for gcid, mapped_gh in state.github_comment_ids.items():
                        if str(mapped_gh) == gh_id:
                            gc_id = str(gcid)
                            break
            if not gh_id and gc_id:
                mapped = state.github_comment_ids.get(gc_id)
                if mapped is not None:
                    gh_id = str(mapped)
                else:
                    for ghid, mapped_gc in state.gitcode_comment_ids_from_github.items():
                        if str(mapped_gc) == gc_id:
                            gh_id = str(ghid)
                            break
            if gc_id:
                state.github_comment_ids.pop(gc_id, None)
                if gc_id in state.synced_comment_ids:
                    state.synced_comment_ids = [x for x in state.synced_comment_ids if x != gc_id]
                if gc_id in state.github_review_comment_ids:
                    state.github_review_comment_ids = [
                        x for x in state.github_review_comment_ids if x != gc_id
                    ]
                state.comment_sync_meta.pop(self.meta_key("gc", gc_id), None)
            if gh_id:
                state.gitcode_comment_ids_from_github.pop(gh_id, None)
                if gh_id in state.synced_github_comment_ids:
                    state.synced_github_comment_ids = [
                        x for x in state.synced_github_comment_ids if x != gh_id
                    ]
                if gh_id in state.gitcode_review_comment_ids:
                    state.gitcode_review_comment_ids = [
                        x for x in state.gitcode_review_comment_ids if x != gh_id
                    ]
                state.comment_sync_meta.pop(self.meta_key("gh", gh_id), None)

    def find_gitcode_id_for_github_comment(
        self, gitcode_pr_key: str, github_comment_id: int | str
    ) -> Optional[str]:
        """Resolve a GitHub comment id to a GitCode id (forward map or reverse map)."""
        github_id = str(github_comment_id)
        with self._lock:
            state = self._gitcode_sync_get(gitcode_pr_key)
            if state is None:
                return None
            mapped = state.gitcode_comment_ids_from_github.get(github_id)
            if mapped is not None:
                return str(mapped)
            target = int(github_comment_id)
            for gitcode_id, mapped_github_id in state.github_comment_ids.items():
                if int(mapped_github_id) == target:
                    return str(gitcode_id)
            return None

    def find_github_id_for_gitcode_comment(
        self, gitcode_pr_key: str, gitcode_comment_id: str | int
    ) -> Optional[int]:
        """Resolve a GitCode comment id to a GitHub id (either map direction)."""
        gc_id = str(gitcode_comment_id)
        with self._lock:
            state = self._gitcode_sync_get(gitcode_pr_key)
            if state is None:
                return None
            mapped = state.github_comment_ids.get(gc_id)
            if mapped is not None:
                return int(mapped)
            for github_id, value in state.gitcode_comment_ids_from_github.items():
                if str(value) == gc_id:
                    return int(github_id)
            return None

    def list_probe_github_comment_ids(self, gitcode_pr_key: str) -> dict[str, int]:
        with self._lock:
            state = self._gitcode_sync_get(gitcode_pr_key)
            if state is None:
                return {}
            return dict(state.github_comment_ids)

    def list_probe_github_review_comment_ids(self, gitcode_pr_key: str) -> set[str]:
        with self._lock:
            state = self._gitcode_sync_get(gitcode_pr_key)
            if state is None:
                return set()
            return set(state.github_review_comment_ids)

    def clear_probe_comment_record(self, gitcode_pr_key: str, gitcode_comment_id: str) -> Optional[int]:
        """Drop probe sync/dedup state for one GitCode comment; return mapped GitHub id."""
        comment_id = str(gitcode_comment_id)
        github_comment_id: Optional[int] = None
        suffix = f"@gc-comment-{comment_id}"
        with self._lock:
            state = self._gitcode_sync_get(gitcode_pr_key)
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
            state = self._gitcode_sync_get(gitcode_pr_key)
            return bool(state and state.cleaned_up)

    def mark_cleaned_up(self, gitcode_pr_key: str, *, cleaned_up_at: str) -> None:
        with self._lock:
            state = self._gitcode_sync_ensure(gitcode_pr_key)
            state.cleaned_up = True
            state.cleaned_up_at = cleaned_up_at
            # Cleanup is done; drop comment maps. Keep cleaned_up tombstone for
            # idempotent skip (webhook/targeted paths must honor is_cleaned_up).
            _compact_terminal_sync_state(state)

    def is_inactive_skip(self, gitcode_pr_key: str) -> bool:
        with self._lock:
            state = self._gitcode_sync_get(gitcode_pr_key)
            return bool(state and state.inactive_skip)

    def inactive_skip_reason(self, gitcode_pr_key: str) -> str:
        with self._lock:
            state = self._gitcode_sync_get(gitcode_pr_key)
            return str(state.inactive_skip_reason) if state else ""

    def mark_inactive_skip(
        self,
        gitcode_pr_key: str,
        *,
        reason: str,
        skipped_at: str,
    ) -> None:
        with self._lock:
            state = self._gitcode_sync_ensure(gitcode_pr_key)
            state.inactive_skip = True
            state.inactive_skip_reason = str(reason or "").strip() or "terminal"
            state.inactive_skip_at = skipped_at
            # Do NOT compact maps here: webhook/targeted paths may still need
            # synced_* / comment_sync_meta if a late event arrives.

    def clear_inactive_skip(self, gitcode_pr_key: str) -> None:
        with self._lock:
            state = self._gitcode_sync_get(gitcode_pr_key)
            if state is None:
                return
            state.inactive_skip = False
            state.inactive_skip_reason = ""
            state.inactive_skip_at = ""

    def prune_stale_state(
        self,
        *,
        retention_days: int,
        now: Optional[object] = None,
    ) -> StatePruneStats:
        """Compact fat ``cleaned_up`` tombstones in place; never delete the row.

        Keeping a skinny ``cleaned_up=True`` entry forever lets webhook/targeted
        paths keep skipping closed mirrors. ``inactive_skip`` / ``dedup`` are
        untouched. ``retention_days <= 0`` disables this pass (``now`` unused,
        kept for call-site compatibility).
        """
        _ = now
        stats = StatePruneStats()
        if int(retention_days) <= 0:
            return stats

        with self._lock:
            for state in self._state.gitcode_sync.values():
                if not state.cleaned_up:
                    continue
                if _sync_state_has_heavy_maps(state):
                    _compact_terminal_sync_state(state)
                    stats.compacted_syncs += 1
        return stats

    def list_tracked_gitcode_pr_numbers(
        self,
        gitcode_owner: str,
        gitcode_repo: str,
        include_cleaned: bool = False,
    ) -> list[int]:
        mm = self._mirror_map
        full = f"{gitcode_owner}/{gitcode_repo}"
        if mm is not None and mm.involved_gitcode(full):
            prefixes = tuple(f"{name}#" for name in mm.lookup_names_gitcode(full))
        else:
            prefixes = (f"{full}#",)
        numbers: list[int] = []
        with self._lock:
            for key, state in self._state.gitcode_sync.items():
                if not key.startswith(prefixes):
                    continue
                if not include_cleaned and state.cleaned_up:
                    continue
                if state.inactive_skip:
                    continue
                try:
                    numbers.append(int(key.rsplit("#", 1)[-1]))
                except ValueError:
                    continue
        return sorted(set(numbers))

    def is_duplicate(self, payload: WritebackPayload) -> bool:
        with self._lock:
            return any(key in self._state.dedup for key in self._dedup_keys(payload))

    def mark_written(self, payload: WritebackPayload, *, written_at: str) -> None:
        keys = self._dedup_keys(payload)
        canonical_key = keys[0]
        mm = self._mirror_map
        github_repo = (
            mm.canonicalize_github(payload.github_repo)
            if mm is not None
            else payload.github_repo
        )
        with self._lock:
            for key in keys[1:]:
                self._state.dedup.pop(key, None)
            self._state.dedup[canonical_key] = DedupRecord(
                key=canonical_key,
                github_repo=github_repo,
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
        max_attempts: int = 10,
    ) -> bool:
        """Queue or bump a pending writeback.

        Returns ``False`` when the item is abandoned after ``max_attempts``.
        """
        keys = set(self._dedup_keys(payload))
        with self._lock:
            for item in self._state.pending:
                if self._pending_key(item) not in keys:
                    continue
                item.attempts += 1
                item.last_error = error
                if max_attempts > 0 and item.attempts >= max_attempts:
                    self._state.pending = [
                        x for x in self._state.pending if self._pending_key(x) not in keys
                    ]
                    return False
                return True
            if max_attempts > 0 and max_attempts <= 1:
                # First failure already at/over limit — do not enqueue.
                return False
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
            return True

    def remove_pending(self, payload: WritebackPayload) -> None:
        keys = set(self._dedup_keys(payload))
        with self._lock:
            self._state.pending = [
                item for item in self._state.pending if self._pending_key(item) not in keys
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

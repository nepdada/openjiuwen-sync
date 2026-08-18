from pathlib import Path

from bot0_gitcode_sync.state.store import StateStore, SyncRecord
from shared.config.mirror_map import MirrorMap, MirrorTarget
from shared.config.repo_aliases import build_repo_aliases


def _renamed_map() -> MirrorMap:
    entries = {
        "gh/new": MirrorTarget("gc", "new"),
        "gh/other": MirrorTarget("gc", "other"),
    }
    return MirrorMap(
        entries=entries,
        aliases=build_repo_aliases(
            entries=entries,
            default=None,
            raw="gh/old=gh/new gc/old=gc/new",
        ),
    )


def test_processed_key_migrates_former_gitcode_repo(tmp_path: Path) -> None:
    sha = "abc123def4567890abcdef1234567890abcdef12"
    old_key = StateStore.dedup_key(repo="gc/old", mr_id=1, merge_sha=sha)
    new_key = StateStore.dedup_key(repo="gc/new", mr_id=1, merge_sha=sha)
    path = tmp_path / "bot0-state.json"
    store = StateStore(path, mirror_map=_renamed_map())
    store.mark_processed(
        old_key,
        SyncRecord(
            repo="gc/old",
            mr_id=1,
            merge_sha=sha,
            target_branch="develop",
            github_push_sha=sha,
            github_repo="gh/old",
            github_pr=42,
            processed_at="2026-06-16T10:00:00+00:00",
        ),
    )
    assert store.is_processed(new_key) is True
    record = store.get_record(new_key)
    assert record is not None
    assert record.repo == "gc/new"
    assert record.github_repo == "gh/new"
    assert store.is_processed(old_key) is True
    raw = path.read_text(encoding="utf-8")
    assert new_key in raw
    assert old_key not in raw


def test_uninvolved_processed_key_unchanged(tmp_path: Path) -> None:
    sha = "abc123def4567890abcdef1234567890abcdef12"
    key = StateStore.dedup_key(repo="gc/other", mr_id=2, merge_sha=sha)
    store = StateStore(tmp_path / "bot0-state.json", mirror_map=_renamed_map())
    store.mark_processed(
        key,
        SyncRecord(
            repo="gc/other",
            mr_id=2,
            merge_sha=sha,
            target_branch="develop",
            github_push_sha=sha,
            github_repo="gh/other",
            github_pr=7,
            processed_at="2026-06-16T10:00:00+00:00",
        ),
    )
    assert store.is_processed(key) is True
    assert store.get_record(key) is not None
    assert store.get_record(key).repo == "gc/other"  # type: ignore[union-attr]


def test_canonicalize_all_dry_run_then_write(tmp_path: Path) -> None:
    sha = "abc123def4567890abcdef1234567890abcdef12"
    old_key = StateStore.dedup_key(repo="gc/old", mr_id=1, merge_sha=sha)
    new_key = StateStore.dedup_key(repo="gc/new", mr_id=1, merge_sha=sha)
    other_key = StateStore.dedup_key(repo="gc/other", mr_id=2, merge_sha=sha)
    path = tmp_path / "bot0-state.json"
    path.write_text(
        f"""
{{
  "processed": {{
    "{old_key}": {{
      "repo": "gc/old",
      "mr_id": 1,
      "merge_sha": "{sha}",
      "target_branch": "develop",
      "github_push_sha": "{sha}",
      "github_repo": "gh/old",
      "github_pr": 42,
      "processed_at": "2026-06-16T10:00:00+00:00",
      "duration_seconds": 0.0
    }},
    "{other_key}": {{
      "repo": "gc/other",
      "mr_id": 2,
      "merge_sha": "{sha}",
      "target_branch": "develop",
      "github_push_sha": "{sha}",
      "github_repo": "gh/other",
      "github_pr": 7,
      "processed_at": "2026-06-16T10:00:00+00:00",
      "duration_seconds": 0.0
    }}
  }},
  "native_exports": {{}},
  "comment_sync_jobs": {{}}
}}
""".strip(),
        encoding="utf-8",
    )
    store = StateStore(path, mirror_map=_renamed_map())
    preview = store.canonicalize_all(dry_run=True)
    assert preview["moved"] == 1
    assert preview["dry_run"] is True
    on_disk = path.read_text(encoding="utf-8")
    assert old_key in on_disk
    assert new_key not in on_disk

    written = store.canonicalize_all(dry_run=False)
    assert written["moved"] == 1
    on_disk = path.read_text(encoding="utf-8")
    assert new_key in on_disk
    assert old_key not in on_disk
    assert other_key in on_disk

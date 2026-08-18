from pathlib import Path

from bot2_ci_writeback.models.ci_state import CIStatus
from bot2_ci_writeback.models.writeback import WritebackPayload
from bot2_ci_writeback.state.store import StateStore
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


def test_gitcode_pr_key_migrates_without_dropping_comment_ids(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text(
        """
{
  "dedup": {},
  "pending": [],
  "gitcode_sync": {
    "gc/old#10": {
      "synced_comment_ids": ["c1"],
      "github_comment_ids": {"c1": 99}
    }
  }
}
""".strip(),
        encoding="utf-8",
    )
    store = StateStore(path, mirror_map=_renamed_map())
    new_key = StateStore.gitcode_pr_key("gc", "new", 10)
    old_key = StateStore.gitcode_pr_key("gc", "old", 10)
    assert store.get_synced_comment_ids(new_key) == {"c1"}
    assert store.get_github_comment_id(new_key, "c1") == 99
    assert store.get_synced_comment_ids(old_key) == {"c1"}
    store.mark_comment_synced(new_key, "c2")
    assert "c1" in store.get_synced_comment_ids(new_key)
    assert "c2" in store.get_synced_comment_ids(new_key)
    assert old_key not in store._state.gitcode_sync
    assert new_key in store._state.gitcode_sync


def test_uninvolved_gitcode_pr_key_unchanged(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json", mirror_map=_renamed_map())
    key = StateStore.gitcode_pr_key("gc", "other", 2)
    store.mark_comment_synced(key, "c9")
    assert store.get_synced_comment_ids(key) == {"c9"}
    assert key in store._state.gitcode_sync


def test_dedup_key_matches_former_github_repo(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json", mirror_map=_renamed_map())
    old_payload = WritebackPayload(
        github_repo="gh/old",
        github_pr=1,
        head_sha="abc",
        status=CIStatus.SUCCESSFUL,
        comment_body="html",
    )
    new_payload = WritebackPayload(
        github_repo="gh/new",
        github_pr=1,
        head_sha="abc",
        status=CIStatus.SUCCESSFUL,
        comment_body="html",
    )
    store.mark_written(old_payload, written_at="2026-01-01T00:00:00Z")
    assert store.is_duplicate(new_payload) is True


def test_canonicalize_all_dry_run_then_write(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text(
        """
{
  "dedup": {},
  "pending": [],
  "gitcode_sync": {
    "gc/old#10": {
      "synced_comment_ids": ["c1"],
      "github_comment_ids": {"c1": 99}
    },
    "gc/other#2": {
      "synced_comment_ids": ["c9"],
      "github_comment_ids": {}
    }
  }
}
""".strip(),
        encoding="utf-8",
    )
    store = StateStore(path, mirror_map=_renamed_map())
    preview = store.canonicalize_all(dry_run=True)
    assert preview["moved"] == 1
    assert preview["dry_run"] is True
    assert "gc/old#10" in store._state.gitcode_sync
    assert "gc/new#10" not in store._state.gitcode_sync
    raw = path.read_text(encoding="utf-8")
    assert '"gc/old#10"' in raw

    written = store.canonicalize_all(dry_run=False)
    assert written["moved"] == 1
    assert "gc/new#10" in store._state.gitcode_sync
    assert "gc/old#10" not in store._state.gitcode_sync
    raw = path.read_text(encoding="utf-8")
    assert '"gc/new#10"' in raw
    assert '"gc/old#10"' not in raw
    assert '"gc/other#2"' in raw

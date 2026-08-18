import json
from pathlib import Path

from bot1_pr_mirror.models.state import MirrorSyncRecord, PendingPR
from bot1_pr_mirror.state import JsonFileStateStore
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


def test_get_sync_migrates_former_github_key(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text(
        """
{
  "version": 1,
  "deliveries": {},
  "syncs": {
    "gh/old#1": {
      "state_key": "gh/old#1",
      "github_pr": 1,
      "github_repo": "gh/old",
      "mirror_branch": "github-pr-1",
      "gitcode_owner": "gc",
      "gitcode_repo": "old"
    }
  },
  "pending_prs": {}
}
""".strip(),
        encoding="utf-8",
    )
    store = JsonFileStateStore(path, mirror_map=_renamed_map())
    found = store.get_sync("gh/new#1")
    assert found is not None
    assert found.github_repo == "gh/new"
    assert found.state_key == "gh/new#1"
    assert found.gitcode_repo == "new"
    assert store.find_by_github_pr("gh/old", 1) is not None
    raw = path.read_text(encoding="utf-8")
    assert "gh/new#1" in raw
    assert '"gh/old#1"' not in raw


def test_list_active_syncs_migrates_former_github_key(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text(
        """
{
  "version": 1,
  "deliveries": {},
  "syncs": {
    "gh/old#1": {
      "state_key": "gh/old#1",
      "github_pr": 1,
      "github_repo": "gh/old",
      "mirror_branch": "github-pr-1",
      "gitcode_owner": "gc",
      "gitcode_repo": "old",
      "status": "active"
    }
  },
  "pending_prs": {}
}
""".strip(),
        encoding="utf-8",
    )
    store = JsonFileStateStore(path, mirror_map=_renamed_map())
    records = store.list_active_syncs()
    assert len(records) == 1
    assert records[0].github_repo == "gh/new"
    assert records[0].state_key == "gh/new#1"
    raw = path.read_text(encoding="utf-8")
    assert "gh/new#1" in raw
    assert '"gh/old#1"' not in raw


def test_list_active_syncs_skips_rewrite_when_key_already_canonical(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    sparse = {
        "state_key": "gh/new#1",
        "github_pr": 1,
        "github_repo": "gh/new",
        "mirror_branch": "github-pr-1",
        "gitcode_owner": "gc",
        "gitcode_repo": "new",
        "status": "active",
    }
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "deliveries": {},
                "syncs": {"gh/new#1": sparse},
                "pending_prs": {},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    before = path.read_text(encoding="utf-8")
    store = JsonFileStateStore(path, mirror_map=_renamed_map())
    records = store.list_active_syncs()
    assert len(records) == 1
    assert records[0].github_repo == "gh/new"
    after = path.read_text(encoding="utf-8")
    assert after == before
    raw = json.loads(after)
    assert "bot2" not in raw["syncs"]["gh/new#1"]
    assert "snapshots" not in raw["syncs"]["gh/new#1"]


def test_list_pending_prs_migrates_former_github_key(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text(
        """
{
  "version": 1,
  "deliveries": {},
  "syncs": {},
  "pending_prs": {
    "gh/old#3": {
      "state_key": "gh/old#3",
      "github_repo": "gh/old",
      "github_pr": 3,
      "head_repo": "fork/x",
      "head_ref": "feature",
      "head_sha": "abc",
      "base_repo": "gh/old",
      "base_ref": "main",
      "base_sha": "def",
      "pr_title": "t",
      "pr_url": "https://github.com/gh/old/pull/3",
      "last_action": "opened",
      "queued_at": "2026-01-01T00:00:00+00:00",
      "updated_at": "2026-01-01T00:00:00+00:00"
    }
  }
}
""".strip(),
        encoding="utf-8",
    )
    store = JsonFileStateStore(path, mirror_map=_renamed_map())
    pending = store.list_pending_prs()
    assert len(pending) == 1
    assert pending[0].github_repo == "gh/new"
    assert pending[0].state_key == "gh/new#3"
    raw = path.read_text(encoding="utf-8")
    assert "gh/new#3" in raw
    assert '"gh/old#3"' not in raw


def test_uninvolved_sync_is_not_rewritten(tmp_path: Path) -> None:
    store = JsonFileStateStore(tmp_path / "state.json", mirror_map=_renamed_map())
    record = MirrorSyncRecord(
        state_key="gh/other#2",
        github_pr=2,
        github_repo="gh/other",
        mirror_branch="github-pr-2",
        base_branch="main",
        gitcode_owner="gc",
        gitcode_repo="other",
    )
    store.upsert_sync(record)
    found = store.get_sync("gh/other#2")
    assert found is not None
    assert found.github_repo == "gh/other"
    assert found.state_key == "gh/other#2"


def test_pending_pr_migrates_former_github_key(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text(
        """
{
  "version": 1,
  "deliveries": {},
  "syncs": {},
  "pending_prs": {
    "gh/old#3": {
      "state_key": "gh/old#3",
      "github_repo": "gh/old",
      "github_pr": 3,
      "head_repo": "fork/x",
      "head_ref": "feature",
      "head_sha": "abc",
      "base_repo": "gh/old",
      "base_ref": "main",
      "base_sha": "def",
      "pr_title": "t",
      "pr_url": "https://github.com/gh/old/pull/3",
      "last_action": "opened",
      "queued_at": "2026-01-01T00:00:00+00:00",
      "updated_at": "2026-01-01T00:00:00+00:00"
    }
  }
}
""".strip(),
        encoding="utf-8",
    )
    store = JsonFileStateStore(path, mirror_map=_renamed_map())
    found = store.get_pending_pr("gh/new#3")
    assert found is not None
    assert found.github_repo == "gh/new"
    assert found.state_key == "gh/new#3"
    assert found.base_repo == "gh/new"
    assert store.get_pending_pr("gh/old#3") is not None
    store.remove_pending_pr("gh/new#3")
    assert store.get_pending_pr("gh/old#3") is None


def test_canonicalize_all_dry_run_then_write(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text(
        """
{
  "version": 1,
  "deliveries": {},
  "syncs": {
    "gh/old#1": {
      "state_key": "gh/old#1",
      "github_pr": 1,
      "github_repo": "gh/old",
      "mirror_branch": "github-pr-1",
      "gitcode_owner": "gc",
      "gitcode_repo": "old"
    },
    "gh/other#2": {
      "state_key": "gh/other#2",
      "github_pr": 2,
      "github_repo": "gh/other",
      "mirror_branch": "github-pr-2",
      "gitcode_owner": "gc",
      "gitcode_repo": "other"
    }
  },
  "pending_prs": {}
}
""".strip(),
        encoding="utf-8",
    )
    store = JsonFileStateStore(path, mirror_map=_renamed_map())
    preview = store.canonicalize_all(dry_run=True)
    assert preview["dry_run"] is True
    assert preview["moved"] == 1
    assert preview["collisions"] == 0
    raw = path.read_text(encoding="utf-8")
    assert '"gh/old#1"' in raw
    assert '"gh/new#1"' not in raw

    written = store.canonicalize_all(dry_run=False)
    assert written["dry_run"] is False
    assert written["moved"] == 1
    raw = path.read_text(encoding="utf-8")
    assert '"gh/new#1"' in raw
    assert '"gh/old#1"' not in raw
    assert '"gh/other#2"' in raw


def test_canonicalize_all_collision_keeps_both(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text(
        """
{
  "version": 1,
  "deliveries": {},
  "syncs": {
    "gh/old#1": {
      "state_key": "gh/old#1",
      "github_pr": 1,
      "github_repo": "gh/old",
      "mirror_branch": "github-pr-1",
      "gitcode_owner": "gc",
      "gitcode_repo": "old"
    },
    "gh/new#1": {
      "state_key": "gh/new#1",
      "github_pr": 1,
      "github_repo": "gh/new",
      "mirror_branch": "github-pr-1",
      "gitcode_owner": "gc",
      "gitcode_repo": "new"
    }
  },
  "pending_prs": {}
}
""".strip(),
        encoding="utf-8",
    )
    store = JsonFileStateStore(path, mirror_map=_renamed_map())
    stats = store.canonicalize_all(dry_run=False)
    assert stats["collisions"] == 1
    assert stats["moved"] == 0
    raw = path.read_text(encoding="utf-8")
    assert '"gh/old#1"' in raw
    assert '"gh/new#1"' in raw

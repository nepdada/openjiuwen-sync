from pathlib import Path

from bot3_issue_sync.state import CommentMapping, IssueMapping, StateStore
from shared.config.mirror_map import MirrorMap, MirrorTarget
from shared.config.repo_aliases import build_repo_aliases


def _renamed_map() -> MirrorMap:
    entries = {
        "gh/new": MirrorTarget("gc", "new"),
        "gh/other": MirrorTarget("gc", "other"),
    }
    aliases = build_repo_aliases(
        entries=entries,
        default=None,
        raw="gh/old=gh/new gc/old=gc/new",
    )
    return MirrorMap(entries=entries, aliases=aliases)


def test_get_issue_migrates_former_gitcode_key(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    path.write_text(
        """
{
  "issues": {
    "gc/old#1": {
      "gitcode_repo": "gc/old",
      "gitcode_issue_id": "9",
      "gitcode_issue_number": 1,
      "github_repo": "gh/old",
      "github_issue_number": 10
    }
  },
  "issue_id_index": {"gc/old#9": "gc/old#1"},
  "github_issue_index": {"gh/old#10": "gc/old#1"}
}
""".strip(),
        encoding="utf-8",
    )
    store = StateStore(path, mirror_map=_renamed_map())

    mapping = store.get_issue("gc/new", 1)
    assert mapping is not None
    assert mapping.gitcode_repo == "gc/new"
    assert mapping.github_repo == "gh/new"
    store.save()

    raw_keys = set(store._state.issues)
    assert "gc/new#1" in raw_keys
    assert "gc/old#1" not in raw_keys
    assert store.get_issue("gc/old", 1) is mapping
    assert store.get_issue_by_github("gh/new", 10) is mapping
    assert store.get_issue_by_id("gc/new", "9") is mapping


def test_put_issue_migrates_former_gitcode_key(tmp_path: Path) -> None:
    """Rebind guard must not block alias migration onto the canonical key."""
    path = tmp_path / "bot3-issue-state.json"
    path.write_text(
        """
{
  "issues": {
    "gc/old#1": {
      "gitcode_repo": "gc/old",
      "gitcode_issue_number": 1,
      "github_repo": "gh/old",
      "github_issue_number": 10
    }
  }
}
""".strip(),
        encoding="utf-8",
    )
    store = StateStore(path, mirror_map=_renamed_map())
    store.put_issue(
        IssueMapping(
            gitcode_repo="gc/old",
            gitcode_issue_number=1,
            github_repo="gh/old",
            github_issue_number=10,
        )
    )

    mapping = store.get_issue("gc/new", 1)
    assert mapping is not None
    assert mapping.gitcode_repo == "gc/new"
    assert mapping.github_repo == "gh/new"
    assert mapping.github_issue_number == 10
    assert "gc/old#1" not in store._state.issues
    assert "gc/new#1" in store._state.issues


def test_put_issue_same_github_issue_after_repo_rename(tmp_path: Path) -> None:
    """Canonical GitHub rename is the same issue, not a steal."""
    path = tmp_path / "bot3-issue-state.json"
    store = StateStore(path, mirror_map=_renamed_map())
    store.put_issue(
        IssueMapping(
            gitcode_repo="gc/new",
            gitcode_issue_number=1,
            github_repo="gh/old",
            github_issue_number=10,
        )
    )
    store.put_issue(
        IssueMapping(
            gitcode_repo="gc/new",
            gitcode_issue_number=1,
            github_repo="gh/new",
            github_issue_number=10,
        )
    )

    mapping = store.get_issue("gc/new", 1)
    assert mapping is not None
    assert mapping.github_repo == "gh/new"
    assert mapping.github_issue_number == 10


def test_uninvolved_repo_is_not_rewritten(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    store = StateStore(path, mirror_map=_renamed_map())
    store.put_issue(
        IssueMapping(
            gitcode_repo="gc/other",
            gitcode_issue_number=2,
            github_repo="gh/other",
            github_issue_number=20,
        )
    )
    found = store.get_issue("gc/other", 2)
    assert found is not None
    assert found.gitcode_repo == "gc/other"
    assert "gc/other#2" in store._state.issues


def test_set_issue_sync_meta_finds_former_name(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    path.write_text(
        """
{
  "issues": {
    "gc/old#1": {
      "gitcode_repo": "gc/old",
      "gitcode_issue_number": 1,
      "github_repo": "gh/old",
      "github_issue_number": 10
    }
  }
}
""".strip(),
        encoding="utf-8",
    )
    store = StateStore(path, mirror_map=_renamed_map())
    store.set_issue_sync_meta(
        "gc/new",
        1,
        body_hash="abc",
        last_write_source="gitcode",
        last_write_at="2026-01-01T00:00:00+00:00",
    )
    mapping = store.get_issue("gc/new", 1)
    assert mapping is not None
    assert mapping.body_hash == "abc"
    assert mapping.gitcode_repo == "gc/new"


def test_comments_move_with_issue(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    path.write_text(
        """
{
  "issues": {
    "gc/old#1": {
      "gitcode_repo": "gc/old",
      "gitcode_issue_number": 1,
      "github_repo": "gh/old",
      "github_issue_number": 10
    }
  },
  "comments": {
    "gc/old#1#c1": {
      "gitcode_repo": "gc/old",
      "gitcode_issue_number": 1,
      "gitcode_comment_id": "c1",
      "github_repo": "gh/old",
      "github_issue_number": 10,
      "github_comment_id": 99
    }
  }
}
""".strip(),
        encoding="utf-8",
    )
    store = StateStore(path, mirror_map=_renamed_map())
    store.get_issue("gc/new", 1)
    comment = store.get_comment("gc/new", 1, "c1")
    assert comment is not None
    assert comment.gitcode_repo == "gc/new"
    assert comment.github_repo == "gh/new"
    assert store.get_comment("gc/old", 1, "c1") is comment
    assert "gc/old#1#c1" not in store._state.comments
    assert store.get_comment_by_github("gh/new", 99) is comment
    assert store.get_comment_by_github("gh/old", 99) is comment


def test_rename_collision_keeps_both_keys(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    path.write_text(
        """
{
  "issues": {
    "gc/old#1": {
      "gitcode_repo": "gc/old",
      "gitcode_issue_number": 1,
      "github_repo": "gh/old",
      "github_issue_number": 10
    },
    "gc/new#1": {
      "gitcode_repo": "gc/new",
      "gitcode_issue_number": 1,
      "github_repo": "gh/new",
      "github_issue_number": 11
    }
  }
}
""".strip(),
        encoding="utf-8",
    )
    store = StateStore(path, mirror_map=_renamed_map())
    mapping = store.get_issue("gc/new", 1)
    assert mapping is not None
    assert mapping.github_issue_number == 11
    assert "gc/old#1" in store._state.issues
    assert "gc/new#1" in store._state.issues


def test_canonicalize_all_dry_run_then_write(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    path.write_text(
        """
{
  "issues": {
    "gc/old#1": {
      "gitcode_repo": "gc/old",
      "gitcode_issue_id": "9",
      "gitcode_issue_number": 1,
      "github_repo": "gh/old",
      "github_issue_number": 10
    },
    "gc/other#2": {
      "gitcode_repo": "gc/other",
      "gitcode_issue_id": "8",
      "gitcode_issue_number": 2,
      "github_repo": "gh/other",
      "github_issue_number": 20
    }
  },
  "issue_id_index": {"gc/old#9": "gc/old#1", "gc/other#8": "gc/other#2"},
  "github_issue_index": {"gh/old#10": "gc/old#1", "gh/other#20": "gc/other#2"}
}
""".strip(),
        encoding="utf-8",
    )
    store = StateStore(path, mirror_map=_renamed_map())
    preview = store.canonicalize_all(dry_run=True)
    assert preview["moved"] == 1
    assert preview["dry_run"] is True
    raw = path.read_text(encoding="utf-8")
    assert '"gc/old#1"' in raw
    assert '"gc/new#1"' not in raw
    assert "gc/old#1" in store._state.issues

    written = store.canonicalize_all(dry_run=False)
    assert written["moved"] == 1
    assert "gc/new#1" in store._state.issues
    assert "gc/old#1" not in store._state.issues
    raw = path.read_text(encoding="utf-8")
    assert '"gc/new#1"' in raw
    assert '"gc/old#1"' not in raw
    assert '"gc/other#2"' in raw

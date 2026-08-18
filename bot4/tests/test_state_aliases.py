from pathlib import Path

from bot4_pr_sync.state import PrMapping, StateStore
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


def test_get_mapping_migrates_former_gitcode_key(tmp_path: Path) -> None:
    path = tmp_path / "bot4-pr-state.json"
    path.write_text(
        """
{
  "mappings": {
    "gc/old#9": {
      "gitcode_repo": "gc/old",
      "gitcode_mr": 9,
      "github_repo": "gh/old",
      "github_pr": 81,
      "github_branch": "sync/pr-9"
    }
  }
}
""".strip(),
        encoding="utf-8",
    )
    store = StateStore(path, mirror_map=_renamed_map())
    mapping = store.get_mapping("gc/new", 9)
    assert mapping is not None
    assert mapping.gitcode_repo == "gc/new"
    assert mapping.github_repo == "gh/new"
    assert store.get_mapping("gc/old", 9) is not None
    raw = path.read_text(encoding="utf-8")
    assert "gc/new#9" in raw
    assert '"gc/old#9"' not in raw


def test_uninvolved_mapping_is_not_rewritten(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "bot4-pr-state.json", mirror_map=_renamed_map())
    store.upsert_mapping(
        PrMapping(
            gitcode_repo="gc/other",
            gitcode_mr=2,
            github_repo="gh/other",
            github_pr=20,
            github_branch="sync/pr-2",
        )
    )
    found = store.get_mapping("gc/other", 2)
    assert found is not None
    assert found.gitcode_repo == "gc/other"


def test_canonicalize_all_dry_run_then_write(tmp_path: Path) -> None:
    path = tmp_path / "bot4-pr-state.json"
    path.write_text(
        """
{
  "mappings": {
    "gc/old#9": {
      "gitcode_repo": "gc/old",
      "gitcode_mr": 9,
      "github_repo": "gh/old",
      "github_pr": 81,
      "github_branch": "sync/pr-9"
    },
    "gc/other#2": {
      "gitcode_repo": "gc/other",
      "gitcode_mr": 2,
      "github_repo": "gh/other",
      "github_pr": 20,
      "github_branch": "sync/pr-2"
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
    raw = path.read_text(encoding="utf-8")
    assert '"gc/old#9"' in raw
    assert '"gc/new#9"' not in raw

    written = store.canonicalize_all(dry_run=False)
    assert written["moved"] == 1
    raw = path.read_text(encoding="utf-8")
    assert '"gc/new#9"' in raw
    assert '"gc/old#9"' not in raw
    assert '"gc/other#2"' in raw

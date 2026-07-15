from pathlib import Path

from bot2_ci_writeback.bot1_registry import find_gitcode_pr_for_github
from shared.config.mirror_map import MirrorTarget


def test_find_gitcode_pr_for_github(tmp_path: Path) -> None:
    path = tmp_path / "bot1-state.json"
    path.write_text(
        """
{
  "syncs": {
    "openJiuwen-ai/test-sync#1": {
      "status": "active",
      "github_repo": "openJiuwen-ai/test-sync",
      "github_pr": 1,
      "gitcode_owner": "openJiuwen",
      "gitcode_repo": "test-sync",
      "gitcode_pr_number": 55
    },
    "other/repo#9": {
      "status": "active",
      "github_repo": "other/repo",
      "github_pr": 9,
      "gitcode_owner": "openJiuwen",
      "gitcode_repo": "other",
      "gitcode_pr_number": 99
    }
  }
}
""".strip(),
        encoding="utf-8",
    )
    found = find_gitcode_pr_for_github(
        path,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=1,
        preferred_target=MirrorTarget(gitcode_owner="openJiuwen", gitcode_repo="test-sync"),
    )
    assert found == ("openJiuwen", "test-sync", 55)
    assert find_gitcode_pr_for_github(path, github_repo="missing/x", github_pr=1) is None

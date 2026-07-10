import os
from pathlib import Path
from unittest import mock

from bot1_pr_mirror.config import load_config
from shared.config.mirror_map import MirrorTarget


def test_bot1_data_dir_sets_state_and_git_paths(tmp_path: Path, monkeypatch) -> None:
    data_dir = tmp_path / "persistent"
    monkeypatch.setenv("BOT1_DATA_DIR", str(data_dir))
    monkeypatch.setenv("GITHUB_TOKEN", "gh")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")

    config = load_config(env_dir=tmp_path)

    assert config.state_file == data_dir / "bot1-state.json"
    assert config.git_workdir == data_dir / "git-mirror"


def test_skips_unreadable_env_paths(tmp_path: Path, monkeypatch) -> None:
    """Non-root containers must not crash when DEFAULT_ENV_FILES include /root/..."""
    monkeypatch.setenv("GITHUB_TOKEN", "gh")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")

    with mock.patch("shared.config.env.Path.is_file", side_effect=PermissionError(13, "denied")):
        config = load_config(env_dir=tmp_path)

    assert config.github_token == "gh"


def test_loads_mirror_map_from_env(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv(
        "BOT_MIRROR_MAP",
        "openJiuwen-ai/test-sync:openJiuwen/test-sync openJiuwen-ai/agent-core:openJiuwen/agent-core",
    )
    monkeypatch.setenv("GITHUB_TOKEN", "gh")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")

    config = load_config(env_dir=tmp_path)

    assert config.mirror_map.resolve("openJiuwen-ai/test-sync") == MirrorTarget(
        "openJiuwen", "test-sync"
    )
    assert config.mirror_map.resolve("openJiuwen-ai/agent-core") == MirrorTarget(
        "openJiuwen", "agent-core"
    )


def test_gitcode_branch_token_falls_back_to_main_token(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "gh")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc-main")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")

    config = load_config(env_dir=tmp_path)

    assert config.gitcode_branch_token == "gc-main"


def test_gitcode_branch_token_from_env(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "gh")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc-main")
    monkeypatch.setenv("GITCODE_BRANCH_TOKEN", "gc-branch")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")

    config = load_config(env_dir=tmp_path)

    assert config.gitcode_branch_token == "gc-branch"
    target = MirrorTarget(
        "openJiuwen",
        "test-sync",
        branch_owner="lairuofei",
        branch_repo="bot1-branches-test-sync",
    )
    assert "gc-branch" in config.gitcode_remote_url(target)
    assert "gc-main" not in config.gitcode_remote_url(target)


def test_loads_bot1_env_file(tmp_path: Path, monkeypatch) -> None:
    env_file = tmp_path / "bot1.env"
    env_file.write_text(
        "GITHUB_TOKEN=from-file\n"
        "GITCODE_ACCESS_TOKEN=gc\n"
        "GITCODE_OWNER=org\n"
        "GITCODE_REPO=repo\n"
        "CODEARTS_TEST_ENV=staging\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("ENV_FILE", str(env_file))

    config = load_config(env_dir=tmp_path)

    assert config.github_token == "from-file"
    assert config.codearts_test_env == "staging"


def test_github_api_retry_settings_from_env(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "gh")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")
    monkeypatch.setenv("BOT1_GITHUB_API_TIMEOUT_SECONDS", "45")
    monkeypatch.setenv("BOT1_GITHUB_API_RETRY_ATTEMPTS", "5")

    config = load_config(env_dir=tmp_path)

    assert config.github_api_timeout_seconds == 45.0
    assert config.github_api_retry_attempts == 5

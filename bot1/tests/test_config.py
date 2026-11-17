import os
from pathlib import Path
from unittest import mock

import pytest

from bot1_pr_mirror.config import load_config
from shared.config.mirror_map import MirrorTarget


@pytest.fixture(autouse=True)
def _clear_github_app_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Avoid host GITHUB_APP_* leaking into PAT-focused config tests."""
    for name in (
        "GITHUB_APP_ID",
        "GITHUB_APP_PRIVATE_KEY",
        "GITHUB_APP_PRIVATE_KEY_FILE",
        "GITHUB_APP_INSTALLATION_ID",
        "GITHUB_APP_ACCOUNT",
    ):
        monkeypatch.delenv(name, raising=False)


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
        branch_owner="openjiuwen-sync",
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


def test_bot3_state_file_from_env(tmp_path: Path, monkeypatch) -> None:
    state = tmp_path / "bot3-issue-state.json"
    monkeypatch.setenv("GITHUB_TOKEN", "gh")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")
    monkeypatch.setenv("BOT3_STATE_FILE", str(state))

    config = load_config(env_dir=tmp_path)

    assert config.bot3_state_file == state


def test_bot4_state_file_from_env(tmp_path: Path, monkeypatch) -> None:
    state = tmp_path / "bot4-pr-state.json"
    monkeypatch.setenv("GITHUB_TOKEN", "gh")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")
    monkeypatch.setenv("BOT4_STATE_FILE", str(state))

    config = load_config(env_dir=tmp_path)

    assert config.bot4_state_file == state


def test_load_config_prefers_github_app_over_pat(tmp_path: Path, monkeypatch) -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    pem_path = tmp_path / "mirror-bot.pem"
    pem_path.write_text(pem, encoding="utf-8")

    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN_FILE", raising=False)
    monkeypatch.setenv("GITHUB_APP_ID", "991122")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY_FILE", str(pem_path))
    monkeypatch.setenv("GITHUB_APP_INSTALLATION_ID", "7788")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")

    config = load_config(env_dir=tmp_path)

    assert config.uses_github_app is True
    assert config.github_app is not None
    assert config.github_app.app_id == "991122"
    assert config.github_app.installation_id == "7788"
    assert config.github_token == ""


def test_load_config_falls_back_to_pat_without_app(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GITHUB_APP_ID", raising=False)
    monkeypatch.delenv("GITHUB_APP_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("GITHUB_APP_PRIVATE_KEY_FILE", raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", "gh-pat")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")

    config = load_config(env_dir=tmp_path)

    assert config.uses_github_app is False
    assert config.github_app is None
    assert config.github_token == "gh-pat"


def test_load_config_requires_github_auth(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GITHUB_APP_ID", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN_FILE", raising=False)
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")

    with pytest.raises(ValueError, match="GitHub auth required"):
        load_config(env_dir=tmp_path)


def test_merged_verify_defaults_and_env_override(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "gh")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")
    monkeypatch.delenv("BOT1_MERGED_VERIFY_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("BOT1_MERGED_VERIFY_INTERVAL_SECONDS", raising=False)

    config = load_config(env_dir=tmp_path)

    assert config.merged_verify_timeout_seconds == 30.0
    assert config.merged_verify_interval_seconds == 3.0

    monkeypatch.setenv("BOT1_MERGED_VERIFY_TIMEOUT_SECONDS", "90")
    monkeypatch.setenv("BOT1_MERGED_VERIFY_INTERVAL_SECONDS", "5")

    config = load_config(env_dir=tmp_path)

    assert config.merged_verify_timeout_seconds == 90.0
    assert config.merged_verify_interval_seconds == 5.0

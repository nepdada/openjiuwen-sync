"""Bot4 load_config env branches."""

from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from bot4_pr_sync.author_identity import AuthorIdentity
from bot4_pr_sync.config import Bot4Config, load_config
from shared.config import MirrorMap, MirrorTarget
from shared.github_app import GitHubAppCredentials


def _write_pem(tmp_path: Path) -> Path:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    path = tmp_path / "bot4-app.pem"
    path.write_text(pem, encoding="utf-8")
    return path


def _clear_auth_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "GITHUB_APP_ID",
        "GITHUB_APP_PRIVATE_KEY",
        "GITHUB_APP_PRIVATE_KEY_FILE",
        "GITHUB_APP_INSTALLATION_ID",
        "GITHUB_APP_ACCOUNT",
        "GITHUB_FORK_TOKEN",
        "GITHUB_FORK_TOKEN_FILE",
        "GITCODE_TOKEN",
        "GITCODE_ACCESS_TOKEN",
        "GITCODE_TOKEN_FILE",
        "BOT_MIRROR_MAP",
        "GITCODE_OWNER",
        "GITCODE_REPO",
        "ENV_FILE",
        "BOT4_DATA_DIR",
        "BOT4_WEBHOOK_SECRET",
        "BOT4_WEBHOOK_SECRET_FILE",
        "BOT3_STATE_FILE",
        "BOT1_STATE_FILE",
        "BOT0_STATE_FILE",
        "BOT4_GITHUB_FORK_REPO",
    ):
        monkeypatch.delenv(name, raising=False)


def _base_env(monkeypatch: pytest.MonkeyPatch, pem_path: Path) -> None:
    _clear_auth_env(monkeypatch)
    monkeypatch.setenv("GITHUB_APP_ID", "424242")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY_FILE", str(pem_path))
    monkeypatch.setenv("GITHUB_APP_INSTALLATION_ID", "999")
    monkeypatch.setenv("GITHUB_FORK_TOKEN", "fork-pat")
    monkeypatch.setenv("GITCODE_TOKEN", "gc-tok")
    monkeypatch.setenv(
        "BOT_MIRROR_MAP",
        "gh-org/upstream@fork-org/fork:gc-org/repo",
    )


def test_load_config_happy_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pem = _write_pem(tmp_path)
    _base_env(monkeypatch, pem)
    monkeypatch.setenv("BOT4_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BOT4_PORT", "8099")
    monkeypatch.setenv("BOT4_HOST", "127.0.0.1")
    monkeypatch.setenv("BOT4_FORCE_PUSH", "false")
    monkeypatch.setenv("BOT4_ENABLE_ISSUE_LINK_SYNC", "false")
    monkeypatch.setenv("BOT4_WEBHOOK_MAX_CONCURRENT", "0")
    monkeypatch.setenv("BOT4_MERGE_TOMBSTONE_RETENTION_DAYS", "-1")
    monkeypatch.setenv("BOT4_MERGE_TOMBSTONE_MAX_ENTRIES", "0")
    monkeypatch.setenv("BOT3_STATE_FILE", str(tmp_path / "bot3.json"))
    monkeypatch.setenv("BOT1_STATE_FILE", str(tmp_path / "bot1.json"))
    monkeypatch.setenv("BOT0_STATE_FILE", str(tmp_path / "bot0.json"))
    monkeypatch.setenv("BOT4_WEBHOOK_SECRET", "whsec")
    monkeypatch.setenv("BOT4_GITHUB_FORK_REPO", "default/fork")

    cfg = load_config(env_dir=tmp_path)

    assert cfg.port == 8099
    assert cfg.host == "127.0.0.1"
    assert cfg.force_push is False
    assert cfg.enable_issue_link_sync is False
    assert cfg.webhook_max_concurrent == 1
    assert cfg.merge_tombstone_retention_days == 0
    assert cfg.merge_tombstone_max_entries == 1
    assert cfg.webhook_secret == "whsec"
    assert cfg.bot3_state_file == tmp_path / "bot3.json"
    assert cfg.bot1_state_file == tmp_path / "bot1.json"
    assert cfg.bot0_state_file == tmp_path / "bot0.json"
    assert cfg.github_fork_token_configured is True
    assert cfg.data_dir == tmp_path / "data"
    assert cfg.state_file == tmp_path / "data" / "bot4-pr-state.json"
    assert "gh-org/upstream" in cfg.mirror_map.entries
    assert cfg.resolve_github_fork_repo("gh-org/upstream") == "fork-org/fork"
    assert cfg.resolve_github_fork_repo("other/repo") == "default/fork"
    assert "gc-tok" in cfg.gitcode_remote_url(cfg.mirror_map.entries["gh-org/upstream"])
    assert "fork-pat" in cfg.github_fork_remote_url("fork-org/fork")
    assert "x-access-token:tok@" in cfg.github_remote_url("a/b", token="tok")


def test_load_config_derives_account_from_mirror_map(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pem = _write_pem(tmp_path)
    _base_env(monkeypatch, pem)
    monkeypatch.delenv("GITHUB_APP_INSTALLATION_ID", raising=False)
    monkeypatch.delenv("GITHUB_APP_ACCOUNT", raising=False)
    monkeypatch.setenv("BOT4_DATA_DIR", str(tmp_path / "data"))

    cfg = load_config(env_dir=tmp_path)
    assert cfg.github_app.account_login == "gh-org"


def test_load_config_author_pr_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pem = _write_pem(tmp_path)
    _base_env(monkeypatch, pem)
    monkeypatch.setenv("BOT4_DATA_DIR", str(tmp_path / "data"))
    token_file = tmp_path / "alice-token"
    token_file.write_text("alice-file-token\n", encoding="utf-8")
    monkeypatch.setenv(
        "BOT4_AUTHOR_GITHUB_TOKENS",
        f"alice:file:{token_file} Bob:ghp_bob ;;empty:",
    )

    cfg = load_config(env_dir=tmp_path)
    assert cfg.author_pr_tokens == {
        "alice": AuthorIdentity(token="alice-file-token"),
        "bob": AuthorIdentity(token="ghp_bob"),
    }


def test_load_config_author_token_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pem = _write_pem(tmp_path)
    _base_env(monkeypatch, pem)
    monkeypatch.setenv("BOT4_DATA_DIR", str(tmp_path / "data"))
    per_member = tmp_path / "carol-token"
    per_member.write_text("carol-file-token\n", encoding="utf-8")
    manifest = tmp_path / "tokens.txt"
    manifest.write_text(
        "# team roster\n"
        "\n"
        "zhangsan:ghp_zs_token\n"
        "  lisi : ghp_ls_token  \n"
        f"carol:file:{per_member}\n"
        "david:ghp_dh@david-he91\n"
        "no-colon-line\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("BOT4_AUTHOR_GITHUB_TOKENS", f"file:{manifest}")

    cfg = load_config(env_dir=tmp_path)
    assert cfg.author_pr_tokens == {
        "zhangsan": AuthorIdentity(token="ghp_zs_token"),
        "lisi": AuthorIdentity(token="ghp_ls_token"),
        "carol": AuthorIdentity(token="carol-file-token"),
        "david": AuthorIdentity(token="ghp_dh", fork_repo="david-he91"),
    }


def test_load_config_requires_github_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_auth_env(monkeypatch)
    monkeypatch.setenv("GITHUB_FORK_TOKEN", "fork")
    monkeypatch.setenv("GITCODE_TOKEN", "gc")
    monkeypatch.setenv("BOT_MIRROR_MAP", "a/b:c/d")
    with pytest.raises(ValueError, match="GitHub App auth required"):
        load_config(env_dir=tmp_path)


def test_load_config_requires_gitcode_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pem = _write_pem(tmp_path)
    _base_env(monkeypatch, pem)
    monkeypatch.delenv("GITCODE_TOKEN", raising=False)
    monkeypatch.delenv("GITCODE_ACCESS_TOKEN", raising=False)
    with pytest.raises(ValueError, match="GITCODE_TOKEN"):
        load_config(env_dir=tmp_path)


def test_load_config_requires_fork_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pem = _write_pem(tmp_path)
    _base_env(monkeypatch, pem)
    monkeypatch.delenv("GITHUB_FORK_TOKEN", raising=False)
    with pytest.raises(ValueError, match="GITHUB_FORK_TOKEN"):
        load_config(env_dir=tmp_path)


def test_load_config_gitcode_access_token_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pem = _write_pem(tmp_path)
    _base_env(monkeypatch, pem)
    monkeypatch.delenv("GITCODE_TOKEN", raising=False)
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "alt-gc")
    monkeypatch.setenv("BOT4_DATA_DIR", str(tmp_path / "data"))
    cfg = load_config(env_dir=tmp_path)
    assert cfg.gitcode_token == "alt-gc"


def test_load_config_token_and_secret_from_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pem = _write_pem(tmp_path)
    _base_env(monkeypatch, pem)
    monkeypatch.delenv("GITCODE_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_FORK_TOKEN", raising=False)
    monkeypatch.delenv("BOT4_WEBHOOK_SECRET", raising=False)

    gc_file = tmp_path / "gc.token"
    fork_file = tmp_path / "fork.token"
    secret_file = tmp_path / "wh.secret"
    gc_file.write_text("file-gc\n", encoding="utf-8")
    fork_file.write_text("file-fork\n", encoding="utf-8")
    secret_file.write_text("file-secret\n", encoding="utf-8")

    monkeypatch.setenv("GITCODE_TOKEN_FILE", str(gc_file))
    monkeypatch.setenv("GITHUB_FORK_TOKEN_FILE", str(fork_file))
    monkeypatch.setenv("BOT4_WEBHOOK_SECRET_FILE", str(secret_file))
    monkeypatch.setenv("BOT4_DATA_DIR", str(tmp_path / "data"))

    cfg = load_config(env_dir=tmp_path)
    assert cfg.gitcode_token == "file-gc"
    assert cfg.github_fork_token == "file-fork"
    assert cfg.webhook_secret == "file-secret"


def test_load_config_env_file_and_legacy_mirror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pem = _write_pem(tmp_path)
    _clear_auth_env(monkeypatch)
    env_file = tmp_path / "bot4.env"
    env_file.write_text(
        "\n".join(
            [
                f"GITHUB_APP_ID=111",
                f"GITHUB_APP_PRIVATE_KEY_FILE={pem}",
                "GITHUB_APP_INSTALLATION_ID=222",
                "GITHUB_FORK_TOKEN=fork-from-file",
                "GITCODE_TOKEN=gc-from-file",
                "GITCODE_OWNER=legacy-owner",
                "GITCODE_REPO=legacy-repo",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ENV_FILE", str(env_file))
    monkeypatch.setenv("BOT4_DATA_DIR", str(tmp_path / "data"))

    cfg = load_config(env_dir=tmp_path)
    assert cfg.gitcode_token == "gc-from-file"
    assert cfg.mirror_map.default is not None
    assert cfg.mirror_map.default.gitcode_owner == "legacy-owner"


def test_resolve_github_fork_repo_none_without_default() -> None:
    cfg = Bot4Config(
        github_app=GitHubAppCredentials(
            app_id="1",
            private_key_pem="-----BEGIN PRIVATE KEY-----\nx\n-----END PRIVATE KEY-----\n",
            installation_id="2",
            account_login="",
        ),
        github_fork_token="f",
        gitcode_token="g",
        mirror_map=MirrorMap(entries={}, default=None, github_fork_repos={}),
        github_clone_url_template="https://x-access-token:{token}@github.com/{owner}/{repo}.git",
        gitcode_clone_url_template="https://oauth2:{token}@gitcode.com/{owner}/{repo}.git",
        data_dir=Path("/tmp"),
        state_file=Path("/tmp/state.json"),
        git_workdir=Path("/tmp/git"),
        host="0.0.0.0",
        port=8088,
        webhook_secret="",
        branch_prefix="sync/pr-",
        sync_managed_label="sync-managed",
        cla_yes_label="cla",
        conflicted_label="conflicted",
        force_push=True,
        api_retry_attempts=3,
        api_timeout_seconds=60,
    )
    assert cfg.resolve_github_fork_repo("a/b") is None

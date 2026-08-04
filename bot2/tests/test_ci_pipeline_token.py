"""CI-PIPELINE-TOKEN is used when reverse-posting bare CI pipeline triggers."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from bot2_ci_writeback.config import load_config
from bot2_ci_writeback.models.reverse import GitHubPRComment
from bot2_ci_writeback.writeback.gitcode_writeback import GitCodeWritebackService
from shared.gitcode_comments.rules import is_bare_ci_pipeline_comment


def test_is_bare_ci_pipeline_comment() -> None:
    assert is_bare_ci_pipeline_comment("ci-pipeline")
    assert is_bare_ci_pipeline_comment("CI-Pipeline\n")
    assert is_bare_ci_pipeline_comment("ci-pipeline-enterprise")
    assert is_bare_ci_pipeline_comment("CI-Pipeline-Enterprise\n")
    assert not is_bare_ci_pipeline_comment("/ci-pipeline")
    assert not is_bare_ci_pipeline_comment("/ci-pipeline-enterprise")
    assert not is_bare_ci_pipeline_comment("ci-pipeline please")
    assert not is_bare_ci_pipeline_comment("ci-pipeline-enterprise please")
    assert not is_bare_ci_pipeline_comment("/lgtm")


def test_load_config_reads_ci_pipeline_token(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "gh")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc-main")
    monkeypatch.setenv(
        "BOT_MIRROR_MAP",
        "openJiuwen-ai/test-sync:openJiuwen/test-sync",
    )
    monkeypatch.setenv("BOT2_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CI-PIPELINE-TOKEN", "gc-ci-pipeline")
    monkeypatch.delenv("CI_PIPELINE_TOKEN", raising=False)
    monkeypatch.delenv("CI_PIPELINE_TOKEN_FILE", raising=False)

    cfg = load_config(env_dir=tmp_path)
    assert cfg.ci_pipeline_token == "gc-ci-pipeline"


def test_write_comment_uses_ci_pipeline_client_only_for_bare_ci_pipeline() -> None:
    main = MagicMock()
    main.pulls.create_comment.return_value = SimpleNamespace(id="gc-main-1")
    special = MagicMock()
    special.pulls.create_comment.return_value = SimpleNamespace(id="gc-ci-1")
    writeback = GitCodeWritebackService(main, ci_pipeline_client=special)

    for body in ("ci-pipeline", "ci-pipeline-enterprise", "ci-pipeline-enterprise\n"):
        special.reset_mock()
        main.reset_mock()
        special.pulls.create_comment.return_value = SimpleNamespace(id="gc-ci-1")
        writeback.write_comment(
            gitcode_owner="o",
            gitcode_repo="r",
            gitcode_pr=1,
            comment=GitHubPRComment(1, body, "alice"),
        )
        special.pulls.create_comment.assert_called_once()
        posted = special.pulls.create_comment.call_args.kwargs["body"]
        assert posted in {"ci-pipeline", "ci-pipeline-enterprise"}
        assert "\n" not in posted
        main.pulls.create_comment.assert_not_called()

    special.reset_mock()
    main.reset_mock()
    main.pulls.create_comment.return_value = SimpleNamespace(id="gc-main-2")
    writeback.write_comment(
        gitcode_owner="o",
        gitcode_repo="r",
        gitcode_pr=1,
        comment=GitHubPRComment(2, "hello", "alice"),
    )
    main.pulls.create_comment.assert_called_once()
    special.pulls.create_comment.assert_not_called()

from pathlib import Path
from dataclasses import replace
from unittest.mock import MagicMock, patch

from bot2_ci_writeback.config import Bot2Config
from bot2_ci_writeback.models.ci_state import CIResult, CIStatus, MirrorPRSnapshot
from bot2_ci_writeback.metadata import MirrorMetadata
from bot2_ci_writeback.processor import CIResultProcessor
from bot2_ci_writeback.state.store import StateStore
from shared.config.mirror_map import MirrorMap, MirrorTarget

FIXTURE = Path(__file__).parent / "fixtures" / "gitcode_ci_comment.html"


def _config(tmp_path) -> Bot2Config:
    target = MirrorTarget(gitcode_owner="org", gitcode_repo="mirror")
    return Bot2Config(
        github_token="gh",
        gitcode_token="gc",
        gitcode_branch_token="gc",
        mirror_map=MirrorMap(entries={"acme/demo": target}, default=target),
        state_file=tmp_path / "state.json",
        poll_interval_seconds=60,
        writeback_retry_attempts=1,
        pending_max_attempts=10,
        enable_check_run=False,
        enable_cleanup=False,
        bot1_state_file=None,
        bot3_state_file=None,
        bot4_state_file=None,
        listen_host="127.0.0.1",
        listen_port=8081,
        webhook_secret="",
        enable_gitcode_to_github_sync=True,
    )


def _snapshot(repo: str, pr_number: int, target: MirrorTarget) -> MirrorPRSnapshot:
    return MirrorPRSnapshot(
        gitcode_pr_number=pr_number,
        source_branch=f"github-pr-{pr_number}-abc1234",
        title=f"[mirror] {repo}#{pr_number}",
        body="",
        metadata=MirrorMetadata(
            github_pr=pr_number,
            github_repo=repo,
            head_sha="abc1234567890abcdef1234567890abcdef12345678",
            base_branch="main",
        ),
        gitcode_owner=target.gitcode_owner,
        gitcode_repo=target.gitcode_repo,
        labels=[CIStatus.SUCCESSFUL.value],
        ci_result=CIResult(
            status=CIStatus.SUCCESSFUL,
            comment_body=FIXTURE.read_text(encoding="utf-8"),
            labels=(CIStatus.SUCCESSFUL.value,),
            gitcode_comment_id=str(pr_number),
        ),
        ci_results=[
            CIResult(
                status=CIStatus.SUCCESSFUL,
                comment_body=FIXTURE.read_text(encoding="utf-8"),
                labels=(CIStatus.SUCCESSFUL.value,),
                gitcode_comment_id=str(pr_number),
            )
        ],
    )


def test_run_once_scans_all_gitcode_targets(tmp_path) -> None:
    target_a = MirrorTarget("openJiuwen", "test-sync")
    target_b = MirrorTarget("openJiuwen", "agent-core")
    config = replace(
        _config(tmp_path),
        mirror_map=MirrorMap(
            entries={
                "openJiuwen-ai/test-sync": target_a,
                "openJiuwen-ai/agent-core": target_b,
            }
        ),
        enable_cleanup=False,
    )
    store = StateStore(config.state_file)
    github = MagicMock()
    github.current_head_sha.return_value = "abc1234567890abcdef1234567890abcdef12345678"
    github.is_pr_open.return_value = True

    snap_a = _snapshot("openJiuwen-ai/test-sync", 11, target_a)
    snap_b = _snapshot("openJiuwen-ai/agent-core", 22, target_b)

    with patch("bot2_ci_writeback.processor.GitCodeScanner") as mock_scanner_cls:
        mock_scanner_cls.side_effect = [
            MagicMock(
                list_active_mirror_prs=MagicMock(return_value=[snap_a]),
                list_cleanup_candidates=MagicMock(return_value=[]),
            ),
            MagicMock(
                list_active_mirror_prs=MagicMock(return_value=[snap_b]),
                list_cleanup_candidates=MagicMock(return_value=[]),
            ),
        ]
        with patch("bot2_ci_writeback.processor.GitHubWritebackService") as mock_svc:
            mock_svc.return_value.writeback.return_value = MagicMock()
            with CIResultProcessor(config, store, github_client=github) as processor:
                outcomes = processor.run_once()

    assert mock_scanner_cls.call_count == 2
    assert len(outcomes) == 2
    assert {item.github_repo for item in outcomes} == {
        "openJiuwen-ai/test-sync",
        "openJiuwen-ai/agent-core",
    }

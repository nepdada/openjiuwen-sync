"""Flip GitCode CLA labels on Bot 1 mirror PRs during Bot 2 polling."""

from __future__ import annotations

from gitcode_api import GitCode
from gitcode_api._exceptions import GitCodeAPIError

from bot2_ci_writeback.metadata import parse_mirror_body
from bot2_ci_writeback.scanner.mirror_filter import labels_from_pull, pull_body
from shared.config.mirror_map import MirrorTarget
from shared.logging.console import log

GITCODE_CLA_NO_LABEL = "openJiuwen-cla/no"
GITCODE_CLA_YES_LABEL = "openJiuwen-cla/yes"


class GitCodeClaLabelService:
    def __init__(self, client: GitCode, target: MirrorTarget) -> None:
        self._client = client
        self._target = target

    def maybe_flip_cla_label(self, pr_number: int) -> bool:
        """Replace ``openJiuwen-cla/no`` with ``openJiuwen-cla/yes`` when needed."""
        try:
            pull = self._client.pulls.get(
                number=pr_number,
                owner=self._target.gitcode_owner,
                repo=self._target.gitcode_repo,
            )
        except GitCodeAPIError as exc:
            log("bot2", f"gitcode PR #{pr_number} CLA check skipped — pulls.get failed: {exc}")
            return False

        body = pull_body(pull)
        if parse_mirror_body(body) is None:
            return False

        labels = labels_from_pull(pull)
        if GITCODE_CLA_NO_LABEL not in labels:
            return False

        try:
            self._client.pulls.remove_label(
                number=pr_number,
                label=GITCODE_CLA_NO_LABEL,
                owner=self._target.gitcode_owner,
                repo=self._target.gitcode_repo,
            )
            self._client.pulls.add_labels(
                number=pr_number,
                labels=[GITCODE_CLA_YES_LABEL],
                owner=self._target.gitcode_owner,
                repo=self._target.gitcode_repo,
            )
        except GitCodeAPIError as exc:
            log(
                "bot2",
                f"gitcode PR #{pr_number} CLA label flip failed: {exc}",
            )
            return False

        log(
            "bot2",
            f"gitcode PR #{pr_number} CLA label flipped "
            f"{GITCODE_CLA_NO_LABEL} -> {GITCODE_CLA_YES_LABEL}",
        )
        return True

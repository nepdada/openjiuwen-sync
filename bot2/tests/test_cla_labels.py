from unittest.mock import MagicMock

from bot2_ci_writeback.cla_labels import (
    GITCODE_CLA_NO_LABEL,
    GITCODE_CLA_YES_LABEL,
    GitCodeClaLabelService,
    _cla_flip_eligible,
)
from shared.backport_pr import BACKPORT_TITLE_MARKER
from shared.config.mirror_map import MirrorTarget

META_BODY = """<!-- bot1-mirror-meta -->
github_pr: 1
github_repo: org/repo
head_sha: abc
base_branch: main
<!-- /bot1-mirror-meta -->"""


def test_flips_cla_no_to_yes() -> None:
    client = MagicMock()
    client.pulls.get.return_value = {
        "body": META_BODY,
        "labels": [{"name": GITCODE_CLA_NO_LABEL}, {"name": "ci-pipeline-running"}],
    }
    svc = GitCodeClaLabelService(client, MirrorTarget("openJiuwen", "test-sync"))

    assert svc.maybe_flip_cla_label(17) is True
    client.pulls.remove_label.assert_called_once_with(
        number=17,
        label=GITCODE_CLA_NO_LABEL,
        owner="openJiuwen",
        repo="test-sync",
    )
    client.pulls.add_labels.assert_called_once_with(
        number=17,
        labels=[GITCODE_CLA_YES_LABEL],
        owner="openJiuwen",
        repo="test-sync",
    )


def test_skips_when_cla_no_missing() -> None:
    client = MagicMock()
    client.pulls.get.return_value = {
        "body": META_BODY,
        "labels": [{"name": GITCODE_CLA_YES_LABEL}],
    }
    svc = GitCodeClaLabelService(client, MirrorTarget("openJiuwen", "test-sync"))

    assert svc.maybe_flip_cla_label(17) is False
    client.pulls.remove_label.assert_not_called()
    client.pulls.add_labels.assert_not_called()


def test_skips_non_mirror_pr_without_backport_title() -> None:
    client = MagicMock()
    client.pulls.get.return_value = {
        "title": "normal feature",
        "body": "regular pr",
        "labels": [{"name": GITCODE_CLA_NO_LABEL}],
    }
    svc = GitCodeClaLabelService(client, MirrorTarget("openJiuwen", "test-sync"))

    assert svc.maybe_flip_cla_label(17) is False
    client.pulls.remove_label.assert_not_called()


def test_flips_backport_title_without_mirror_meta() -> None:
    client = MagicMock()
    client.pulls.get.return_value = {
        "title": f"[{BACKPORT_TITLE_MARKER}] sync something",
        "body": "native gitcode pr",
        "labels": [{"name": GITCODE_CLA_NO_LABEL}],
    }
    svc = GitCodeClaLabelService(client, MirrorTarget("openJiuwen", "jiuwenswarm"))

    assert svc.maybe_flip_cla_label(99) is True
    client.pulls.remove_label.assert_called_once()
    client.pulls.add_labels.assert_called_once_with(
        number=99,
        labels=[GITCODE_CLA_YES_LABEL],
        owner="openJiuwen",
        repo="jiuwenswarm",
    )


def test_cla_flip_eligible_helpers() -> None:
    assert _cla_flip_eligible({"body": META_BODY, "title": "x"}) is True
    assert _cla_flip_eligible(
        {"body": "no meta", "title": f"has {BACKPORT_TITLE_MARKER}"}
    ) is True
    assert _cla_flip_eligible({"body": "no meta", "title": "plain"}) is False
    # English "backport" alone is not enough — marker is Chinese 「回合」.
    assert _cla_flip_eligible({"body": "no meta", "title": "backport fix"}) is False

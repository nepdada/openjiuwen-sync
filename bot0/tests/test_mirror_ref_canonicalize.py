"""Bot0 canonicalizes former GitHub repo names found in MR-body metadata."""

from __future__ import annotations

from bot0_gitcode_sync.handler import MergeEventHandler
from bot0_gitcode_sync.metadata import parse_github_mirror_ref
from bot0_gitcode_sync.state.store import StateStore
from shared.config.mirror_map import MirrorMap, MirrorTarget
from shared.config.repo_aliases import build_repo_aliases

from test_comment_sync import bot0_test_config


def _renamed_map() -> MirrorMap:
    entries = {
        "openJiuwen-ai/test-sync2": MirrorTarget(
            gitcode_owner="openJiuwen",
            gitcode_repo="test-sync2",
        )
    }
    return MirrorMap(
        entries=entries,
        github_fork_repos={"openJiuwen-ai/test-sync2": "openJiuwen-bot/bot0-branches"},
        aliases=build_repo_aliases(
            entries=entries,
            default=None,
            raw=(
                "openJiuwen-ai/test-sync=openJiuwen-ai/test-sync2 "
                "openJiuwen/test-sync=openJiuwen/test-sync2"
            ),
        ),
    )


def _handler(tmp_path, mirror_map: MirrorMap) -> MergeEventHandler:
    config = bot0_test_config(tmp_path, mirror_map=mirror_map)
    return MergeEventHandler(config, StateStore(config.state_file))


def _event(tmp_path):
    from bot0_gitcode_sync.models.events import parse_merge_event

    return parse_merge_event(
        {
            "object_attributes": {
                "iid": 5,
                "target_branch": "main",
                "merge_commit_sha": "1" * 40,
                "state": "merged",
                "action": "merge",
            },
            "project": {
                "namespace": "openJiuwen",
                "name": "test-sync2",
                "path_with_namespace": "openJiuwen/test-sync2",
            },
        }
    )


_STALE_BODY = "\n".join(
    [
        "<!-- bot1-mirror-meta -->",
        "github_pr: 116",
        "github_repo: openJiuwen-ai/test-sync",
        "<!-- /bot1-mirror-meta -->",
    ]
)


def test_stale_body_repo_is_rewritten_to_canonical(tmp_path) -> None:
    handler = _handler(tmp_path, _renamed_map())
    ref = parse_github_mirror_ref(_STALE_BODY)
    assert ref is not None
    assert ref.github_repo == "openJiuwen-ai/test-sync"

    finalized = handler._finalize_mirror_ref(ref, _event(tmp_path))
    assert finalized.github_repo == "openJiuwen-ai/test-sync2"
    assert finalized.github_pr == 116


def test_canonical_body_repo_is_untouched(tmp_path) -> None:
    handler = _handler(tmp_path, _renamed_map())
    body = _STALE_BODY.replace("test-sync", "test-sync2")
    ref = parse_github_mirror_ref(body)
    assert ref is not None

    finalized = handler._finalize_mirror_ref(ref, _event(tmp_path))
    assert finalized.github_repo == "openJiuwen-ai/test-sync2"


def test_repo_without_aliases_is_untouched(tmp_path) -> None:
    entries = {"acme/demo": MirrorTarget(gitcode_owner="acme", gitcode_repo="demo")}
    handler = _handler(tmp_path, MirrorMap(entries=entries))
    ref = parse_github_mirror_ref(_STALE_BODY)
    assert ref is not None

    finalized = handler._finalize_mirror_ref(ref, _event(tmp_path))
    assert finalized.github_repo == "openJiuwen-ai/test-sync"

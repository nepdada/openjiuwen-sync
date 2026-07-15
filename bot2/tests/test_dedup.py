from bot2_ci_writeback.models.ci_state import CIStatus
from bot2_ci_writeback.models.writeback import WritebackPayload
from bot2_ci_writeback.state.store import StateStore


def test_empty_state_file_loads_as_fresh_state(tmp_path) -> None:
    path = tmp_path / "state.json"
    path.write_text("", encoding="utf-8")
    store = StateStore(path)
    assert store.get_synced_comment_ids("org/mirror#1") == set()
    store.mark_comment_synced("org/mirror#1", "99")
    store.save()
    reloaded = StateStore(path)
    assert reloaded.get_synced_comment_ids("org/mirror#1") == {"99"}


def test_dedup_by_gitcode_comment_id(tmp_path) -> None:
    store = StateStore(tmp_path / "state.json")
    payload = WritebackPayload(
        github_repo="acme/demo",
        github_pr=1,
        head_sha="abc",
        status=CIStatus.SUCCESSFUL,
        comment_body="html",
        gitcode_comment_id="42",
    )
    assert store.is_duplicate(payload) is False
    store.mark_written(payload, written_at="2026-01-01T00:00:00Z")
    assert store.is_duplicate(payload) is True


def test_synced_comment_ids_persist(tmp_path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("org", "mirror", 456)
    store.mark_comment_synced(key, "1111")
    store.mark_comment_synced(key, "2222")
    store.save()
    reloaded = StateStore(tmp_path / "state.json")
    assert reloaded.get_synced_comment_ids(key) == {"1111", "2222"}


def test_synced_github_comment_ids_and_reverse_map_persist(tmp_path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("org", "mirror", 456)
    store.mark_gitcode_comment_from_github(key, "9001", "gc-55", kind="issue")
    store.mark_gitcode_comment_from_github(key, "9002", "gc-66", kind="review")
    store.save()
    reloaded = StateStore(tmp_path / "state.json")
    assert reloaded.get_synced_github_comment_ids(key) == {"9001", "9002"}
    assert reloaded.get_gitcode_comment_id_from_github(key, "9001") == "gc-55"
    assert reloaded.get_gitcode_comment_id_from_github(key, "9002") == "gc-66"
    assert reloaded.is_gitcode_review_comment_from_github(key, "9002") is True
    assert reloaded.is_gitcode_review_comment_from_github(key, "9001") is False

    store.mark_github_comment_id(key, "gc-parent", 42, kind="review")
    assert store.find_gitcode_id_for_github_comment(key, 42) == "gc-parent"
    assert store.find_gitcode_id_for_github_comment(key, 9001) == "gc-55"


def test_cleanup_archive_persist(tmp_path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("org", "mirror", 456)
    store.mark_cleaned_up(key, cleaned_up_at="2026-01-01T00:00:00Z")
    store.save()
    reloaded = StateStore(tmp_path / "state.json")
    assert reloaded.is_cleaned_up(key) is True


def test_list_tracked_gitcode_pr_numbers_positional_include_cleaned(tmp_path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("org", "mirror", 10)
    store.mark_cleaned_up(key, cleaned_up_at="2026-01-01T00:00:00Z")
    store.mark_comment_synced(StateStore.gitcode_pr_key("org", "mirror", 11), "1")

    assert store.list_tracked_gitcode_pr_numbers("org", "mirror", False) == [11]
    assert store.list_tracked_gitcode_pr_numbers("org", "mirror", True) == [10, 11]


def test_pending_retry_queue(tmp_path) -> None:
    store = StateStore(tmp_path / "state.json")
    payload = WritebackPayload(
        github_repo="acme/demo",
        github_pr=2,
        head_sha="def",
        status=CIStatus.FAILED,
        comment_body="failed html",
        gitcode_comment_id="de772738e6dab92174c0e86c052ccf9bed24f747",
    )
    assert (
        store.enqueue_pending(
            payload,
            gitcode_pr_number=99,
            source_branch="github-pr-2-abcdef1",
            created_at="2026-01-01T00:00:00Z",
            error="network",
            max_attempts=10,
        )
        is True
    )
    store.save()
    reloaded = StateStore(tmp_path / "state.json")
    pending = reloaded.list_pending()
    assert len(pending) == 1
    assert pending[0].gitcode_pr_number == 99


def test_pending_abandoned_after_max_attempts(tmp_path) -> None:
    store = StateStore(tmp_path / "state.json")
    payload = WritebackPayload(
        github_repo="acme/demo",
        github_pr=2,
        head_sha="def",
        status=CIStatus.FAILED,
        comment_body="failed html",
        gitcode_comment_id="42",
    )
    assert (
        store.enqueue_pending(
            payload,
            gitcode_pr_number=1,
            source_branch="github-pr-1",
            created_at="t0",
            error="e1",
            max_attempts=3,
        )
        is True
    )
    assert (
        store.enqueue_pending(
            payload,
            gitcode_pr_number=1,
            source_branch="github-pr-1",
            created_at="t0",
            error="e2",
            max_attempts=3,
        )
        is True
    )
    # attempts becomes 3 → abandon and remove
    assert (
        store.enqueue_pending(
            payload,
            gitcode_pr_number=1,
            source_branch="github-pr-1",
            created_at="t0",
            error="e3",
            max_attempts=3,
        )
        is False
    )
    assert store.list_pending() == []

from pathlib import Path

from bot1_pr_mirror.models.state import Bot2Fields, MirrorSyncRecord
from bot1_pr_mirror.state import JsonFileStateStore


def test_json_state_store_idempotent_delivery(tmp_path: Path) -> None:
    store = JsonFileStateStore(tmp_path / "state.json")
    assert not store.is_delivery_processed("delivery-1")
    store.mark_delivery_processed("delivery-1", action="opened", state_key="acme/demo#1")
    assert store.is_delivery_processed("delivery-1")


def test_upsert_and_query_sync(tmp_path: Path) -> None:
    store = JsonFileStateStore(tmp_path / "state.json")
    record = MirrorSyncRecord(
        state_key="acme/demo#123",
        github_pr=123,
        github_repo="acme/demo",
        mirror_branch="github-pr-123",
        base_branch="main",
        gitcode_owner="gc-org",
        gitcode_repo="demo-mirror",
        gitcode_pr_number=9,
        last_head_sha="abc",
        bot2=Bot2Fields(writeback_status="pending"),
    )
    store.upsert_sync(record)
    found = store.find_by_github_pr("acme/demo", 123)
    assert found is not None
    assert found.gitcode_pr_number == 9
    assert found.bot2.writeback_status == "pending"


def test_pending_pr_queue(tmp_path: Path) -> None:
    from bot1_pr_mirror.models.state import PendingPR

    store = JsonFileStateStore(tmp_path / "state.json")
    pending = PendingPR(
        state_key="acme/demo#123",
        github_repo="acme/demo",
        github_pr=123,
        head_repo="acme/demo",
        head_ref="feature",
        head_sha="abc123",
        base_repo="acme/demo",
        base_ref="main",
        base_sha="def456",
        pr_title="Test PR",
        pr_url="https://github.com/acme/demo/pull/123",
        last_action="opened",
        queued_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
    )
    store.add_pending_pr(pending)
    found = store.get_pending_pr("acme/demo#123")
    assert found is not None
    assert found.github_pr == 123

    reloaded = JsonFileStateStore(tmp_path / "state.json")
    assert len(reloaded.list_pending_prs()) == 1

    store.remove_pending_pr("acme/demo#123")
    assert store.get_pending_pr("acme/demo#123") is None


def test_pending_pr_cla_guidance_posted_roundtrip(tmp_path: Path) -> None:
    from bot1_pr_mirror.models.state import PendingPR

    store = JsonFileStateStore(tmp_path / "state.json")
    pending = PendingPR(
        state_key="acme/demo#123",
        github_repo="acme/demo",
        github_pr=123,
        head_repo="acme/demo",
        head_ref="feature",
        head_sha="abc123",
        base_repo="acme/demo",
        base_ref="main",
        base_sha="def456",
        pr_title="Test PR",
        pr_url="https://github.com/acme/demo/pull/123",
        last_action="opened",
        queued_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
        github_user="octocat",
        cla_guidance_posted=True,
    )
    store.add_pending_pr(pending)

    reloaded = JsonFileStateStore(tmp_path / "state.json")
    found = reloaded.get_pending_pr("acme/demo#123")
    assert found is not None
    assert found.cla_guidance_posted is True
    assert found.github_user == "octocat"


def test_pending_pr_cla_recheck_head_sha_roundtrip(tmp_path: Path) -> None:
    from bot1_pr_mirror.models.state import PendingPR

    store = JsonFileStateStore(tmp_path / "state.json")
    pending = PendingPR(
        state_key="acme/demo#123",
        github_repo="acme/demo",
        github_pr=123,
        head_repo="acme/demo",
        head_ref="feature",
        head_sha="abc123",
        base_repo="acme/demo",
        base_ref="main",
        base_sha="def456",
        pr_title="Test PR",
        pr_url="https://github.com/acme/demo/pull/123",
        last_action="opened",
        queued_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
        cla_recheck_head_sha="abc123",
    )
    store.add_pending_pr(pending)

    reloaded = JsonFileStateStore(tmp_path / "state.json")
    found = reloaded.get_pending_pr("acme/demo#123")
    assert found is not None
    assert found.cla_recheck_head_sha == "abc123"

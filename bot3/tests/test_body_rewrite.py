"""Tests for Bot3 cross-platform body link rewrite."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from shared.config.mirror_map import MirrorMap, MirrorTarget

from bot3_issue_sync.body_rewrite import BodyRewriter
from bot3_issue_sync.config import Bot3Config, load_config
from bot3_issue_sync.echo import hash_user_body, normalize_user_body
from bot3_issue_sync.events import IssueOpened, IssueUpdated
from bot3_issue_sync.github_events import GitHubIssueEdited
from bot3_issue_sync.processor import IssueSyncProcessor
from bot3_issue_sync.reverse_processor import ReverseIssueSyncProcessor
from bot3_issue_sync.state import IssueMapping, StateStore


def _cfg(tmp_path: Path) -> Bot3Config:
    return Bot3Config(
        github_app=None,  # type: ignore[arg-type]
        mirror_map=MirrorMap(entries={"gh/repo": MirrorTarget("gc", "repo")}),
        data_dir=tmp_path,
        state_file=tmp_path / "state.json",
        host="127.0.0.1",
        port=8080,
        webhook_secret="",
        enable_reopen_sync=True,
        api_retry_attempts=1,
        api_timeout_seconds=1,
    )


class FakeGH:
    def __init__(self) -> None:
        self.created: list[tuple[str, str, str]] = []
        self.updated: list[tuple[str, int, dict[str, Any]]] = []
        self.issues: list[dict[str, Any]] = []
        self._next = 1

    def create_issue(self, repo: str, title: str, body: str) -> dict[str, Any]:
        number = self._next
        self._next += 1
        self.created.append((repo, title, body))
        return {"number": number, "node_id": f"I_{number}"}

    def update_issue(self, repo: str, number: int, **kwargs: Any) -> dict[str, Any]:
        self.updated.append((repo, number, kwargs))
        return {"number": number, **kwargs}

    def close_issue(self, repo: str, number: int) -> None:
        self.updated.append((repo, number, {"state": "closed"}))

    def list_issues(self, repo: str, **kwargs: Any) -> list[dict[str, Any]]:
        return list(self.issues)


class FakeGitCode:
    def __init__(self) -> None:
        self.created: list[tuple[str, str, str]] = []
        self.updated: list[tuple[str, int, dict[str, Any]]] = []
        self._next = 1

    def create_issue(
        self, repo: str, title: str, body: str, **kwargs: Any
    ) -> dict[str, Any]:
        number = self._next
        self._next += 1
        self.created.append((repo, title, body))
        return {"number": number, "id": number * 10}

    def update_issue(self, repo: str, number: int, **kwargs: Any) -> dict[str, Any]:
        self.updated.append((repo, number, kwargs))
        return {}

    def ensure_label(self, repo: str, label: str) -> None:
        return None


def test_body_rewriter_maps_issue_and_neutralizes_bare_hash(tmp_path: Path) -> None:
    state = StateStore(tmp_path / "state.json")
    state.put_issue(
        IssueMapping("gc/repo", 18, "gh/repo", 42)
    )
    state.save()
    rewriter = BodyRewriter(state)
    out = rewriter.gitcode_to_github(
        "See [#18](https://gitcode.com/gc/repo/issues/18) and also #9.",
        github_repo="gh/repo",
    )
    assert "#42" in out
    assert "#\u200b9" in out
    assert "[#18]" not in out


def test_body_rewriter_reverse_maps_github_hash(tmp_path: Path) -> None:
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 18, "gh/repo", 42))
    state.save()
    out = BodyRewriter(state).github_to_gitcode(
        "Fixes #42", github_repo="gh/repo"
    )
    assert out == "Fixes [#18](https://gitcode.com/gc/repo/issues/18)"


def test_body_rewriter_pr_via_bot1_state(tmp_path: Path) -> None:
    bot1 = tmp_path / "bot1-state.json"
    bot1.write_text(
        """
        {"syncs": {"gh/repo#9": {
            "status": "active",
            "github_repo": "gh/repo",
            "github_pr": 9,
            "gitcode_owner": "gc",
            "gitcode_repo": "repo",
            "gitcode_pr_number": 70
        }}}
        """,
        encoding="utf-8",
    )
    state = StateStore(tmp_path / "state.json")
    rewriter = BodyRewriter(state, bot1_state_file=bot1)
    out = rewriter.gitcode_to_github(
        "[!70](https://gitcode.com/gc/repo/merge_requests/70)",
        github_repo="gh/repo",
    )
    assert out == "#9"


def test_forward_create_rewrites_links_and_hashes_destination(
    tmp_path: Path,
) -> None:
    cfg = _cfg(tmp_path)
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 18, "gh/repo", 42))
    state.save()
    gh = FakeGH()
    processor = IssueSyncProcessor(cfg, state, gh)
    body = "See [#18](https://gitcode.com/gc/repo/issues/18) and #9"
    event = IssueOpened(
        gitcode_repo="gc/repo",
        gitcode_issue_number=7,
        gitcode_issue_id="77",
        title="T",
        body=body,
        html_url="https://gitcode.example/gc/repo/issues/7",
        delivery_id=None,
    )
    assert processor.process(event) == "created"
    assert len(gh.created) == 1
    # Post-create body update carries rewrite.
    rendered_updates = [u for u in gh.updated if "body" in u[2]]
    assert rendered_updates
    written = rendered_updates[0][2]["body"]
    assert "#42" in written
    assert "#\u200b9" in written
    mapping = state.get_issue("gc/repo", 7)
    assert mapping is not None
    expected = BodyRewriter(state).gitcode_to_github(
        normalize_user_body(body), github_repo="gh/repo"
    )
    assert mapping.body_hash == hash_user_body(expected)
    assert mapping.body_hash != hash_user_body(body)


def test_reverse_edit_echo_after_forward_rewrite(tmp_path: Path) -> None:
    """GitHub bounce of a rewritten forward write must not write back to GitCode."""
    from bot3_issue_sync.echo import hash_title

    cfg = _cfg(tmp_path)
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 18, "gh/repo", 42))
    # Simulate forward write: destination (GitHub) user body is rewritten.
    rewritten = BodyRewriter(state).gitcode_to_github(
        "See [#18](https://gitcode.com/gc/repo/issues/18)",
        github_repo="gh/repo",
    )
    assert rewritten == "See #42"
    state.put_issue(
        IssueMapping(
            "gc/repo",
            7,
            "gh/repo",
            21,
            body_hash=hash_user_body(rewritten),
            github_body_hash=hash_user_body(rewritten),
            title_hash=hash_title("T"),
            last_write_source="github",
        )
    )
    state.save()
    gitcode = FakeGitCode()
    event = GitHubIssueEdited(
        github_repo="gh/repo",
        github_issue_number=21,
        title="T",
        body=rewritten,
        html_url="https://github.com/gh/repo/issues/21",
        actor_login="alice",
        delivery_id=None,
        labels=(),
        issue_type=None,
        state="open",
    )
    assert ReverseIssueSyncProcessor(cfg, state, gitcode).process(event) == "skipped"
    assert gitcode.updated == []


def test_forward_edit_echo_after_reverse_rewrite(tmp_path: Path) -> None:
    """GitCode bounce of a rewritten reverse write must not write back to GitHub."""
    from bot3_issue_sync.echo import hash_title

    cfg = _cfg(tmp_path)
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 18, "gh/repo", 42))
    rewritten = BodyRewriter(state).github_to_gitcode(
        "Fixes #42", github_repo="gh/repo"
    )
    state.put_issue(
        IssueMapping(
            "gc/repo",
            7,
            "gh/repo",
            21,
            body_hash=hash_user_body(rewritten),
            gitcode_body_hash=hash_user_body(rewritten),
            title_hash=hash_title("T"),
            last_write_source="gitcode",
        )
    )
    state.save()
    gh = FakeGH()
    event = IssueUpdated(
        gitcode_repo="gc/repo",
        gitcode_issue_number=7,
        gitcode_issue_id="77",
        title="T",
        body=rewritten,
        html_url="https://gitcode.example/gc/repo/issues/7",
        delivery_id=None,
    )
    assert IssueSyncProcessor(cfg, state, gh).process(event) == "skipped"
    assert gh.updated == []


def test_load_config_optional_pr_state_files(
    monkeypatch, tmp_path: Path, github_app_env
) -> None:
    monkeypatch.setenv("BOT_MIRROR_MAP", "gh-org/repo:gc-org/repo")
    monkeypatch.setenv("BOT3_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BOT3_BOT1_STATE_FILE", str(tmp_path / "bot1.json"))
    monkeypatch.setenv("BOT3_BOT4_STATE_FILE", str(tmp_path / "bot4.json"))
    monkeypatch.setenv("BOT3_BOT0_STATE_FILE", str(tmp_path / "bot0.json"))
    cfg = load_config()
    assert cfg.bot1_state_file == tmp_path / "bot1.json"
    assert cfg.bot4_state_file == tmp_path / "bot4.json"
    assert cfg.bot0_state_file == tmp_path / "bot0.json"


def _renamed_map() -> MirrorMap:
    from shared.config.repo_aliases import build_repo_aliases

    entries = {
        "gh/new": MirrorTarget("gc", "new"),
        "gh/other": MirrorTarget("gc", "other"),
    }
    return MirrorMap(
        entries=entries,
        aliases=build_repo_aliases(
            entries=entries,
            default=None,
            raw="gh/old=gh/new gc/old=gc/new",
        ),
    )


def test_body_rewriter_pr_via_bot1_former_gitcode_name(tmp_path: Path) -> None:
    bot1 = tmp_path / "bot1-state.json"
    bot1.write_text(
        """
        {"syncs": {"gh/old#9": {
            "status": "active",
            "github_repo": "gh/old",
            "github_pr": 9,
            "gitcode_owner": "gc",
            "gitcode_repo": "old",
            "gitcode_pr_number": 70
        }}}
        """,
        encoding="utf-8",
    )
    state = StateStore(tmp_path / "state.json", mirror_map=_renamed_map())
    rewriter = BodyRewriter(state, bot1_state_file=bot1)
    out = rewriter.gitcode_to_github(
        "[!70](https://gitcode.com/gc/new/merge_requests/70)",
        github_repo="gh/new",
    )
    assert out == "#9"


def test_body_rewriter_pr_via_bot0_former_gitcode_name(tmp_path: Path) -> None:
    import json

    bot0 = tmp_path / "bot0-state.json"
    bot0.write_text(
        json.dumps(
            {
                "native_exports": {
                    "gc/old#46:abc": {
                        "gitcode_repo": "gc/old",
                        "merge_request_id": 46,
                        "merge_commit_sha": "abc",
                        "github_repo": "gh/old",
                        "github_pr_number": 120,
                        "export_status": "merged",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    state = StateStore(tmp_path / "state.json", mirror_map=_renamed_map())
    rewriter = BodyRewriter(state, bot0_state_file=bot0)
    out = rewriter.gitcode_to_github(
        "[!46](https://gitcode.com/gc/new/merge_requests/46)",
        github_repo="gh/new",
    )
    assert out == "#120"

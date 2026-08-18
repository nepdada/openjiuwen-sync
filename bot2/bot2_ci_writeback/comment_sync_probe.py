"""Manual probe for Bot 2 comment sync rules (dry-run or one-off writeback).

Use this to test blacklist/whitelist comment filtering on a specific
GitHub PR ↔ GitCode MR pair without changing production Bot 2 poll settings.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Optional

from gitcode_api import GitCode

from bot2_ci_writeback.config import Bot2Config, load_config, resolve_probe_state_file
from bot2_ci_writeback.processor import CIResultProcessor
from bot2_ci_writeback.scanner.ci_comment import (
    SYNC_MODE_ALLOWLIST,
    SYNC_MODE_DENYLIST,
    GitCodeComment,
    comment_sort_key,
    comment_sync_decision,
    normalize_sync_mode,
    should_sync_comment,
)
from bot2_ci_writeback.scanner.review_comment import is_review_comment_target
from bot2_ci_writeback.scanner.gitcode_scanner import GitCodeScanner
from bot2_ci_writeback.state.store import StateStore
from bot2_ci_writeback.writeback.github_client import GitHubWritebackClient
from shared.config.mirror_map import MirrorTarget
from shared.logging.console import log


@dataclass(frozen=True)
class CommentProbeRow:
    comment_id: str
    author: str
    created_at: str
    source: str
    discussion_id: str
    parent_comment_id: str
    is_reply: bool
    note_type: str
    file_path: str
    line: int
    has_suggestion: bool
    review_comment_target: bool
    action: str
    reason: str
    preview: str
    already_synced: bool = False
    would_write: bool = False


def _preview_body(body: str, *, limit: int = 120) -> str:
    text = " ".join((body or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def classify_comments(
    comments: list[GitCodeComment],
    *,
    mode: str,
    synced_ids: set[str],
    force: bool = False,
) -> list[CommentProbeRow]:
    rows: list[CommentProbeRow] = []
    for comment in sorted(comments, key=comment_sort_key):
        should_sync, reason = comment_sync_decision(comment, mode=mode)
        already = comment.comment_id in synced_ids
        rows.append(
            CommentProbeRow(
                comment_id=comment.comment_id,
                author=comment.author or "-",
                created_at=comment.created_at,
                source=comment.source,
                discussion_id=comment.discussion_id,
                parent_comment_id=comment.parent_comment_id,
                is_reply=comment.is_reply,
                note_type=comment.note_type,
                file_path=comment.file_path,
                line=comment.line,
                has_suggestion=comment.has_suggestion,
                review_comment_target=is_review_comment_target(comment),
                action="sync" if should_sync else "skip",
                reason=reason,
                preview=_preview_body(comment.body),
                already_synced=already,
                would_write=should_sync and (not already or force),
            )
        )
    return rows


def _resolve_gitcode_target(
    config: Bot2Config,
    *,
    gitcode_owner: str,
    gitcode_repo: str,
) -> MirrorTarget:
    gc_full = f"{gitcode_owner}/{gitcode_repo}"
    for target in config.mirror_map.unique_gitcode_targets():
        if target.full_name == gc_full:
            return target
    return MirrorTarget(gitcode_owner=gitcode_owner, gitcode_repo=gitcode_repo)


def _github_state_label(client: GitHubWritebackClient, github_repo: str, github_pr: int) -> str:
    try:
        state = client.get_pr_state(github_repo, github_pr)
    except Exception as exc:
        return f"lookup_failed:{exc}"
    return state or "unknown"


def _expand_comment_ids_with_parents(
    comments_by_id: dict[str, GitCodeComment],
    selected_ids: set[str],
) -> list[str]:
    """Return selected ids plus any missing parent chain, roots first."""
    expanded: set[str] = set()
    for comment_id in selected_ids:
        current = comments_by_id.get(comment_id)
        if current is None:
            expanded.add(comment_id)
            continue
        chain: list[str] = []
        seen: set[str] = set()
        while current is not None and current.comment_id not in seen:
            seen.add(current.comment_id)
            chain.append(current.comment_id)
            parent_id = (current.parent_comment_id or "").strip()
            if not parent_id:
                break
            current = comments_by_id.get(parent_id)
        expanded.update(reversed(chain))
    present = [comments_by_id[cid] for cid in expanded if cid in comments_by_id]
    return [item.comment_id for item in sorted(present, key=comment_sort_key)]


def _undo_probe_comments(
    *,
    store: StateStore,
    github: GitHubWritebackClient,
    sync_key: str,
    github_repo: str,
    comment_ids: Optional[set[str]],
) -> dict[str, Any]:
    mapping = store.list_probe_github_comment_ids(sync_key)
    review_ids = store.list_probe_github_review_comment_ids(sync_key)
    if not mapping and not comment_ids:
        return {
            "ok": True,
            "undo": True,
            "deleted": [],
            "skipped": [],
            "message": "no probe-written comments in state for this MR",
        }

    targets = set(comment_ids) if comment_ids else set(mapping)
    unknown = sorted(target for target in (comment_ids or set()) if target not in mapping)

    # Always clear local probe state for rewrite targets, even when no GitHub id
    # was recorded (e.g. duplicate-skip left synced_comment_ids without mapping).
    github_deletes: list[tuple[str, int]] = []
    for gitcode_comment_id in sorted(targets):
        mapped_id = mapping.get(gitcode_comment_id)
        if mapped_id is None:
            store.clear_probe_comment_record(sync_key, gitcode_comment_id)
            continue
        github_deletes.append((gitcode_comment_id, int(mapped_id)))

    delete_order = sorted(github_deletes, key=lambda item: item[1], reverse=True)

    deleted: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for gitcode_comment_id, github_comment_id in delete_order:
        store.clear_probe_comment_record(sync_key, gitcode_comment_id)
        try:
            if gitcode_comment_id in review_ids:
                github.delete_pull_review_comment(github_repo, github_comment_id)
            else:
                github.delete_issue_comment(github_comment_id)
            deleted.append(
                {
                    "gitcode_comment_id": gitcode_comment_id,
                    "github_comment_id": github_comment_id,
                    "comment_kind": "review" if gitcode_comment_id in review_ids else "issue",
                }
            )
        except Exception as exc:
            skipped.append(
                {
                    "gitcode_comment_id": gitcode_comment_id,
                    "github_comment_id": github_comment_id,
                    "reason": str(exc),
                }
            )
    store.save()
    return {
        "ok": True,
        "undo": True,
        "deleted": deleted,
        "skipped": skipped,
        "unknown_ids": unknown,
        "cleared_without_github_mapping": sorted(
            target for target in targets if target not in {item[0] for item in github_deletes}
        ),
    }


def _syncable_comment_ids(
    comments: list[GitCodeComment],
    *,
    mode: str,
) -> set[str]:
    return {
        item.comment_id
        for item in comments
        if should_sync_comment(item, mode=mode)
    }


def _build_all_ci_results(
    scanner: GitCodeScanner,
    *,
    pr_number: int,
    labels: list[str],
    comments: list[GitCodeComment],
    synced_ids: set[str],
    mode: str,
    force: bool,
) -> tuple[list[Any], list[str]]:
    """Build CI results for every unsynced syncable comment on the MR."""
    from bot2_ci_writeback.models.ci_state import CIResult

    results: list[CIResult] = []
    skipped: list[str] = []
    for comment in sorted(comments, key=comment_sort_key):
        if not should_sync_comment(comment, mode=mode):
            continue
        if not force and comment.comment_id in synced_ids:
            skipped.append(f"{comment.comment_id}:already_synced")
            continue
        result = scanner._comment_to_ci_result(  # noqa: SLF001
            pr_number=pr_number,
            labels=labels,
            comment=comment,
        )
        if result is None:
            skipped.append(f"{comment.comment_id}:no_ci_result")
            continue
        results.append(result)
    return results, skipped


def _build_selected_ci_results(
    scanner: GitCodeScanner,
    *,
    pr_number: int,
    labels: list[str],
    comments: list[GitCodeComment],
    selected_ids: set[str],
    synced_ids: set[str],
    mode: str,
    force: bool,
) -> tuple[list[Any], list[str], list[str], list[str]]:
    from bot2_ci_writeback.models.ci_state import CIResult

    comments_by_id = {item.comment_id: item for item in comments}
    missing = sorted(selected_ids - set(comments_by_id))
    ordered_ids = _expand_comment_ids_with_parents(comments_by_id, selected_ids)
    results: list[CIResult] = []
    skipped: list[str] = []
    write_ids: list[str] = []
    for comment_id in ordered_ids:
        comment = comments_by_id.get(comment_id)
        if comment is None:
            continue
        write_ids.append(comment_id)
        if not force and comment_id in synced_ids:
            skipped.append(f"{comment_id}:already_synced")
            continue
        if not should_sync_comment(comment, mode=mode):
            skipped.append(f"{comment_id}:not_syncable")
            continue
        result = scanner._comment_to_ci_result(  # noqa: SLF001
            pr_number=pr_number,
            labels=labels,
            comment=comment,
        )
        if result is None:
            skipped.append(f"{comment_id}:no_ci_result")
            continue
        results.append(result)
    return results, missing, skipped, write_ids


def run_probe(
    *,
    config: Bot2Config,
    github_repo: str,
    github_pr: int,
    gitcode_owner: str,
    gitcode_repo: str,
    gitcode_mr: int,
    mode: str,
    state_file: Path,
    write: bool,
    comment_ids: Optional[set[str]] = None,
    undo: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    target = _resolve_gitcode_target(
        config,
        gitcode_owner=gitcode_owner,
        gitcode_repo=gitcode_repo,
    )
    probe_config = replace(config, comment_sync_mode=mode, state_file=state_file)
    store = StateStore(state_file)
    sync_key = StateStore.gitcode_pr_key(gitcode_owner, gitcode_repo, gitcode_mr)
    synced_ids = store.get_synced_comment_ids(sync_key)

    gitcode = GitCode(
        api_key=config.gitcode_token,
        owner=target.gitcode_owner,
        repo=target.gitcode_repo,
    )
    github = GitHubWritebackClient(config.github_token)
    try:
        if undo:
            undo_report = _undo_probe_comments(
                store=store,
                github=github,
                sync_key=sync_key,
                github_repo=github_repo,
                comment_ids=comment_ids,
            )
            if not write:
                return undo_report

        scanner = GitCodeScanner(
            gitcode,
            target,
            comment_sync_mode=mode,
            max_comments_per_pr=int(os.getenv("BOT2_MAX_COMMENTS_PER_PR", "10")),
        )
        snapshot = scanner.scan_pr_for_probe(
            gitcode_mr,
            synced_comment_ids=synced_ids,
            github_pr_open=github.is_pr_open,
        )
        if snapshot is None:
            return {
                "ok": False,
                "error": (
                    f"gitcode MR #{gitcode_mr} not found or not a Bot1 mirror "
                    f"({target.full_name})"
                ),
            }

        meta = snapshot.metadata
        mapping_ok = (
            config.mirror_map.same_github(meta.github_repo, github_repo)
            and meta.github_pr == github_pr
        )
        comments = scanner._list_comments(gitcode_mr)  # noqa: SLF001
        rows = classify_comments(
            comments,
            mode=mode,
            synced_ids=synced_ids,
            force=force and write,
        )

        result: dict[str, Any] = {
            "ok": True,
            "mode": mode,
            "github": {
                "repo": github_repo,
                "pr": github_pr,
                "state": _github_state_label(github, github_repo, github_pr),
            },
            "gitcode": {
                "repo": target.full_name,
                "mr": gitcode_mr,
                "state": snapshot.gitcode_state,
            },
            "mirror_metadata": {
                "github_repo": meta.github_repo,
                "github_pr": meta.github_pr,
                "head_sha": meta.head_sha,
                "mapping_matches_input": mapping_ok,
            },
            "probe_state_file": str(state_file),
            "summary": {
                "total_comments": len(rows),
                "sync": sum(1 for row in rows if row.action == "sync"),
                "skip": sum(1 for row in rows if row.action == "skip"),
                "already_synced": sum(1 for row in rows if row.already_synced),
                "would_write": sum(1 for row in rows if row.would_write),
                "thread_replies": sum(1 for row in rows if row.parent_comment_id),
                "review_comment_targets": sum(1 for row in rows if row.review_comment_target),
            },
            "comments": [asdict(row) for row in rows],
        }

        if not mapping_ok:
            result["warning"] = (
                "GitCode MR metadata does not match --github-repo/--github-pr; "
                "writeback would still target metadata values"
            )

        if comment_ids:
            comments_by_id = {item.comment_id: item for item in comments}
            selected_rows = [comments_by_id[cid] for cid in comment_ids if cid in comments_by_id]
            result["selected_comment_ids"] = sorted(comment_ids)
            result["selected_comments"] = [
                {
                    "comment_id": item.comment_id,
                    "author": item.author,
                    "parent_comment_id": item.parent_comment_id,
                    "is_reply": item.is_reply,
                    "body": item.body,
                }
                for item in sorted(selected_rows, key=comment_sort_key)
            ]

        if write:
            write_scope = "selected" if comment_ids else "all"
            result["write_scope"] = write_scope
            if comment_ids:
                if force:
                    expanded = set(
                        _expand_comment_ids_with_parents(
                            {item.comment_id: item for item in comments},
                            comment_ids,
                        )
                    )
                    _undo_probe_comments(
                        store=store,
                        github=github,
                        sync_key=sync_key,
                        github_repo=github_repo,
                        comment_ids=expanded,
                    )
                ci_results, missing, write_skipped, expanded_ids = _build_selected_ci_results(
                    scanner,
                    pr_number=gitcode_mr,
                    labels=snapshot.labels,
                    comments=comments,
                    selected_ids=comment_ids,
                    synced_ids=store.get_synced_comment_ids(sync_key),
                    mode=mode,
                    force=force,
                )
                snapshot.ci_results = ci_results
                snapshot.ci_result = ci_results[-1] if ci_results else None
                result["expanded_comment_ids"] = expanded_ids
                result["missing_comment_ids"] = missing
                result["write_skipped"] = write_skipped
            else:
                if force:
                    all_syncable = _syncable_comment_ids(comments, mode=mode)
                    _undo_probe_comments(
                        store=store,
                        github=github,
                        sync_key=sync_key,
                        github_repo=github_repo,
                        comment_ids=all_syncable or None,
                    )
                ci_results, write_skipped = _build_all_ci_results(
                    scanner,
                    pr_number=gitcode_mr,
                    labels=snapshot.labels,
                    comments=comments,
                    synced_ids=store.get_synced_comment_ids(sync_key),
                    mode=mode,
                    force=force,
                )
                snapshot.ci_results = ci_results
                snapshot.ci_result = ci_results[-1] if ci_results else None
                result["write_comment_ids"] = [item.gitcode_comment_id for item in ci_results]
                result["write_skipped"] = write_skipped
            with CIResultProcessor(probe_config, store, github_client=github) as processor:
                outcomes = processor.process_snapshot(snapshot)
            _save_probe_state(store, result)
            result["write"] = True
            result["force"] = force
            result["outcomes"] = [item.to_audit_dict() for item in outcomes]
            if undo:
                result["undo"] = undo_report
        else:
            result["write"] = False
            if undo:
                result["undo"] = undo_report
                _save_probe_state(store, result)

        return result
    finally:
        gitcode.close()
        github.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Probe Bot 2 comment sync rules for one GitHub PR ↔ GitCode MR pair. "
            "Default is dry-run (preview only). Omit --comment-id to scan/write the "
            "entire MR; use --write to post all unsynced syncable comments."
        ),
    )
    parser.add_argument("--github-repo", required=True, help="e.g. openJiuwen-ai/agent-core")
    parser.add_argument("--github-pr", type=int, required=True, help="GitHub PR number")
    parser.add_argument("--gitcode-owner", required=True, help="GitCode org/user")
    parser.add_argument("--gitcode-repo", required=True, help="GitCode mirror repo name")
    parser.add_argument("--gitcode-mr", type=int, required=True, help="GitCode MR number")
    parser.add_argument(
        "--mode",
        default=SYNC_MODE_DENYLIST,
        choices=[SYNC_MODE_DENYLIST, SYNC_MODE_ALLOWLIST, "blacklist", "whitelist"],
        help="comment sync rule set (default: denylist / blacklist)",
    )
    parser.add_argument(
        "--state-file",
        type=Path,
        default=None,
        help=(
            "isolated probe state (default: $BOT2_PROBE_STATE_FILE or "
            "$BOT2_DATA_DIR/bot2-probe-state.json)"
        ),
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help=(
            "write unsynced comments to GitHub (uses isolated --state-file). "
            "Without --comment-id, writes every syncable comment on the MR."
        ),
    )
    parser.add_argument(
        "--comment-id",
        action="append",
        default=[],
        metavar="ID",
        help=(
            "limit --write/--undo to specific GitCode comment id(s); repeatable. "
            "Omit to target the entire MR."
        ),
    )
    parser.add_argument(
        "--undo",
        action="store_true",
        help="delete probe-written GitHub comment(s) and clear probe state for re-test",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "with --write: delete previous probe-written copy first, then rewrite. "
            "Works for entire MR when --comment-id is omitted."
        ),
    )
    parser.add_argument(
        "--human",
        action="store_true",
        help="print a human-readable table instead of JSON",
    )
    return parser


def _print_human(report: dict[str, Any]) -> None:
    if not report.get("ok"):
        print(f"ERROR: {report.get('error', 'unknown')}", file=sys.stderr)
        return
    if report.get("undo") and not report.get("comments"):
        print("undo complete")
        for item in report.get("deleted") or []:
            print(
                f"deleted gitcode={item['gitcode_comment_id']} "
                f"github={item['github_comment_id']}"
            )
        for item in report.get("skipped") or []:
            print(f"skipped {item}")
        unknown = report.get("unknown_ids") or []
        if unknown:
            print(f"unknown_ids (not in probe state): {', '.join(unknown)}")
        return
    gh = report["github"]
    gc = report["gitcode"]
    summary = report["summary"]
    print(f"mode={report['mode']} write={report.get('write', False)}")
    print(f"github {gh['repo']}#{gh['pr']} state={gh['state']}")
    print(f"gitcode {gc['repo']}#{gc['mr']} state={gc['state']}")
    meta = report["mirror_metadata"]
    print(
        f"mirror meta github={meta['github_repo']}#{meta['github_pr']} "
        f"head_sha={meta['head_sha'][:7]} mapping_ok={meta['mapping_matches_input']}"
    )
    if report.get("warning"):
        print(f"WARNING: {report['warning']}")
    print(
        f"comments total={summary['total_comments']} sync={summary['sync']} "
        f"skip={summary['skip']} already_synced={summary['already_synced']} "
        f"would_write={summary['would_write']} thread_replies={summary.get('thread_replies', 0)}"
    )
    print("")
    print(
        f"{'id':<12} {'action':<6} {'author':<16} {'parent':<12} {'reason':<24} preview"
    )
    print("-" * 110)
    for row in report["comments"]:
        print(
            f"{row['comment_id']:<12} {row['action']:<6} {row['author']:<16} "
            f"{(row.get('parent_comment_id') or '-'):<12} {row['reason']:<24} {row['preview']}"
        )
    if report.get("write") and report.get("outcomes"):
        scope = report.get("write_scope", "selected")
        print(f"\nwriteback outcomes ({scope}):")
        if report.get("write_comment_ids"):
            print(f"write_comment_ids={report['write_comment_ids']}")
        for item in report["outcomes"]:
            print(json.dumps(item, ensure_ascii=False))
    if report.get("selected_comments"):
        print("\nselected comment bodies:")
        for item in report["selected_comments"]:
            print(f"--- {item['comment_id']} parent={item.get('parent_comment_id') or '-'} ---")
            print(item.get("body") or "")


def _parse_comment_ids(raw: list[str]) -> set[str]:
    return {item.strip() for item in raw if item and item.strip()}


def _save_probe_state(store: StateStore, result: dict[str, Any]) -> None:
    try:
        store.save()
    except OSError as exc:
        result["state_save_error"] = str(exc)
        result["ok"] = False
        result["error"] = (
            f"probe state not saved ({exc}). "
            "In the bot2 pod use --state-file /data/bot2/bot2-probe-state.json "
            "or set BOT2_PROBE_STATE_FILE."
        )


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    mode = normalize_sync_mode(args.mode)
    config = load_config()
    comment_ids = _parse_comment_ids(args.comment_id)
    selected = comment_ids or None
    state_file = args.state_file or resolve_probe_state_file()
    report = run_probe(
        config=config,
        github_repo=args.github_repo.strip(),
        github_pr=int(args.github_pr),
        gitcode_owner=args.gitcode_owner.strip(),
        gitcode_repo=args.gitcode_repo.strip(),
        gitcode_mr=int(args.gitcode_mr),
        mode=mode,
        state_file=state_file,
        write=bool(args.write),
        comment_ids=selected,
        undo=bool(args.undo),
        force=bool(args.force),
    )
    if args.human:
        _print_human(report)
    else:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    if not report.get("ok"):
        return 1
    if args.write:
        log(
            "bot2",
            f"probe write complete github={args.github_repo}#{args.github_pr} "
            f"gitcode_mr={args.gitcode_mr} mode={mode}",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

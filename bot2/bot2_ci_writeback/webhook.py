"""HTTP webhook server: GitCode + GitHub paths, optional reconcile loop."""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from bot2_ci_writeback.config import Bot2Config
from bot2_ci_writeback.processor import CIResultProcessor
from bot2_ci_writeback.state.store import StateStore
from bot2_ci_writeback.writeback.github_comment_format import REVERSE_META_START
from shared.config.mirror_map import MirrorMap
from shared.gitcode_comments.rules import text_outside_quotes
from shared.logging.console import log

# Probe / proxy clients often disconnect before the response is fully written.
_CLIENT_DISCONNECT_ERRORS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)

# Reject oversized webhook posts before buffering into memory.
MAX_WEBHOOK_BODY_BYTES = 2 * 1024 * 1024

# Bodies we ourselves posted — GitCode will webhook them; ignore to stop feedback storms.
_SELF_SYNC_MARKERS = (
    REVERSE_META_START,
    "<!-- bot2-ci-writeback -->",
    "bot2-github-comment-sync",
    "bot2-ci-writeback",
)


@dataclass(frozen=True)
class ScheduledWork:
    """Background work item for the webhook worker."""

    kind: str  # "full" | "github_pr" | "gitcode_pr" | "github_comment" | "gitcode_note" | "github_review_thread"
    source: str
    github_repo: str = ""
    github_pr: int = 0
    gitcode_owner: str = ""
    gitcode_repo: str = ""
    gitcode_pr: int = 0
    action: str = "scan"  # scan | edited | deleted | resolved | unresolved
    github_comment_id: int = 0
    gitcode_note_id: str = ""
    comment_body: str = ""
    comment_author: str = ""
    is_review_comment: bool = False
    thread_id: str = ""

    @classmethod
    def full(cls, *, source: str) -> "ScheduledWork":
        return cls(kind="full", source=source)

    @classmethod
    def github_pr(cls, *, source: str, github_repo: str, github_pr: int) -> "ScheduledWork":
        return cls(
            kind="github_pr",
            source=source,
            github_repo=github_repo,
            github_pr=int(github_pr),
            action="scan",
        )

    @classmethod
    def github_comment(
        cls,
        *,
        source: str,
        github_repo: str,
        github_pr: int,
        action: str,
        github_comment_id: int,
        comment_body: str = "",
        comment_author: str = "",
        is_review_comment: bool = False,
    ) -> "ScheduledWork":
        return cls(
            kind="github_comment",
            source=source,
            github_repo=github_repo,
            github_pr=int(github_pr),
            action=action,
            github_comment_id=int(github_comment_id),
            comment_body=comment_body,
            comment_author=comment_author,
            is_review_comment=is_review_comment,
        )

    @classmethod
    def github_review_thread(
        cls,
        *,
        source: str,
        github_repo: str,
        github_pr: int,
        action: str,
        github_comment_id: int,
        thread_id: str = "",
    ) -> "ScheduledWork":
        return cls(
            kind="github_review_thread",
            source=source,
            github_repo=github_repo,
            github_pr=int(github_pr),
            action=action,
            github_comment_id=int(github_comment_id),
            thread_id=str(thread_id or ""),
        )

    @classmethod
    def gitcode_pr(
        cls,
        *,
        source: str,
        gitcode_owner: str,
        gitcode_repo: str,
        gitcode_pr: int,
    ) -> "ScheduledWork":
        return cls(
            kind="gitcode_pr",
            source=source,
            gitcode_owner=gitcode_owner,
            gitcode_repo=gitcode_repo,
            gitcode_pr=int(gitcode_pr),
            action="scan",
        )

    @classmethod
    def gitcode_note(
        cls,
        *,
        source: str,
        gitcode_owner: str,
        gitcode_repo: str,
        gitcode_pr: int,
        action: str,
        gitcode_note_id: str,
        comment_body: str = "",
    ) -> "ScheduledWork":
        return cls(
            kind="gitcode_note",
            source=source,
            gitcode_owner=gitcode_owner,
            gitcode_repo=gitcode_repo,
            gitcode_pr=int(gitcode_pr),
            action=action,
            gitcode_note_id=str(gitcode_note_id),
            comment_body=comment_body,
        )


def parse_github_pr_target(payload: dict[str, Any]) -> Optional[tuple[str, int]]:
    """Extract ``(github_repo, github_pr)`` from issue/review comment webhooks."""
    repository = payload.get("repository")
    if not isinstance(repository, dict):
        return None
    full_name = str(repository.get("full_name") or "").strip()
    if not full_name:
        return None

    pull = payload.get("pull_request")
    if isinstance(pull, dict) and pull.get("number") is not None:
        try:
            return full_name, int(pull["number"])
        except (TypeError, ValueError):
            return None

    issue = payload.get("issue")
    if isinstance(issue, dict) and isinstance(issue.get("pull_request"), dict):
        if issue.get("number") is None:
            return None
        try:
            return full_name, int(issue["number"])
        except (TypeError, ValueError):
            return None
    return None


def parse_gitcode_mr_target(payload: dict[str, Any]) -> Optional[tuple[str, str, int]]:
    """Extract ``(owner, repo, iid)`` from GitCode/GitLab note-style webhooks."""
    project = payload.get("project")
    path = ""
    if isinstance(project, dict):
        path = str(
            project.get("path_with_namespace")
            or project.get("pathWithNamespace")
            or ""
        ).strip()
    if not path and isinstance(payload.get("repository"), dict):
        path = str(payload["repository"].get("full_name") or "").strip()
    if "/" not in path:
        return None
    owner, repo = path.split("/", 1)
    owner, repo = owner.strip(), repo.strip()
    if not owner or not repo:
        return None

    mr = payload.get("merge_request")
    if not isinstance(mr, dict):
        attrs = payload.get("object_attributes")
        if isinstance(attrs, dict) and isinstance(attrs.get("merge_request"), dict):
            mr = attrs["merge_request"]
    if not isinstance(mr, dict):
        return None
    raw_iid = mr.get("iid")
    if raw_iid is None:
        raw_iid = mr.get("number")
    if raw_iid is None:
        return None
    try:
        return owner, repo, int(raw_iid)
    except (TypeError, ValueError):
        return None


def verify_github_signature(body: bytes, *, signature_header: str, secret: str) -> bool:
    if not secret:
        return True
    if not signature_header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    provided = signature_header.removeprefix("sha256=")
    return hmac.compare_digest(expected, provided)


def verify_gitcode_secret(
    *,
    header_token: str,
    signature_header: str,
    body: bytes,
    secret: str,
) -> bool:
    if not secret:
        return True
    if header_token and hmac.compare_digest(header_token.strip(), secret.strip()):
        return True
    return verify_github_signature(body, signature_header=signature_header, secret=secret)


def normalize_webhook_path(path: str) -> str:
    parsed = urlparse(path)
    return parsed.path.rstrip("/") or "/"


def classify_webhook_path(path: str) -> Optional[str]:
    """Return ``gitcode``, ``github``, ``health``, or None.

    Accepts root paths and prefixed paths, e.g.
    ``/bot2/gitcode/webhook``, ``/bot2-studio/github/webhook``.
    """
    normalized = normalize_webhook_path(path)
    if normalized in {"/", "/health", "/healthz"} or normalized.endswith("/health"):
        return "health"
    if normalized.endswith("/gitcode/webhook") or normalized == "/webhook":
        # Bare /webhook is GitCode-oriented for dedicated bot2 hosts only.
        return "gitcode"
    if normalized.endswith("/github/webhook"):
        return "github"
    return None


def is_github_comment_created_event(event_name: str, payload: dict[str, Any]) -> bool:
    if event_name not in {"issue_comment", "pull_request_review_comment"}:
        return False
    return str(payload.get("action") or "").lower() == "created"


def is_github_review_submitted_event(event_name: str, payload: dict[str, Any]) -> bool:
    if event_name != "pull_request_review":
        return False
    return str(payload.get("action") or "").lower() == "submitted"


def is_github_review_thread_event(event_name: str, payload: dict[str, Any]) -> bool:
    if event_name != "pull_request_review_thread":
        return False
    return str(payload.get("action") or "").lower() in {"resolved", "unresolved"}


def is_github_comment_mutation_event(event_name: str, payload: dict[str, Any]) -> bool:
    """True for create/edit/delete of issue or review comments, or review submitted."""
    if is_github_review_submitted_event(event_name, payload):
        return True
    if event_name not in {"issue_comment", "pull_request_review_comment"}:
        return False
    return str(payload.get("action") or "").lower() in {"created", "edited", "deleted"}


def parse_github_review_thread_mutation(
    event_name: str, payload: dict[str, Any]
) -> Optional[dict[str, Any]]:
    """Parse ``pull_request_review_thread`` resolved/unresolved payloads."""
    if not is_github_review_thread_event(event_name, payload):
        return None
    target = parse_github_pr_target(payload)
    if target is None:
        return None
    github_repo, github_pr = target
    action = str(payload.get("action") or "").lower()
    thread = payload.get("thread")
    if not isinstance(thread, dict):
        return None
    thread_id = str(thread.get("node_id") or thread.get("id") or "").strip()
    comments = thread.get("comments")
    comment_id: Optional[int] = None
    if isinstance(comments, list):
        for item in comments:
            if not isinstance(item, dict):
                continue
            try:
                comment_id = int(item.get("id"))
            except (TypeError, ValueError):
                continue
            if comment_id > 0:
                break
    if comment_id is None or comment_id <= 0:
        return None
    return {
        "action": action,
        "github_repo": github_repo,
        "github_pr": github_pr,
        "github_comment_id": comment_id,
        "thread_id": thread_id,
        "resolved": action == "resolved",
    }


def parse_github_comment_mutation(
    event_name: str, payload: dict[str, Any]
) -> Optional[dict[str, Any]]:
    """Return mutation fields or None."""
    action = str(payload.get("action") or "").lower()
    target = parse_github_pr_target(payload)
    if target is None:
        return None
    github_repo, github_pr = target

    if event_name == "pull_request_review" and action == "submitted":
        review = payload.get("review")
        if not isinstance(review, dict):
            return None
        try:
            review_id = int(review.get("id"))
        except (TypeError, ValueError):
            return None
        user = review.get("user") if isinstance(review.get("user"), dict) else {}
        return {
            "action": "created",
            "github_repo": github_repo,
            "github_pr": github_pr,
            "github_comment_id": review_id,
            "body": str(review.get("body") or ""),
            "author": str(user.get("login") or "").strip(),
            "is_review_comment": False,
            "is_review_submission": True,
        }

    if action not in {"created", "edited", "deleted"}:
        return None
    comment = payload.get("comment")
    if not isinstance(comment, dict):
        return None
    try:
        comment_id = int(comment.get("id"))
    except (TypeError, ValueError):
        return None
    user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
    author = str(user.get("login") or "").strip()
    return {
        "action": action,
        "github_repo": github_repo,
        "github_pr": github_pr,
        "github_comment_id": comment_id,
        "body": str(comment.get("body") or ""),
        "author": author,
        "is_review_comment": event_name == "pull_request_review_comment",
        "is_review_submission": False,
    }


def parse_gitcode_note_mutation(
    payload: dict[str, Any],
) -> Optional[dict[str, Any]]:
    """Best-effort parse of GitCode/GitLab note create/update/delete.

    Do **not** treat ``object_kind`` / ``event_type`` (often literally ``note``) as the
    action — that mis-classified edits as creates and scheduled a full PR scan.
    When ``object_attributes.action`` is absent, use ``created_at`` vs ``updated_at``.
    """
    mr_target = parse_gitcode_mr_target(payload)
    if mr_target is None:
        return None
    owner, repo, mr = mr_target
    attrs = payload.get("object_attributes")
    if not isinstance(attrs, dict):
        attrs = payload.get("comment") if isinstance(payload.get("comment"), dict) else {}
    if not isinstance(attrs, dict) or not attrs:
        return None
    raw_id = attrs.get("id") or attrs.get("note_id")
    if raw_id is None:
        return None
    action = _classify_gitcode_note_action(attrs)
    return {
        "action": action,
        "gitcode_owner": owner,
        "gitcode_repo": repo,
        "gitcode_pr": mr,
        "gitcode_note_id": str(raw_id),
        "body": str(attrs.get("body") or attrs.get("note") or ""),
    }


def _classify_gitcode_note_action(attrs: dict[str, Any]) -> str:
    action_raw = str(attrs.get("action") or "").strip().lower()
    # Never treat object_kind values like "note" as an action.
    if action_raw and action_raw not in {"note", "confidential_note"}:
        if "delete" in action_raw or action_raw in {"destroy", "deleted"}:
            return "deleted"
        if "update" in action_raw or action_raw in {"edit", "edited"}:
            return "edited"

    created = str(attrs.get("created_at") or "").strip()
    updated = str(attrs.get("updated_at") or "").strip()
    if created and updated and created != updated:
        return "edited"
    return "created"


def _comment_body_from_webhook_payload(payload: dict[str, Any]) -> str:
    for key in ("comment", "note", "object_attributes"):
        node = payload.get(key)
        if isinstance(node, dict):
            body = str(node.get("body") or node.get("description") or "")
            if body.strip():
                return body
    return ""


def _has_self_sync_marker(text: str) -> bool:
    lowered = (text or "").lower()
    return any(marker.lower() in lowered for marker in _SELF_SYNC_MARKERS)


def is_self_sync_webhook_payload(body: bytes) -> bool:
    """True when the webhook was likely caused by Bot2's own comment writeback.

    Markers that appear only inside markdown/HTML blockquotes are ignored so
    humans can quote a mirrored GitHub comment without being dropped as self-sync.
    """
    try:
        payload = json.loads(body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return _has_self_sync_marker(
            text_outside_quotes(body.decode("utf-8", errors="ignore"))
        )
    if not isinstance(payload, dict):
        return False
    comment_body = _comment_body_from_webhook_payload(payload)
    if not comment_body:
        return False
    return _has_self_sync_marker(text_outside_quotes(comment_body))


class WebhookServer:
    def __init__(
        self,
        processor_factory: Callable[[], CIResultProcessor],
        *,
        host: str,
        port: int,
        gitcode_webhook_secret: str = "",
        github_webhook_secret: str = "",
        reconcile_interval_seconds: float = 900.0,
        mirror_map: Optional[MirrorMap] = None,
    ) -> None:
        self._processor_factory = processor_factory
        self._host = host
        self._port = port
        self._gitcode_secret = gitcode_webhook_secret
        self._github_secret = github_webhook_secret
        self._reconcile_interval = reconcile_interval_seconds
        self._mirror_map = mirror_map
        self._enable_github_comment_sync = False
        self._enable_gitcode_to_github_sync = False
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._stop = threading.Event()
        self._reconcile_thread: Optional[threading.Thread] = None
        # Dual lanes so a long full reconcile cannot starve webhook-targeted work.
        self._work_lock = threading.Lock()
        self._full_running = False
        self._targeted_running = False
        self._full_generation = 0
        self._targeted_generation = 0
        self._pending_full: set[ScheduledWork] = set()
        self._pending_targeted: set[ScheduledWork] = set()
        # Backward-compatible aliases used by older tests / introspection.
        self._work_running = False
        self._work_generation = 0
        self._pending_work: set[ScheduledWork] = set()

    def _execute_work(self, work: ScheduledWork) -> int:
        with self._processor_factory() as processor:
            if work.kind == "github_comment":
                outcomes = processor.run_github_comment_mutation(
                    github_repo=work.github_repo,
                    github_pr=work.github_pr,
                    action=work.action,
                    github_comment_id=work.github_comment_id,
                    body=work.comment_body,
                    author=work.comment_author,
                    is_review_comment=work.is_review_comment,
                )
            elif work.kind == "github_review_thread":
                outcomes = processor.run_github_review_thread_resolve(
                    github_repo=work.github_repo,
                    github_pr=work.github_pr,
                    github_comment_id=work.github_comment_id,
                    resolved=work.action == "resolved",
                    thread_id=work.thread_id,
                )
            elif work.kind == "gitcode_note":
                outcomes = processor.run_gitcode_note_mutation(
                    gitcode_owner=work.gitcode_owner,
                    gitcode_repo=work.gitcode_repo,
                    gitcode_pr=work.gitcode_pr,
                    action=work.action,
                    gitcode_note_id=work.gitcode_note_id,
                    body=work.comment_body,
                )
            elif work.kind == "github_pr":
                outcomes = processor.run_for_github_pr(work.github_repo, work.github_pr)
            elif work.kind == "gitcode_pr":
                outcomes = processor.run_for_gitcode_pr(
                    work.gitcode_owner,
                    work.gitcode_repo,
                    work.gitcode_pr,
                )
            else:
                outcomes = processor.run_once()
        return len(outcomes)

    def _sync_compat_flags(self) -> None:
        """Keep legacy ``_work_*`` fields in sync for tests/introspection."""
        self._work_running = self._full_running or self._targeted_running
        self._work_generation = max(self._full_generation, self._targeted_generation)
        self._pending_work = set(self._pending_full) | set(self._pending_targeted)

    def _schedule_work(self, work: ScheduledWork) -> str:
        """Queue background work on the full or targeted lane."""
        if work.kind == "full":
            return self._schedule_on_lane(
                work,
                lane="full",
                running_attr="_full_running",
                generation_attr="_full_generation",
                pending_attr="_pending_full",
            )
        return self._schedule_on_lane(
            work,
            lane="targeted",
            running_attr="_targeted_running",
            generation_attr="_targeted_generation",
            pending_attr="_pending_targeted",
        )

    def _schedule_on_lane(
        self,
        work: ScheduledWork,
        *,
        lane: str,
        running_attr: str,
        generation_attr: str,
        pending_attr: str,
    ) -> str:
        """Queue/coalesce work on one lane; lanes run independently."""
        with self._work_lock:
            pending: set[ScheduledWork] = getattr(self, pending_attr)
            running = bool(getattr(self, running_attr))
            if running:
                pending.add(work)
                self._sync_compat_flags()
                log(
                    "bot2",
                    f"webhook {work.source}: work coalesced lane={lane} "
                    f"kind={work.kind} pending={len(pending)}",
                )
                return "coalesced"
            setattr(self, generation_attr, int(getattr(self, generation_attr)) + 1)
            my_generation = int(getattr(self, generation_attr))
            setattr(self, running_attr, True)
            self._sync_compat_flags()

        def worker() -> None:
            current = work
            try:
                while not self._stop.is_set():
                    try:
                        log(
                            "bot2",
                            f"webhook {current.source}: start lane={lane} "
                            f"kind={current.kind}"
                            + (
                                f" target={current.gitcode_owner}/{current.gitcode_repo}"
                                f"!{current.gitcode_pr}"
                                if current.kind in {"gitcode_pr", "gitcode_note"}
                                else (
                                    f" target={current.github_repo}#{current.github_pr}"
                                    if current.kind
                                    in {
                                        "github_pr",
                                        "github_comment",
                                        "github_review_thread",
                                    }
                                    else ""
                                )
                            ),
                        )
                        n = self._execute_work(current)
                        log(
                            "bot2",
                            f"webhook {current.source}: done lane={lane} "
                            f"kind={current.kind} outcomes={n}",
                        )
                    except Exception as exc:
                        log(
                            "bot2",
                            f"webhook {current.source}: failed lane={lane} "
                            f"kind={current.kind}: {exc}",
                        )
                    with self._work_lock:
                        pending_now: set[ScheduledWork] = getattr(self, pending_attr)
                        if not pending_now or self._stop.is_set():
                            if int(getattr(self, generation_attr)) == my_generation:
                                setattr(self, running_attr, False)
                                pending_now.clear()
                                self._sync_compat_flags()
                            return
                        drain = set(pending_now)
                        pending_now.clear()
                        self._sync_compat_flags()
                    # Full lane: any pending item is full — take one, re-queue rest.
                    # Targeted lane: drain one at a time (FIFO-ish via set pop).
                    rest = list(drain)
                    current = rest[0]
                    if len(rest) > 1:
                        with self._work_lock:
                            getattr(self, pending_attr).update(rest[1:])
                            self._sync_compat_flags()
                    log(
                        "bot2",
                        f"webhook coalesced: draining lane={lane} "
                        f"kind={current.kind}",
                    )
            finally:
                with self._work_lock:
                    if int(getattr(self, generation_attr)) == my_generation:
                        setattr(self, running_attr, False)
                        self._sync_compat_flags()

        threading.Thread(
            target=worker,
            name=f"bot2-webhook-{lane}-{work.source}",
            daemon=True,
        ).start()
        return "started"

    def _schedule_run_once(self, *, source: str) -> str:
        return self._schedule_work(ScheduledWork.full(source=source))

    def _run_reconcile_loop(self) -> None:
        interval = self._reconcile_interval
        if interval <= 0:
            return
        log("bot2", f"reconcile loop started interval={interval}s (wait before first tick)")
        while not self._stop.wait(interval):
            status = self._schedule_run_once(source="reconcile")
            log("bot2", f"reconcile tick status={status}")

    def serve_forever(self) -> None:
        server_self = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                kind = classify_webhook_path(self.path)
                if kind == "health":
                    payload = {
                        "status": "ok",
                        "service": "bot2-ci-writeback",
                        "mode": "webhook",
                        "reconcile_interval_seconds": server_self._reconcile_interval,
                    }
                    self._write_json(payload)
                    return
                try:
                    self.send_response(404)
                    self.end_headers()
                except _CLIENT_DISCONNECT_ERRORS:
                    return

            def do_POST(self) -> None:
                path = normalize_webhook_path(self.path)
                kind = classify_webhook_path(path)
                try:
                    length = int(self.headers.get("Content-Length", "0") or "0")
                except ValueError:
                    length = -1
                if length < 0 or length > MAX_WEBHOOK_BODY_BYTES:
                    log(
                        "bot2",
                        f"webhook body rejected path={path} "
                        f"content_length={self.headers.get('Content-Length')!r} "
                        f"limit={MAX_WEBHOOK_BODY_BYTES}",
                    )
                    try:
                        self.send_response(413)
                        self.end_headers()
                    except _CLIENT_DISCONNECT_ERRORS:
                        return
                    return
                body = self.rfile.read(length)

                if kind == "gitcode":
                    if not server_self._enable_gitcode_to_github_sync:
                        self._write_json(
                            {
                                "ok": True,
                                "source": "gitcode",
                                "ignored": True,
                                "reason": "gitcode_to_github_sync_disabled",
                            }
                        )
                        return
                    token = self.headers.get("X-GitCode-Token") or self.headers.get(
                        "X-Gitlab-Token"
                    ) or ""
                    signature = self.headers.get("X-Hub-Signature-256") or ""
                    if not verify_gitcode_secret(
                        header_token=token,
                        signature_header=signature,
                        body=body,
                        secret=server_self._gitcode_secret,
                    ):
                        try:
                            self.send_response(401)
                            self.end_headers()
                        except _CLIENT_DISCONNECT_ERRORS:
                            return
                        return
                    if is_self_sync_webhook_payload(body):
                        log(
                            "bot2",
                            f"gitcode webhook path={path} ignored self-sync comment",
                        )
                        self._write_json(
                            {
                                "ok": True,
                                "source": "gitcode",
                                "ignored": True,
                                "reason": "self_sync_comment",
                            }
                        )
                        return
                    try:
                        payload = json.loads(body.decode("utf-8") or "{}")
                    except json.JSONDecodeError:
                        payload = {}
                    if not isinstance(payload, dict):
                        payload = {}
                    target = parse_gitcode_mr_target(payload)
                    if target is None:
                        log(
                            "bot2",
                            f"gitcode webhook path={path} ignored (no MR target) "
                            f"bytes={len(body)}",
                        )
                        self._write_json(
                            {
                                "ok": True,
                                "source": "gitcode",
                                "ignored": True,
                                "reason": "no_mr_target",
                            }
                        )
                        return
                    owner, repo, mr = target
                    note_mut = parse_gitcode_note_mutation(payload)
                    if note_mut is not None:
                        log(
                            "bot2",
                            f"gitcode webhook path={path} target={owner}/{repo}!{mr} "
                            f"note={note_mut['gitcode_note_id']} action={note_mut['action']} "
                            f"bytes={len(body)}",
                        )
                    else:
                        log(
                            "bot2",
                            f"gitcode webhook path={path} target={owner}/{repo}!{mr} "
                            f"bytes={len(body)}",
                        )
                    if (
                        server_self._enable_github_comment_sync
                        and note_mut is not None
                        and note_mut["action"] in {"edited", "deleted"}
                    ):
                        status = server_self._schedule_work(
                            ScheduledWork.gitcode_note(
                                source="gitcode",
                                gitcode_owner=owner,
                                gitcode_repo=repo,
                                gitcode_pr=mr,
                                action=note_mut["action"],
                                gitcode_note_id=note_mut["gitcode_note_id"],
                                comment_body=note_mut["body"],
                            )
                        )
                    else:
                        status = server_self._schedule_work(
                            ScheduledWork.gitcode_pr(
                                source="gitcode",
                                gitcode_owner=owner,
                                gitcode_repo=repo,
                                gitcode_pr=mr,
                            )
                        )
                    self._write_json(
                        {
                            "ok": True,
                            "source": "gitcode",
                            "accepted": True,
                            "status": status,
                            "target": f"{owner}/{repo}!{mr}",
                        },
                        status=202,
                    )
                    return

                if kind == "github":
                    event_name = self.headers.get("X-GitHub-Event") or ""
                    signature = self.headers.get("X-Hub-Signature-256") or ""
                    if not verify_github_signature(
                        body,
                        signature_header=signature,
                        secret=server_self._github_secret,
                    ):
                        try:
                            self.send_response(401)
                            self.end_headers()
                        except _CLIENT_DISCONNECT_ERRORS:
                            return
                        return
                    try:
                        payload = json.loads(body.decode("utf-8") or "{}")
                    except json.JSONDecodeError:
                        try:
                            self.send_response(400)
                            self.end_headers()
                        except _CLIENT_DISCONNECT_ERRORS:
                            return
                        return
                    if not isinstance(payload, dict):
                        payload = {}
                    if is_github_review_thread_event(event_name, payload):
                        if not server_self._enable_github_comment_sync:
                            self._write_json(
                                {
                                    "ok": True,
                                    "source": "github",
                                    "ignored": True,
                                    "reason": "github_comment_sync_disabled",
                                }
                            )
                            return
                        mutation = parse_github_review_thread_mutation(
                            event_name, payload
                        )
                        if mutation is None:
                            self._write_json(
                                {
                                    "ok": True,
                                    "source": "github",
                                    "ignored": True,
                                    "reason": "no_review_thread_target",
                                    "event": event_name,
                                }
                            )
                            return
                        github_repo = mutation["github_repo"]
                        github_pr = mutation["github_pr"]
                        if server_self._mirror_map is not None:
                            if server_self._mirror_map.resolve(github_repo) is None:
                                self._write_json(
                                    {
                                        "ok": True,
                                        "source": "github",
                                        "ignored": True,
                                        "reason": "unmapped_repo",
                                        "repo": github_repo,
                                    }
                                )
                                return
                        log(
                            "bot2",
                            f"github webhook event={event_name} "
                            f"action={mutation['action']} "
                            f"target={github_repo}#{github_pr} "
                            f"comment={mutation['github_comment_id']} "
                            f"bytes={len(body)}",
                        )
                        status = server_self._schedule_work(
                            ScheduledWork.github_review_thread(
                                source="github",
                                github_repo=github_repo,
                                github_pr=github_pr,
                                action=mutation["action"],
                                github_comment_id=mutation["github_comment_id"],
                                thread_id=mutation.get("thread_id") or "",
                            )
                        )
                        self._write_json(
                            {
                                "ok": True,
                                "source": "github",
                                "accepted": True,
                                "status": status,
                                "target": f"{github_repo}#{github_pr}",
                                "event": event_name,
                                "action": mutation["action"],
                            },
                            status=202,
                        )
                        return
                    if not is_github_comment_mutation_event(event_name, payload):
                        self._write_json(
                            {"ok": True, "source": "github", "ignored": True, "event": event_name}
                        )
                        return
                    if not server_self._enable_github_comment_sync:
                        self._write_json(
                            {
                                "ok": True,
                                "source": "github",
                                "ignored": True,
                                "reason": "github_comment_sync_disabled",
                            }
                        )
                        return
                    mutation = parse_github_comment_mutation(event_name, payload)
                    if mutation is None:
                        self._write_json(
                            {
                                "ok": True,
                                "source": "github",
                                "ignored": True,
                                "reason": "no_pr_target",
                            }
                        )
                        return
                    github_repo = mutation["github_repo"]
                    github_pr = mutation["github_pr"]
                    if server_self._mirror_map is not None:
                        if server_self._mirror_map.resolve(github_repo) is None:
                            self._write_json(
                                {
                                    "ok": True,
                                    "source": "github",
                                    "ignored": True,
                                    "reason": "unmapped_repo",
                                    "repo": github_repo,
                                }
                            )
                            return
                    action = mutation["action"]
                    kind = (
                        "review"
                        if mutation.get("is_review_submission")
                        else "comment"
                    )
                    log(
                        "bot2",
                        f"github webhook event={event_name} action={action} "
                        f"target={github_repo}#{github_pr} "
                        f"{kind}={mutation['github_comment_id']} bytes={len(body)}",
                    )
                    if action == "created" or mutation.get("is_review_submission"):
                        status = server_self._schedule_work(
                            ScheduledWork.github_pr(
                                source="github",
                                github_repo=github_repo,
                                github_pr=github_pr,
                            )
                        )
                    else:
                        status = server_self._schedule_work(
                            ScheduledWork.github_comment(
                                source="github",
                                github_repo=github_repo,
                                github_pr=github_pr,
                                action=action,
                                github_comment_id=mutation["github_comment_id"],
                                comment_body=mutation["body"],
                                comment_author=mutation["author"],
                                is_review_comment=mutation["is_review_comment"],
                            )
                        )
                    self._write_json(
                        {
                            "ok": True,
                            "source": "github",
                            "accepted": True,
                            "status": status,
                            "target": f"{github_repo}#{github_pr}",
                            "action": action,
                        },
                        status=202,
                    )
                    return

                try:
                    self.send_response(404)
                    self.end_headers()
                except _CLIENT_DISCONNECT_ERRORS:
                    return

            def _write_json(self, payload: dict[str, Any], *, status: int = 200) -> None:
                try:
                    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except _CLIENT_DISCONNECT_ERRORS:
                    return

            def log_message(self, format: str, *args: object) -> None:
                return

        self._stop.clear()
        if self._reconcile_interval > 0:
            self._reconcile_thread = threading.Thread(
                target=self._run_reconcile_loop,
                name="bot2-reconcile",
                daemon=True,
            )
            self._reconcile_thread.start()

        class QuietThreadingHTTPServer(ThreadingHTTPServer):
            def handle_error(self, request: object, client_address: object) -> None:
                import sys

                exc = sys.exc_info()[1]
                if isinstance(exc, _CLIENT_DISCONNECT_ERRORS):
                    return
                super().handle_error(request, client_address)

        self._httpd = QuietThreadingHTTPServer((self._host, self._port), Handler)
        log("bot2", f"webhook server listening on {self._host}:{self._port}")
        try:
            self._httpd.serve_forever()
        finally:
            self._stop.set()

    def shutdown(self) -> None:
        self._stop.set()
        if self._httpd is not None:
            self._httpd.shutdown()


def start_webhook_server(config: Bot2Config, store: StateStore) -> WebhookServer:
    from bot2_ci_writeback.pr_locks import PerPrLocks

    pr_locks = PerPrLocks()

    def factory() -> CIResultProcessor:
        return CIResultProcessor(config, store, pr_locks=pr_locks)

    server = WebhookServer(
        factory,
        host=config.listen_host,
        port=config.listen_port,
        gitcode_webhook_secret=config.webhook_secret,
        github_webhook_secret=config.github_webhook_secret,
        reconcile_interval_seconds=config.reconcile_interval_seconds,
        mirror_map=config.mirror_map,
    )
    server._enable_github_comment_sync = config.enable_github_comment_sync  # noqa: SLF001
    server._enable_gitcode_to_github_sync = (  # noqa: SLF001
        config.enable_gitcode_to_github_sync
    )
    if config.uses_github_app and config.github_app is not None:
        log(
            "bot2",
            f"github auth=app app_id={config.github_app.app_id} "
            f"installation_id={config.github_app.installation_id or '(resolve)'} "
            f"account={config.github_app.account_login or '-'} "
            f"private_key=configured",
        )
    else:
        log(
            "bot2",
            "github auth=pat "
            f"(token_configured={'yes' if bool(config.github_token) else 'no'})",
        )
    return server

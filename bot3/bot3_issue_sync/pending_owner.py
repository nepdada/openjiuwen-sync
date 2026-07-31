"""Decide which durable pendings / webhooks belong to this Bot3 instance."""

from __future__ import annotations

from typing import Any

from shared.config.mirror_map import MirrorMap

from .mirror import resolve_gitcode_repo, resolve_github_repo
from .state import PendingWebhook


def gitcode_repo_in_mirror(gitcode_repo: str, mirror_map: MirrorMap) -> bool:
    return resolve_github_repo(mirror_map, gitcode_repo).status == "ok"


def github_repo_in_mirror(github_repo: str, mirror_map: MirrorMap) -> bool:
    return resolve_gitcode_repo(mirror_map, github_repo) is not None


def gitcode_repo_from_pending_payload(payload: dict[str, Any]) -> str:
    project = payload.get("project")
    if isinstance(project, dict):
        path = str(
            project.get("path_with_namespace") or project.get("full_name") or ""
        ).strip()
        if path:
            return path
        ns = project.get("namespace")
        name = str(project.get("name") or project.get("path") or "").strip()
        if isinstance(ns, dict):
            owner = str(ns.get("full_path") or ns.get("path") or "").strip()
        else:
            owner = str(ns or "").strip()
        if owner and name:
            return f"{owner}/{name}"
    repo = payload.get("repository")
    if isinstance(repo, dict):
        path = str(repo.get("path_with_namespace") or repo.get("full_name") or "").strip()
        if path:
            return path
    attrs = payload.get("object_attributes")
    if isinstance(attrs, dict):
        nested = attrs.get("path_with_namespace")
        if nested:
            return str(nested).strip()
    return ""


def github_repo_from_pending_payload(payload: dict[str, Any]) -> str:
    repo = payload.get("repository")
    if isinstance(repo, dict):
        return str(repo.get("full_name") or "").strip()
    return ""


def pending_repo_in_mirror(pending: PendingWebhook, mirror_map: MirrorMap) -> bool:
    """True when the pending's repo is mapped on this instance's BOT_MIRROR_MAP."""
    payload = pending.payload if isinstance(pending.payload, dict) else {}
    source = (pending.source or "").strip().lower()
    if source == "gitcode":
        gitcode_repo = gitcode_repo_from_pending_payload(payload)
        if not gitcode_repo:
            return False
        return gitcode_repo_in_mirror(gitcode_repo, mirror_map)
    if source == "github":
        github_repo = github_repo_from_pending_payload(payload)
        if not github_repo:
            return False
        return github_repo_in_mirror(github_repo, mirror_map)
    return False


def is_local_pending(
    pending: PendingWebhook,
    *,
    mirror_map: MirrorMap | None = None,
) -> bool:
    """Whether this process should drain/execute ``pending``.

    Attribution is solely by ``BOT_MIRROR_MAP`` (prod/studio must not overlap).
    Without a mirror map (unit tests), treat all pendings as local.
    """
    if mirror_map is None:
        return True
    return pending_repo_in_mirror(pending, mirror_map)

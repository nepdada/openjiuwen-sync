"""GitCode mirror branch / PR / CI operations."""

from __future__ import annotations

import re
import time
from collections.abc import Mapping
from typing import Optional

from gitcode_api import GitCode
from gitcode_api._exceptions import GitCodeAPIError

from bot1_pr_mirror.branch_repo import is_gitcode_rate_limited
from bot1_pr_mirror.issue_links import (
    GitCodeIssueLinkSet,
    MANAGED_BLOCK_END,
    MANAGED_BLOCK_START,
    append_gitcode_issue_links,
    body_has_gitcode_issue_reference,
    build_gitcode_issue_link_set,
    list_managed_gitcode_issue_numbers,
    related_issues_block_hash,
    remove_legacy_bot1_issue_link_lines,
    remove_gitcode_issue_links,
    render_related_issues_block,
    upsert_related_issues_block,
)
from bot1_pr_mirror.metadata import (
    build_mirror_body,
    build_mirror_meta_sync_comment,
    merge_mirror_body_metadata,
    parse_mirror_body,
)
from bot1_pr_mirror.naming import mirror_pr_title
from shared.logging.console import log
from shared.pr_pair_line import format_pr_pair_line, upsert_pr_pair_line
from shared.utils.sha import normalize_sha

GITCODE_CLA_YES_LABEL = "openJiuwen-cla/yes"
GITHUB_MIRROR_LABEL = "github-mirror"
DEFAULT_GITHUB_LABEL_COLOR = "#ededed"

# These labels are owned by the mirror/CI/CLA plumbing on GitCode.  A GitHub
# label webhook must not remove them when it aligns the user-managed label set.
GITCODE_MANAGED_LABEL_PREFIXES = (
    "openJiuwen-cla/",
    "mindspore-cla/",
    "ci-pipeline",
)
_DUPLICATE_OPEN_MR_RE = re.compile(r"!(\d+)")


def _pull_text(pull: object, *keys: str) -> str:
    for key in keys:
        value = getattr(pull, key, None)
        if value:
            return str(value)
    getter = getattr(pull, "get", None)
    if callable(getter):
        for key in keys:
            value = getter(key)
            if value:
                return str(value)
    return ""


def parse_duplicate_open_mr_number(exc: GitCodeAPIError) -> Optional[int]:
    """Extract MR number from GitCode duplicate-open-MR errors (e.g. ``!34``)."""
    if exc.status_code not in {409, 422}:
        return None
    candidates = [str(exc)]
    payload = exc.payload
    if isinstance(payload, dict):
        candidates.append(str(payload.get("error_message") or ""))
    if not any("already exists" in text.lower() for text in candidates):
        return None
    for text in candidates:
        match = _DUPLICATE_OPEN_MR_RE.search(text)
        if match:
            return int(match.group(1))
    return None


def is_missing_mirror_branch_error(exc: GitCodeAPIError) -> bool:
    """True when GitCode MR create fails because the fork mirror branch is absent."""
    if exc.status_code != 404:
        return False
    candidates = [str(exc)]
    payload = exc.payload
    if isinstance(payload, dict):
        candidates.append(str(payload.get("error_message") or ""))
    for text in candidates:
        lowered = text.lower()
        if "can not find the branch" in lowered or "cannot find the branch" in lowered:
            return True
    return False


def _pull_attr(pull: object, key: str):
    data = getattr(pull, "data", None)
    if isinstance(data, dict):
        return data.get(key)
    if isinstance(pull, Mapping):
        return pull.get(key)
    return getattr(pull, key, None)


def _field_is_set(value: object) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, str) and not value.strip():
        return False
    return bool(value)


def _user_login(user: object) -> str:
    for attr in ("login", "username", "name"):
        value = getattr(user, attr, None)
        if value:
            return str(value).strip()
    return ""


def _branch_name_from_ref(branch_ref: str) -> str:
    text = (branch_ref or "").strip()
    if ":" in text:
        return text.split(":", 1)[1]
    return text


class GitCodeMirrorService:
    def __init__(
        self,
        client: GitCode,
        *,
        branch_client: GitCode | None = None,
        mr_owner: str,
        mr_repo: str,
        branch_owner: str,
        branch_repo: str,
        codearts_test_env: str,
        gitcode_testers: tuple[str, ...] = (),
    ) -> None:
        self._client = client
        self._branch_client = branch_client or client
        self._mr_owner = mr_owner
        self._mr_repo = mr_repo
        self._branch_owner = branch_owner
        self._branch_repo = branch_repo
        self._test_env = codearts_test_env
        self._configured_testers = gitcode_testers
        self._tester_logins_cache: list[str] = []

    @property
    def mr_owner(self) -> str:
        return self._mr_owner

    @property
    def mr_repo(self) -> str:
        return self._mr_repo

    @property
    def _uses_external_branch_repo(self) -> bool:
        return (self._branch_owner, self._branch_repo) != (self._mr_owner, self._mr_repo)

    def _iter_open_mirror_pulls(self):
        """Yield open GitCode pulls across all pages (100 per page)."""
        page = 1
        while True:
            pulls = self._client.pulls.list(
                owner=self._mr_owner,
                repo=self._mr_repo,
                state="open",
                page=page,
                per_page=100,
            )
            if not isinstance(pulls, list) or not pulls:
                return
            yield from pulls
            if len(pulls) < 100:
                return
            page += 1

    def list_open_mirror_prs(self, *, github_pr: int) -> list[tuple[int, str, str]]:
        """Return open mirror PRs as ``(number, source_branch, head_sha)``."""
        matches: list[tuple[int, str, str]] = []
        for pull in self._iter_open_mirror_pulls():
            body = _pull_text(pull, "body", "description")
            meta = parse_mirror_body(body)
            if meta is None or meta.github_pr != github_pr:
                continue
            number = getattr(pull, "number", None) or getattr(pull, "iid", None)
            if number is None:
                continue
            branch = str(getattr(pull, "source_branch", None) or meta.head_sha)
            matches.append((int(number), branch, meta.head_sha))
        return matches

    def list_all_open_mirror_metas(self) -> list[tuple[int, int, str]]:
        """Return all open mirror PRs carrying bot1 metadata.

        Yields ``(gitcode_pr_number, github_pr, head_sha)`` regardless of
        GitHub-side state — callers decide what is dangling. Mirrors without
        parseable metadata are skipped.
        """
        results: list[tuple[int, int, str]] = []
        for pull in self._iter_open_mirror_pulls():
            body = _pull_text(pull, "body", "description")
            meta = parse_mirror_body(body)
            if meta is None:
                continue
            number = getattr(pull, "number", None) or getattr(pull, "iid", None)
            if number is None:
                continue
            results.append((int(number), int(meta.github_pr), meta.head_sha))
        return results

    def find_open_mirror_pr(
        self,
        *,
        github_pr: int,
        mirror_branch: str,
    ) -> Optional[int]:
        for number, branch, _sha in self.list_open_mirror_prs(github_pr=github_pr):
            if _branch_name_from_ref(branch) == mirror_branch:
                return number
        return self._find_open_mirror_pr_by_branch(mirror_branch=mirror_branch)

    def resolve_open_mirror_pr(
        self,
        *,
        github_pr: int,
        mirror_branch: str,
        state_pr_number: Optional[int] = None,
    ) -> Optional[int]:
        """Find an open mirror MR by metadata, branch name, or bot1 state."""
        found = self.find_open_mirror_pr(github_pr=github_pr, mirror_branch=mirror_branch)
        if found is not None:
            return found
        if state_pr_number and self.is_mirror_pr_open(state_pr_number):
            log(
                "bot1",
                f"reuse mirror PR #{state_pr_number} from state for github_pr={github_pr} "
                f"(metadata scan missed)",
            )
            return state_pr_number
        return None

    def _find_open_mirror_pr_by_branch(self, *, mirror_branch: str) -> Optional[int]:
        """Match open MRs by source branch when description metadata is missing."""
        expected_refs = {mirror_branch}
        if self._uses_external_branch_repo:
            expected_refs.add(f"{self._branch_owner}:{mirror_branch}")

        for pull in self._iter_open_mirror_pulls():
            raw_branch = str(getattr(pull, "source_branch", None) or "")
            branch = _branch_name_from_ref(raw_branch)
            if raw_branch not in expected_refs and branch != mirror_branch:
                continue
            number = getattr(pull, "number", None) or getattr(pull, "iid", None)
            if number is None:
                continue
            if self.is_mirror_pr_open(int(number)):
                log(
                    "bot1",
                    f"found open mirror PR #{number} by branch {raw_branch or mirror_branch} "
                    f"(metadata scan missed)",
                )
                return int(number)
        return None

    def get_mirror_pr_state(self, pr_number: int) -> str:
        """Return ``open``, ``merged``, ``closed`` or ``missing`` for a mirror PR."""
        try:
            pull = self._client.pulls.get(
                number=pr_number,
                owner=self._mr_owner,
                repo=self._mr_repo,
            )
        except GitCodeAPIError as exc:
            if exc.status_code == 404:
                return "missing"
            raise

        if isinstance(pull, dict):
            state = str(pull.get("state") or "").strip().lower()
            merged_at = pull.get("merged_at")
            merged_flag = pull.get("merged")
        else:
            state = str(_pull_attr(pull, "state") or "").strip().lower()
            merged_at = _pull_attr(pull, "merged_at")
            merged_flag = _pull_attr(pull, "merged")

        if _field_is_set(merged_at) or merged_flag in {True, 1, "1", "true"}:
            return "merged"
        if state in {"merged", "merge"}:
            return "merged"
        if state in {"", "open", "opened", "active", "locked"}:
            return "open"
        return "closed"

    def is_mirror_pr_open(self, pr_number: int) -> bool:
        return self.get_mirror_pr_state(pr_number) == "open"

    def wait_until_merged(
        self,
        pr_number: int,
        *,
        timeout_seconds: float,
        interval_seconds: float,
    ) -> str:
        """Return the mirror PR state, polling while it is still ``open``.

        GitCode marks a mirror MR merged on its own, a few seconds after a push
        to the target branch contains all of the MR's commits (Bot0's base
        sync). That marking is asynchronous, so a merged GitHub PR gets up to
        ``timeout_seconds`` to show up as merged before the caller closes it.
        """
        deadline = time.monotonic() + max(timeout_seconds, 0.0)
        while True:
            state = self.get_mirror_pr_state(pr_number)
            remaining = deadline - time.monotonic()
            if state != "open" or remaining <= 0:
                return state
            time.sleep(min(max(interval_seconds, 0.1), remaining))

    def _mirror_pr_fields(
        self,
        *,
        mirror_branch: str,
        github_pr: int,
        head_repo: str,
        head_ref: str,
        head_sha: str,
        base_repo: str,
        base_ref: str,
        base_sha: str,
        github_pr_title: str,
        github_pr_url: str,
        github_user: str = "",
        github_pr_body: Optional[str] = None,
        linked_gitcode_issues: Optional[list[int]] = None,
    ) -> tuple[str, str]:
        # github_pr_url retained for call-site compatibility; pairing URLs go via Paired line.
        del mirror_branch, linked_gitcode_issues, github_pr_url
        body = build_mirror_body(
            github_pr=github_pr,
            head_repo=head_repo,
            head_ref=head_ref,
            head_sha=head_sha,
            base_repo=base_repo,
            base_ref=base_ref,
            base_sha=base_sha,
            github_user=github_user,
            source_body=github_pr_body,
        )
        # Issue links are applied by ensure_issue_links (body markdown sync).
        title = mirror_pr_title(
            github_repo=base_repo,
            github_pr=github_pr,
            head_sha=head_sha,
            github_pr_title=github_pr_title,
        )
        return title, body

    def _mr_write_client(self) -> GitCode:
        """Client for creating/updating MRs (branch owner token when using external branch repo)."""
        if self._uses_external_branch_repo:
            return self._branch_client
        return self._client

    def _fetch_mirror_description(self, write_client: GitCode, pr_number: int) -> str:
        updated = write_client.pulls.get(
            number=pr_number,
            owner=self._mr_owner,
            repo=self._mr_repo,
        )
        return _pull_text(updated, "body", "description")

    def _description_has_head_sha(self, body: str, head_sha: str) -> bool:
        normalized = normalize_sha(head_sha)
        if not normalized:
            return False
        return normalized in (body or "").lower()

    def _refresh_mirror_description(
        self,
        write_client: GitCode,
        pr_number: int,
        *,
        body: str,
        head_sha: str,
        title: Optional[str] = None,
    ) -> bool:
        """Try pulls/issues PATCH; GitCode often no-ops description updates on open MRs."""
        update_kwargs: dict = {
            "number": pr_number,
            "owner": self._mr_owner,
            "repo": self._mr_repo,
            "body": body,
        }
        if title is not None and title.strip():
            update_kwargs["title"] = title.strip()

        for attempt in range(2):
            write_client.pulls.update(**update_kwargs)
            fetched = self._fetch_mirror_description(write_client, pr_number)
            if self._description_has_head_sha(fetched, head_sha):
                return True
            if attempt == 0:
                time.sleep(0.5)

        try:
            issue_kwargs = {
                "number": pr_number,
                "owner": self._mr_owner,
                "repo": self._mr_repo,
                "body": body,
            }
            if title is not None and title.strip():
                issue_kwargs["title"] = title.strip()
            write_client.issues.update(**issue_kwargs)
        except GitCodeAPIError as exc:
            log(
                "bot1",
                f"mirror PR #{pr_number} issues.update fallback failed: {exc}",
            )
        else:
            fetched = self._fetch_mirror_description(write_client, pr_number)
            if self._description_has_head_sha(fetched, head_sha):
                return True

        return False

    def _post_mirror_meta_comment(
        self,
        write_client: GitCode,
        pr_number: int,
        *,
        mirror_body: str,
        head_sha: str,
    ) -> bool:
        comment_body = build_mirror_meta_sync_comment(mirror_body=mirror_body, head_sha=head_sha)
        try:
            write_client.issues.create_comment(
                number=pr_number,
                owner=self._mr_owner,
                repo=self._mr_repo,
                body=comment_body,
            )
        except GitCodeAPIError as exc:
            log(
                "bot1",
                f"mirror PR #{pr_number} metadata comment failed: {exc}",
            )
            return False
        log(
            "bot1",
            f"posted mirror metadata comment on PR #{pr_number} @ {head_sha[:7]}",
        )
        return True

    def update_mirror_pr(
        self,
        pr_number: int,
        *,
        mirror_branch: str,
        github_pr: int,
        head_repo: str,
        head_ref: str,
        head_sha: str,
        base_repo: str,
        base_ref: str,
        base_sha: str,
        github_pr_title: str,
        github_pr_url: str,
        github_user: str = "",
        github_pr_body: Optional[str] = None,
        linked_gitcode_issues: Optional[list[int]] = None,
    ) -> bool:
        title, template = self._mirror_pr_fields(
            mirror_branch=mirror_branch,
            github_pr=github_pr,
            head_repo=head_repo,
            head_ref=head_ref,
            head_sha=head_sha,
            base_repo=base_repo,
            base_ref=base_ref,
            base_sha=base_sha,
            github_pr_title=github_pr_title,
            github_pr_url=github_pr_url,
            github_user=github_user,
            github_pr_body=github_pr_body,
            linked_gitcode_issues=linked_gitcode_issues,
        )
        write_client = self._mr_write_client()
        try:
            current = self._fetch_mirror_description(write_client, pr_number)
        except GitCodeAPIError as exc:
            log(
                "bot1",
                f"fetch mirror PR #{pr_number} body before metadata update failed: {exc}",
            )
            current = ""
        # Never replace the whole description — that wipes related-issues fences
        # and human edits (e.g. markdown GitHub author links).
        body = merge_mirror_body_metadata(current, template)
        body = upsert_pr_pair_line(
            body,
            github_pr=github_pr,
            gitcode_mr=pr_number,
            github_repo=base_repo,
            gitcode_owner=self._mr_owner,
            gitcode_repo=self._mr_repo,
            github_url=github_pr_url,
        )
        ok = self._refresh_mirror_description(
            write_client,
            pr_number,
            body=body,
            head_sha=head_sha,
            title=title,
        )
        if ok:
            log(
                "bot1",
                f"updated mirror PR #{pr_number} title/description on {mirror_branch} "
                f"@ {head_sha[:7]}",
            )
            return True

        log(
            "bot1",
            f"mirror PR #{pr_number} description mismatch after update: "
            f"expected head_sha {head_sha[:7]} in api_get body — posting metadata comment",
        )
        return self._post_mirror_meta_comment(
            write_client,
            pr_number,
            mirror_body=body,
            head_sha=head_sha,
        )

    def list_linked_issue_numbers(self, pr_number: int) -> list[int]:
        """Return issue numbers from GitCode's native MR↔issue API."""
        write_client = self._mr_write_client()
        try:
            issues = write_client.pulls.list_issues(
                number=pr_number,
                owner=self._mr_owner,
                repo=self._mr_repo,
            )
        except GitCodeAPIError as exc:
            if is_gitcode_rate_limited(exc):
                raise
            log("bot1", f"list linked issues for PR #{pr_number} failed: {exc}")
            return []
        numbers: list[int] = []
        seen: set[int] = set()
        for issue in issues or []:
            raw = getattr(issue, "number", None)
            if raw is None and isinstance(issue, Mapping):
                raw = issue.get("number")
            try:
                number = int(raw)
            except (TypeError, ValueError):
                continue
            if number <= 0 or number in seen:
                continue
            seen.add(number)
            numbers.append(number)
        return numbers

    def read_issue_link_observation(
        self, pr_number: int
    ) -> tuple[GitCodeIssueLinkSet, str]:
        """One-shot GitCode read for reconcile: native links + MR body.

        Uses ``pulls.list_issues`` + a single ``pulls.get`` (no duplicate body fetch).
        Rate-limit errors propagate so the poller can back off.
        """
        api_numbers = self.list_linked_issue_numbers(pr_number)
        write_client = self._mr_write_client()
        try:
            body = self._fetch_mirror_description(write_client, pr_number)
        except GitCodeAPIError as exc:
            if is_gitcode_rate_limited(exc):
                raise
            log(
                "bot1",
                f"fetch mirror PR #{pr_number} body for linked-issue set failed: {exc}",
            )
            body = ""
        body_managed = list_managed_gitcode_issue_numbers(
            body,
            owner=self._mr_owner,
            repo=self._mr_repo,
        )
        links = build_gitcode_issue_link_set(
            api_numbers=api_numbers,
            body_managed_numbers=body_managed,
        )
        return links, body

    def read_linked_issue_set(self, pr_number: int) -> GitCodeIssueLinkSet:
        """Read the current GitCode association set for a mirror MR.

        Combines:
        - native ``pulls.list_issues`` links (UI / platform associations)
        - bot-managed ``Related issue`` / legacy ``Fixes #N`` lines in the body

        ``all_numbers`` is the union (effective set). Source lists stay separate
        for reverse-sync loop suppression later.
        """
        links, _body = self.read_issue_link_observation(pr_number)
        return links

    def read_mirror_description(self, pr_number: int) -> str:
        """Fetch the current mirror MR body for reconciliation observations."""
        return self._fetch_mirror_description(self._mr_write_client(), pr_number)

    def _description_has_pair_line(
        self,
        body: str,
        *,
        github_pr: int,
        gitcode_mr: int,
        github_repo: str,
    ) -> bool:
        needle = format_pr_pair_line(
            github_pr=github_pr,
            gitcode_mr=gitcode_mr,
            github_repo=github_repo,
            gitcode_owner=self._mr_owner,
            gitcode_repo=self._mr_repo,
        )
        return needle in (body or "")

    def ensure_pr_pair_line(
        self,
        pr_number: int,
        *,
        github_pr: int,
        gitcode_mr: int,
        github_repo: str,
    ) -> bool:
        """Ensure the visible GitHub↔GitCode pairing line is on the mirror MR body.

        GitCode often no-ops ``pulls.update`` on open MR descriptions; verify the
        fetch-back body and fall back to ``issues.update`` when needed.
        """
        if int(github_pr) <= 0 or int(gitcode_mr) <= 0:
            return False
        write_client = self._mr_write_client()
        try:
            current = self._fetch_mirror_description(write_client, pr_number)
        except GitCodeAPIError as exc:
            log("bot1", f"fetch mirror PR #{pr_number} for pair line failed: {exc}")
            return False
        updated = upsert_pr_pair_line(
            current,
            github_pr=github_pr,
            gitcode_mr=gitcode_mr,
            github_repo=github_repo,
            gitcode_owner=self._mr_owner,
            gitcode_repo=self._mr_repo,
        )
        if updated == current and self._description_has_pair_line(
            current,
            github_pr=github_pr,
            gitcode_mr=gitcode_mr,
            github_repo=github_repo,
        ):
            return True

        for attempt in range(2):
            try:
                write_client.pulls.update(
                    number=pr_number,
                    owner=self._mr_owner,
                    repo=self._mr_repo,
                    body=updated,
                )
            except GitCodeAPIError as exc:
                log(
                    "bot1",
                    f"pair line pulls.update failed on mirror PR #{pr_number}: {exc}",
                )
                break
            try:
                fetched = self._fetch_mirror_description(write_client, pr_number)
            except GitCodeAPIError as exc:
                log(
                    "bot1",
                    f"pair line verify fetch failed on mirror PR #{pr_number}: {exc}",
                )
                return False
            if self._description_has_pair_line(
                fetched,
                github_pr=github_pr,
                gitcode_mr=gitcode_mr,
                github_repo=github_repo,
            ):
                log(
                    "bot1",
                    f"wrote pair line on mirror PR #{pr_number} "
                    f"(GitHub #{github_pr} ↔ GitCode !{gitcode_mr})",
                )
                return True
            if attempt == 0:
                time.sleep(0.5)

        try:
            write_client.issues.update(
                number=pr_number,
                owner=self._mr_owner,
                repo=self._mr_repo,
                body=updated,
            )
        except GitCodeAPIError as exc:
            log(
                "bot1",
                f"pair line issues.update fallback failed on mirror PR #{pr_number}: {exc}",
            )
            return False
        try:
            fetched = self._fetch_mirror_description(write_client, pr_number)
        except GitCodeAPIError as exc:
            log(
                "bot1",
                f"pair line verify fetch failed after issues.update "
                f"on mirror PR #{pr_number}: {exc}",
            )
            return False
        ok = self._description_has_pair_line(
            fetched,
            github_pr=github_pr,
            gitcode_mr=gitcode_mr,
            github_repo=github_repo,
        )
        if ok:
            log(
                "bot1",
                f"wrote pair line on mirror PR #{pr_number} via issues.update "
                f"(GitHub #{github_pr} ↔ GitCode !{gitcode_mr})",
            )
        else:
            log(
                "bot1",
                f"pair line still missing on mirror PR #{pr_number} after writes "
                f"(GitHub #{github_pr} ↔ GitCode !{gitcode_mr})",
            )
        return ok

    def ensure_related_issues_block(
        self,
        pr_number: int,
        pairs: list[tuple[int, int]],
        *,
        github_repo: str,
        gitcode_owner: str,
        gitcode_repo: str,
    ) -> Optional[tuple[list[tuple[int, int]], Optional[str]]]:
        """Materialize mapped issue pairs in the fenced mirror-MR body block."""
        write_client = self._mr_write_client()
        try:
            current = self._fetch_mirror_description(write_client, pr_number)
        except GitCodeAPIError as exc:
            log("bot1", f"fetch mirror PR #{pr_number} related-issues block failed: {exc}")
            return None

        updated = remove_legacy_bot1_issue_link_lines(
            current,
            gitcode_owner=gitcode_owner,
            gitcode_repo=gitcode_repo,
        )
        from bot1_pr_mirror.issue_links import _sort_issue_pairs

        wanted_pairs = _sort_issue_pairs(list(pairs))
        block = render_related_issues_block(
            side="gitcode",
            pairs=wanted_pairs,
            github_repo=github_repo,
            gitcode_owner=gitcode_owner,
            gitcode_repo=gitcode_repo,
        )
        block_hash: Optional[str]
        if wanted_pairs:
            updated = upsert_related_issues_block(updated, block)
            block_hash = related_issues_block_hash(block)
        else:
            if MANAGED_BLOCK_START in updated and MANAGED_BLOCK_END in updated:
                updated = upsert_related_issues_block(updated, "")
            block_hash = None

        if updated != current:
            try:
                write_client.pulls.update(
                    number=pr_number,
                    owner=self._mr_owner,
                    repo=self._mr_repo,
                    body=updated,
                )
            except GitCodeAPIError as exc:
                log(
                    "bot1",
                    f"related-issues body update failed on mirror PR #{pr_number}: {exc}",
                )
                return None
        return wanted_pairs, block_hash

    def ensure_issue_links(self, pr_number: int, issue_numbers: list[int]) -> list[int]:
        """Sync GitCode issue links in the MR body to exactly ``issue_numbers``.

        Adds labeled markdown URLs for missing numbers and removes bot-managed
        link lines for numbers that are no longer wanted.

        Returns the deduped wanted list (empty when all links should be cleared).
        """
        wanted: list[int] = []
        seen: set[int] = set()
        for raw in issue_numbers:
            try:
                number = int(raw)
            except (TypeError, ValueError):
                continue
            if number <= 0 or number in seen:
                continue
            seen.add(number)
            wanted.append(number)

        write_client = self._mr_write_client()
        try:
            current = self._fetch_mirror_description(write_client, pr_number)
        except GitCodeAPIError as exc:
            log(
                "bot1",
                f"fetch mirror PR #{pr_number} body for issue links failed: {exc}",
            )
            current = ""

        updated = current
        managed_present = list_managed_gitcode_issue_numbers(
            updated, owner=self._mr_owner, repo=self._mr_repo
        )
        to_remove = [n for n in managed_present if n not in seen]
        if to_remove:
            updated = remove_gitcode_issue_links(
                updated,
                to_remove,
                owner=self._mr_owner,
                repo=self._mr_repo,
            )

        to_add = [
            n
            for n in wanted
            if not body_has_gitcode_issue_reference(
                updated, n, owner=self._mr_owner, repo=self._mr_repo
            )
        ]
        if to_add:
            updated = append_gitcode_issue_links(
                updated,
                to_add,
                owner=self._mr_owner,
                repo=self._mr_repo,
            )

        if updated != current:
            try:
                write_client.pulls.update(
                    number=pr_number,
                    owner=self._mr_owner,
                    repo=self._mr_repo,
                    body=updated,
                )
            except GitCodeAPIError as exc:
                log(
                    "bot1",
                    f"issue-link body update failed on PR #{pr_number}: {exc}",
                )
                still = set(
                    list_managed_gitcode_issue_numbers(
                        current, owner=self._mr_owner, repo=self._mr_repo
                    )
                )
                return [n for n in wanted if n in still]
            if to_remove:
                log(
                    "bot1",
                    f"removed GitCode issue links {to_remove} on mirror PR #{pr_number}",
                )
            if to_add:
                log(
                    "bot1",
                    f"appended GitCode issue links {to_add} on mirror PR #{pr_number}",
                )

        return list(wanted)

    def _tester_logins(self) -> list[str]:
        if self._tester_logins_cache:
            return self._tester_logins_cache
        if self._configured_testers:
            self._tester_logins_cache = list(self._configured_testers)
            return self._tester_logins_cache
        login = _user_login(self._client.users.me())
        if not login:
            raise ValueError(
                "cannot resolve GitCode tester login from token; set GITCODE_TESTERS in bot1.env"
            )
        self._tester_logins_cache = [login]
        log("bot1", f"using GitCode token user as MR tester: {login}")
        return self._tester_logins_cache

    def ensure_pr_testers(self, pr_number: int) -> None:
        """GitCode requires the caller to be an MR tester before request_test."""
        testers = self._tester_logins()
        try:
            self._client.pulls.add_testers(
                number=pr_number,
                testers=testers,
                owner=self._mr_owner,
                repo=self._mr_repo,
            )
            log("bot1", f"added testers {testers} to mirror PR #{pr_number}")
        except GitCodeAPIError as exc:
            # Already assigned or insufficient permission to add — try request_test anyway.
            log("bot1", f"add_testers warning for PR #{pr_number}: {exc}")

    def mark_github_mirror_label(self, pr_number: int) -> None:
        try:
            self._client.pulls.add_labels(
                number=pr_number,
                labels=[GITHUB_MIRROR_LABEL],
                owner=self._mr_owner,
                repo=self._mr_repo,
            )
            log("bot1", f"labeled mirror PR #{pr_number} with {GITHUB_MIRROR_LABEL}")
        except GitCodeAPIError as exc:
            log("bot1", f"add_labels warning for PR #{pr_number}: {exc}")

    @staticmethod
    def _label_name(label: object) -> str:
        if isinstance(label, str):
            return label.strip()
        if isinstance(label, dict):
            return str(label.get("name") or label.get("title") or "").strip()
        return str(getattr(label, "name", "") or getattr(label, "title", "")).strip()

    @staticmethod
    def _gitcode_managed_label(name: str) -> bool:
        return name == GITHUB_MIRROR_LABEL or any(
            name.startswith(prefix) for prefix in GITCODE_MANAGED_LABEL_PREFIXES
        )

    def sync_github_labels(self, pr_number: int, labels: tuple[str, ...]) -> None:
        """Align GitHub-owned PR labels onto the GitCode mirror PR.

        GitCode requires repository labels to exist before they can be attached.
        Missing definitions are created best-effort. GitCode-only CI/CLA labels
        and the mirror marker are preserved, while ordinary labels follow the
        GitHub snapshot exactly.
        """
        desired_user = tuple(
            dict.fromkeys(name.strip() for name in labels if name.strip())
        )
        try:
            attached = {
                name
                for item in self._client.pulls.list_labels(
                    number=pr_number,
                    owner=self._mr_owner,
                    repo=self._mr_repo,
                )
                if (name := self._label_name(item))
            }
        except GitCodeAPIError as exc:
            log("bot1", f"list labels warning for PR #{pr_number}: {exc}")
            return

        try:
            defined = {
                name
                for item in self._client.labels.list(
                    owner=self._mr_owner,
                    repo=self._mr_repo,
                )
                if (name := self._label_name(item))
            }
        except GitCodeAPIError as exc:
            log("bot1", f"list repository labels warning for PR #{pr_number}: {exc}")
            defined = set()

        for name in desired_user:
            if name in defined:
                continue
            try:
                self._client.labels.create(
                    name=name,
                    color=DEFAULT_GITHUB_LABEL_COLOR,
                    owner=self._mr_owner,
                    repo=self._mr_repo,
                )
                defined.add(name)
            except GitCodeAPIError as exc:
                # A concurrent job may have created it. Attaching below is the
                # authoritative check, so keep going on create conflicts/errors.
                log(
                    "bot1",
                    f"create label warning {name!r} for PR #{pr_number}: {exc}",
                )

        preserved = sorted(
            name for name in attached if self._gitcode_managed_label(name)
        )
        desired = list(dict.fromkeys([*preserved, GITHUB_MIRROR_LABEL, *desired_user]))
        if attached == set(desired):
            return
        try:
            self._client.pulls.replace_labels(
                number=pr_number,
                labels=desired,
                owner=self._mr_owner,
                repo=self._mr_repo,
            )
            log("bot1", f"synced GitHub labels to mirror PR #{pr_number}: {desired}")
        except GitCodeAPIError as exc:
            log("bot1", f"replace labels warning for PR #{pr_number}: {exc}")

    def mark_cla_yes_label(self, pr_number: int) -> None:
        try:
            self._client.pulls.add_labels(
                number=pr_number,
                labels=[GITCODE_CLA_YES_LABEL],
                owner=self._mr_owner,
                repo=self._mr_repo,
            )
            log("bot1", f"labeled mirror PR #{pr_number} with {GITCODE_CLA_YES_LABEL}")
        except GitCodeAPIError as exc:
            log("bot1", f"add_labels warning for PR #{pr_number}: {exc}")

    def create_mirror_pr(
        self,
        *,
        mirror_branch: str,
        github_pr: int,
        head_repo: str,
        head_ref: str,
        head_sha: str,
        base_repo: str,
        base_ref: str,
        base_sha: str,
        github_pr_title: str,
        github_pr_url: str,
        github_user: str = "",
        github_pr_body: Optional[str] = None,
        linked_gitcode_issues: Optional[list[int]] = None,
    ) -> int:
        title, body = self._mirror_pr_fields(
            mirror_branch=mirror_branch,
            github_pr=github_pr,
            head_repo=head_repo,
            head_ref=head_ref,
            head_sha=head_sha,
            base_repo=base_repo,
            base_ref=base_ref,
            base_sha=base_sha,
            github_pr_title=github_pr_title,
            github_pr_url=github_pr_url,
            github_user=github_user,
            github_pr_body=github_pr_body,
            linked_gitcode_issues=linked_gitcode_issues,
        )
        head = mirror_branch
        fork_path = None
        if self._uses_external_branch_repo:
            head = f"{self._branch_owner}:{mirror_branch}"
            fork_path = f"{self._branch_owner}/{self._branch_repo}"

        write_client = self._mr_write_client()
        created = write_client.pulls.create(
            title=title,
            head=head,
            base=base_ref,
            owner=self._mr_owner,
            repo=self._mr_repo,
            body=body,
            fork_path=fork_path,
            labels=[GITHUB_MIRROR_LABEL],
        )
        number = int(getattr(created, "number", None) or getattr(created, "iid"))
        branch_repo = f"{self._branch_owner}/{self._branch_repo}"
        via = "branch token" if write_client is self._branch_client else "MR token"
        log(
            "bot1",
            f"created mirror PR #{number} via {via} on {branch_repo}:{mirror_branch} "
            f"-> {self._mr_owner}/{self._mr_repo} for {base_repo}#{github_pr}",
        )
        return number

    def trigger_codearts_ci(self, pr_number: int) -> bool:
        """Trigger CodeArts CI; return False when GitCode rejects the test request."""
        self.ensure_pr_testers(pr_number)
        payload = {"env": self._test_env}
        try:
            self._client.pulls.request_test(
                number=pr_number,
                owner=self._mr_owner,
                repo=self._mr_repo,
                **payload,
            )
        except GitCodeAPIError as exc:
            log(
                "bot1",
                f"CodeArts CI trigger failed on PR #{pr_number}: {exc}. "
                f"Set GITCODE_TESTERS to the token account login if needed.",
            )
            return False
        log("bot1", f"triggered CodeArts CI on mirror PR #{pr_number} (env={self._test_env})")
        return True

    def close_mirror_pr(self, pr_number: int) -> None:
        try:
            self._client.pulls.update(
                number=pr_number,
                owner=self._mr_owner,
                repo=self._mr_repo,
                state="closed",
            )
            log("bot1", f"closed mirror PR #{pr_number}")
        except GitCodeAPIError as exc:
            if exc.status_code == 404:
                log("bot1", f"mirror PR #{pr_number} not found during cleanup")
                return
            if exc.status_code == 400:
                log(
                    "bot1",
                    f"mirror PR #{pr_number} already closed or not closeable during cleanup: {exc}",
                )
                return
            raise

    def mirror_branch_exists(self, branch: str) -> bool:
        try:
            self._branch_client.branches.get(
                branch=branch,
                owner=self._branch_owner,
                repo=self._branch_repo,
            )
            return True
        except GitCodeAPIError as exc:
            if exc.status_code == 404:
                return False
            raise

    def branch_points_to_sha(self, branch: str, sha: str) -> bool:
        try:
            detail = self._branch_client.branches.get(
                branch=branch,
                owner=self._branch_owner,
                repo=self._branch_repo,
            )
        except GitCodeAPIError as exc:
            if exc.status_code == 404:
                return False
            raise
        commit = getattr(detail, "commit", None)
        if commit is None:
            return False
        commit_sha = ""
        if hasattr(commit, "id"):
            commit_sha = str(getattr(commit, "id") or "")
        elif hasattr(commit, "sha"):
            commit_sha = str(getattr(commit, "sha") or "")
        elif isinstance(commit, dict):
            commit_sha = str(commit.get("id") or commit.get("sha") or "")
        return normalize_sha(commit_sha) == normalize_sha(sha)

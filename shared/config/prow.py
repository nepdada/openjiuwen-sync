"""Prow config YAML parsing and branch map utilities."""

from __future__ import annotations

import re
from pathlib import Path
from typing import List

from .env import strip_quotes


def parse_branch_map_raw(branch_map_raw: str) -> dict[str, list[str]]:
    """Parse ``BRANCH_MAP`` env value: ``repo:branch repo2:a,b``."""
    mapping: dict[str, list[str]] = {}
    for entry in branch_map_raw.split():
        if ":" not in entry:
            continue
        repo, branches_raw = entry.split(":", 1)
        repo = repo.strip()
        if not repo:
            continue
        branches = [b.strip() for b in branches_raw.split(",") if b.strip()]
        if branches:
            mapping[repo] = branches
    return mapping


def parse_branch_checks(
    repos: List[str],
    *,
    default_branch: str = "main",
    branch_map_raw: str = "",
) -> List[tuple[str, str]]:
    """Return ``(repo, branch)`` pairs to inspect for SHA alignment."""
    default = (default_branch or "main").strip() or "main"
    branch_map = parse_branch_map_raw(branch_map_raw)
    checks: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for repo in repos:
        repo = repo.strip()
        if not repo:
            continue
        branches = branch_map.get(repo) or [default]
        for branch in branches:
            key = (repo, branch)
            if key in seen:
                continue
            seen.add(key)
            checks.append(key)
    return checks


def _line_indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _collect_yaml_list_items(lines: list[str], start_index: int) -> tuple[list[str], int]:
    """Collect ``- item`` lines immediately under a ``repos:`` (or similar) key."""
    block_indent = _line_indent(lines[start_index])
    items: list[str] = []
    i = start_index + 1
    while i < len(lines):
        line = lines[i]
        if not line.strip() or line.strip().startswith("#"):
            i += 1
            continue
        if _line_indent(line) <= block_indent:
            break
        match = re.match(r"^\s+-\s+(.+?)\s*(#.*)?$", line)
        if not match:
            break
        items.append(strip_quotes(match.group(1)))
        i += 1
    return items, i


def parse_prow_config(path: Path) -> tuple[str, str, List[str]]:
    """Return (ORG_GH, ORG_GC, repos) parsed from a prow-config.yaml."""
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()

    mapping: dict[str, str] = {}
    in_pair = False
    in_mapping = False
    for line in lines:
        if re.match(r"^\s*pair:\s*$", line):
            in_pair = True
            in_mapping = False
            continue
        if in_pair and re.match(r"^\s{2}\w", line) and not line.startswith("    "):
            if not line.strip().startswith("pair:"):
                in_pair = False
                in_mapping = False
        if in_pair and re.search(r"org_mapping:\s*$", line):
            in_mapping = True
            continue
        if in_mapping:
            match = re.match(r"^\s+([^#:\s][^:]*):\s*(.+?)\s*(#.*)?$", line)
            if match:
                mapping[strip_quotes(match.group(1))] = strip_quotes(match.group(2))
                continue
            if line.strip() and not line[0].isspace():
                in_mapping = False

    gh_repos: list[str] = []
    gh_org = ""
    gc_org = ""
    gc_repos: list[str] = []
    in_gitcode = False

    i = 0
    while i < len(lines):
        line = lines[i]

        if re.match(r"^\s{2}gitcode:\s*$", line):
            in_gitcode = True
            i += 1
            continue
        if re.match(r"^\s{2}[A-Za-z0-9_]", line) and not line.startswith("    "):
            stripped = line.strip()
            if stripped != "gitcode:" and not stripped.startswith("gitcode:"):
                in_gitcode = False

        if in_gitcode:
            org_match = re.match(r"^\s+org:\s*(.+?)\s*(#.*)?$", line)
            if org_match:
                gc_org = strip_quotes(org_match.group(1))

        if re.match(r"^\s+repos:\s*$", line):
            items, next_i = _collect_yaml_list_items(lines, i)
            if in_gitcode:
                for item in items:
                    if "/" in item:
                        org, repo = item.split("/", 1)
                        gc_org = gc_org or org
                        if repo not in gc_repos:
                            gc_repos.append(repo)
                    elif item not in gc_repos:
                        gc_repos.append(item)
            else:
                for item in items:
                    if "/" not in item:
                        continue
                    org, repo = item.split("/", 1)
                    if org in ("http", "https"):
                        continue
                    gh_org = gh_org or org
                    if repo not in gh_repos:
                        gh_repos.append(repo)
            i = next_i
            continue
        i += 1

    if mapping:
        gh_orgs = list(mapping.keys())
        gh_org = gh_org or (gh_orgs[0] if gh_orgs else "")
        gc_org = gc_org or mapping.get(gh_org, "")

    repos = gh_repos or gc_repos
    if not repos:
        raise ValueError(f"no repos found in config: {path}")
    if not gh_org or not gc_org:
        raise ValueError(f"could not determine ORG_GH / ORG_GC from config: {path}")
    return gh_org, gc_org, repos

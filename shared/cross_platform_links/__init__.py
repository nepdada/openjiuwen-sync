"""Cross-platform issue/PR link rewrite (GitHub ↔ GitCode).

Pure rewrite helpers shared by Bot1 / Bot2 / Bot3 / Bot4. State indexes and live
meta resolvers stay in the bot packages and inject lookup callables here.
"""

from shared.cross_platform_links.models import (
    GitcodeLookupFn,
    GitcodePrLookupFn,
    GithubLookupFn,
    MappedGitcodeIssue,
    MappedGitcodePr,
    MappedGithubIssue,
    MappedGithubPr,
    PrLookupFn,
)
from shared.cross_platform_links.rewrite import (
    compose_gitcode_pr_lookups,
    compose_github_pr_lookups,
    prepare_gitcode_to_github_body,
    prepare_github_to_gitcode_body,
    rewrite_gitcode_issue_links,
    rewrite_github_issue_refs,
)
from shared.gitcode_comments.format import neutralize_github_hash_autolinks

__all__ = [
    "GitcodeLookupFn",
    "GitcodePrLookupFn",
    "GithubLookupFn",
    "MappedGitcodeIssue",
    "MappedGitcodePr",
    "MappedGithubIssue",
    "MappedGithubPr",
    "PrLookupFn",
    "compose_gitcode_pr_lookups",
    "compose_github_pr_lookups",
    "neutralize_github_hash_autolinks",
    "prepare_gitcode_to_github_body",
    "prepare_github_to_gitcode_body",
    "rewrite_gitcode_issue_links",
    "rewrite_github_issue_refs",
]

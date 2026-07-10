"""Configuration and environment management for the mirror bots."""

from .defaults import (
    DEFAULT_CONFIG_FILE,
    DEFAULT_ENV_FILES,
    DEFAULT_GITHUB_FORK_TOKEN_FILES,
    DEFAULT_GITHUB_TOKEN_FILES,
    DEFAULT_GITCODE_TOKEN_FILES,
)
from .env import (
    first_existing_file,
    load_env_file_into_os,
    normalize_env_value,
    parse_env_bool,
    read_token_file,
    resolve_env_file,
    resolve_gitcode_branch_token,
    resolve_github_fork_token,
    strip_inline_env_comment,
    strip_quotes,
)
from .mirror_map import (
    MirrorMap,
    MirrorTarget,
    load_mirror_map,
    normalize_github_repo,
    parse_mirror_map_raw,
)
from .prow import parse_prow_config

__all__ = [
    "DEFAULT_CONFIG_FILE",
    "DEFAULT_ENV_FILES",
    "DEFAULT_GITHUB_TOKEN_FILES",
    "DEFAULT_GITHUB_FORK_TOKEN_FILES",
    "DEFAULT_GITCODE_TOKEN_FILES",
    "first_existing_file",
    "MirrorMap",
    "MirrorTarget",
    "load_env_file_into_os",
    "load_mirror_map",
    "normalize_env_value",
    "normalize_github_repo",
    "parse_env_bool",
    "parse_mirror_map_raw",
    "parse_prow_config",
    "read_token_file",
    "resolve_env_file",
    "resolve_gitcode_branch_token",
    "resolve_github_fork_token",
    "strip_inline_env_comment",
    "strip_quotes",
]

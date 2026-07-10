"""Default production paths for mirror bots."""

DEFAULT_CONFIG_FILE = "/opt/prowx-deploy/prow-config.yaml"
DEFAULT_GITHUB_TOKEN_FILES = (
    "/opt/prowx-secrets/github-token",
    "/opt/prowx-secrets/github-token/token",
)
DEFAULT_GITCODE_TOKEN_FILES = (
    "/opt/prowx-secrets/gitcode-token",
    "/opt/prowx-secrets/gitcode-token/token",
)
DEFAULT_GITHUB_FORK_TOKEN_FILES = (
    "/opt/prowx-secrets/bot0-github-fork",
    "/opt/prowx-secrets/bot0-github-fork/token",
)
DEFAULT_ENV_FILES = (
    "/root/check-main-sha.env",
    "/opt/prowx-deploy/pair-sync.env",
)

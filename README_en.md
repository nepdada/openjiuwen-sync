# openJiuwen-sync

[中文](README.md)

One-way GitHub → GitCode synchronization. GitHub is the development repository and sole source of truth; GitCode is a downstream mirror for branches, pull requests, comments, labels, and issues.

Production runs as GitHub webhook → Jenkins job → one-shot script. No resident webhook service is required:

```bash
python -m pip install -e GitCode-API -e bot0 -e bot1 -e bot2 -e bot3
bash scripts/jenkins-run-github-sync.sh
```

| GitHub event | Worker | Result |
|---|---|---|
| `push` | Bot0 | Mirror a GitHub branch to the same GitCode branch |
| `pull_request` | Bot1 | Mirror PR lifecycle, title/body, labels, and linked issues |
| PR comments and reviews | Bot2 | Mirror PR comments, reviews, and thread resolution |
| `issues` and issue comments | Bot3 | Mirror issue lifecycle, comments, labels, type, and priority |

Do not connect GitCode webhooks to these jobs. Legacy GitCode → GitHub paths remain only for migration compatibility and are disabled by default through `BOT2_ENABLE_GITCODE_TO_GITHUB_SYNC=false` and `BOT3_ENABLE_GITCODE_TO_GITHUB_SYNC=false`.

See [docs/JENKINS-WEBHOOK-MODE.md](docs/JENKINS-WEBHOOK-MODE.md) for Jenkins setup, event subscriptions, credentials, and persistent state requirements.

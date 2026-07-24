# Bot 4 — GitCode open PR → GitHub PR

Bot 4 listens for GitCode PR webhooks (no historical backfill). When a PR is
`open`, has `openJiuwen-cla/yes`, and is not `conflicted`, it:

1. Pushes the GitCode PR head to a GitHub fork branch `sync/pr-{mr}`
2. Creates or updates an upstream GitHub PR from that fork branch
3. Writes `bot4-pr-sync-meta` on both PR bodies and labels the GitHub PR `sync-managed`

On unmerged `close`/`closed`, Bot4 reverses that: closes the GitHub PR, deletes the
fork branch, and clears the mapping from `bot4-pr-state.json`. Merges stay with Bot 0.

Comments stay with Bot 2. Merge cleanup stays with Bot 0 (which now recognizes Bot4 meta).

```bash
python -m bot4_pr_sync serve
```

Configure from [`bot4-studio.env.example`](./bot4-studio.env.example) for test-sync.

**Studio K8s deploy**见 **[DEPLOY-UBUNTU-K8S.md](./DEPLOY-UBUNTU-K8S.md)**.

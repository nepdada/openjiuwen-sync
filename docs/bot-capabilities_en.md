# Bot capabilities (GitHub → GitCode)

Production is driven by GitHub webhooks invoking one-shot Jenkins scripts. GitHub is the sole source of truth.

| Bot | Direction | GitHub event | Capability |
|---|---|---|---|
| Bot0 | GitHub → GitCode | `push` and merged-PR fallback | Push the exact GitHub branch SHA to the same GitCode branch |
| Bot1 | GitHub → GitCode | `pull_request` | PR lifecycle, title/body, code, user labels, and linked issues; preserve GitCode CI/CLA labels |
| Bot2 | GitHub → GitCode | PR comment/review events | PR comments, reviews, edits, deletes, and thread resolution |
| Bot3 | GitHub → GitCode | `issues` and issue comments | Issue lifecycle, comments, labels, type, and priority |
| Bot4 | Disabled | — | Legacy GitCode → GitHub PR compatibility code |
| Bot5 | Disabled | — | Legacy GitCode → GitHub Release compatibility code |

One-way guards: `BOT2_ENABLE_GITCODE_TO_GITHUB_SYNC=false` and `BOT3_ENABLE_GITCODE_TO_GITHUB_SYNC=false`. Production must not register GitCode webhooks.

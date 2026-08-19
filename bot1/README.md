# Bot 1 — GitHub PR → GitCode 镜像 PR

监听 GitHub `pull_request`（`opened` / `synchronize` / `reopened` / `closed`），把符合条件的 PR 当前 `head_sha` 推到 GitCode，创建**镜像 PR** 供 CodeArts CI，并在 GitHub PR 关闭时清理镜像 PR / 临时分支。

生产默认 **`serve`**（webhook + 后台 pending poller）。条件未就绪（不可合并、CLA、检查状态等）会入队 pending 重试。

跳过 Bot 0 原生导出 PR，以及 Bot 4 的 `sync-managed` PR，避免把已搬运的 GitHub PR 再镜像回去。

能力对照见 [`docs/bot-capabilities.md`](../docs/bot-capabilities.md)。  
**生产部署**见 **[DEPLOY-UBUNTU-K8S.md](./DEPLOY-UBUNTU-K8S.md)**。

## 还能做什么

- 打 GitHub `ci-running`、冲突等标签；CLA 未过可留言引导
- **双向 PR↔Issue 关联**（读 Bot 3 映射 + tombstone；映射未就绪则延后）。独立 reconcile 定时器，默认 600s
- 生产凭据优先 **GitHub App**（`bot1-github-app` / mirror bot），与 Bot 2 / Bot 3 不是同一个 App；未配 App 时可回退 PAT

## 运行

| 场景 | 命令 |
|------|------|
| **生产 K8s** | 镜像 `CMD python -m bot1_pr_mirror serve` |
| **本地** | `python -m bot1_pr_mirror serve` 或 `poll` |
| **单次调试** | `python -m bot1_pr_mirror handle tests/fixtures/pull_request_opened.json` |

```bash
cd /path/to/github-gitcode-pr
pip install -e GitCode-API -e "bot1[dev]"
export PYTHONPATH=/path/to/github-gitcode-pr
python -m bot1_pr_mirror serve
# POST http://localhost:8080/webhook
```

GitHub webhook：Events **Pull requests**；Secret 与 `GITHUB_WEBHOOK_SECRET` 一致。无域名见 [DEPLOY §8a](./DEPLOY-UBUNTU-K8S.md#8a-nipio--https无自有域名推荐)。

## 数据流

```mermaid
sequenceDiagram
    participant GH as GitHub Webhook
    participant B1 as Bot1 Handler
    participant ST as JsonFileStateStore
    participant GIT as GitMirrorSync
    participant GC as GitCode API

    GH->>B1: pull_request event
    alt opened/synchronize/reopened
        B1->>GIT: push -> github-pr-{n}-{sha7}
        B1->>GC: pulls.create (新镜像 PR)
        B1->>GH: label ci-running
        opt BOT1_TRIGGER_CODEARTS_CI=1
            B1->>GC: pulls.request_test
        end
        B1->>ST: snapshots[] + last_head_sha
    else closed
        B1->>GC: close all mirror PRs
        B1->>GIT: delete all snapshot branches
    end
```

| 项目 | 规则 |
|------|------|
| 镜像分支 | 每次同步 `github-pr-{n}-{sha7}` |
| PR 更新 | 新 `head_sha` → 新分支 + 新镜像 PR |
| 幂等 | `X-GitHub-Delivery` 去重；同 `head_sha` 已同步则跳过 |
| 状态 | `BOT1_DATA_DIR`（K8s PVC `/data/bot1`）；prod↔studio 可共用，map 不可重叠 |

镜像 PR 的 **target 分支**取自 GitHub PR 的 base branch。描述里嵌入 `bot1-mirror-meta`，供 Bot 0 / Bot 2 反查。

## 配置要点

凭据：GitHub App 或 `GITHUB_TOKEN` / `GITHUB_TOKEN_FILE`；GitCode `GITCODE_TOKEN_FILE`。外部 branch 仓用 `GITCODE_BRANCH_TOKEN`。

| 变量 | 说明 | 默认 |
|------|------|------|
| `BOT_MIRROR_MAP` | `github_org/repo:gitcode_org/repo`；外部 branch 仓可写 `gh:gc@branch_org/branch_repo` | 必填 |
| `BOT1_SKIP_BOT0_EXPORT_PRS` | 跳过 Bot 0 导出 PR | `true` |
| `BOT1_SKIP_BOT4_SYNC_PRS` | 跳过 Bot 4 `sync-managed` PR | `true` |
| `BOT1_TRIGGER_CODEARTS_CI` | 是否显式 `request_test` | `0`（流水线监听 PR 创建时不必开） |
| `BOT1_DATA_DIR` | 状态 + git 缓存 | `/data/bot1` |
| `BOT1_LISTEN_PORT` | webhook 端口 | `8080` |

完整列表见 [`bot1.env.example`](./bot1.env.example)。

## 测试

```bash
cd bot1
PYTHONPATH=.. pytest -q
```

## 相关文档

- [DEPLOY-UBUNTU-K8S.md](./DEPLOY-UBUNTU-K8S.md)
- [../docs/PIPELINE-TECHNICAL-REPORT.md](../docs/PIPELINE-TECHNICAL-REPORT.md)

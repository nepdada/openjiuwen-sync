# Bot 1 — GitHub PR → GitCode 镜像 PR

> 当前生产只通过 Jenkins 单次脚本触发；`pull_request` 的 `labeled` / `unlabeled` 事件也会把 GitHub 普通标签对齐到 GitCode，并保留 GitCode CI/CLA 管理标签。

监听 GitHub `pull_request`（`opened` / `synchronize` / `reopened` / `closed`），把符合条件的 PR 当前 `head_sha` 推到 GitCode，创建**镜像 PR** 供 CodeArts CI，并在 GitHub PR 关闭时清理镜像 PR / 临时分支。

如果只有 Jenkins 节点能访问 GitHub / GitCode 外网，生产不要部署 Bot1 常驻服务，直接让 Jenkins webhook job 执行 `scripts/jenkins-run-pr-mirror.sh`。

原有 **`serve`**（进程内 handler + 后台 pending poller）仍保留，仅适用于 Bot1 所在机器本身能访问外网的部署。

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
| **Jenkins 生产** | `bot1/scripts/jenkins-run-pr-mirror.sh` |
| **可出网 K8s** | 镜像 `CMD python -m bot1_pr_mirror serve` |
| **本地** | `python -m bot1_pr_mirror serve`、`poll` 或 `handle-pr` |
| **单次调试** | `python -m bot1_pr_mirror handle tests/fixtures/pull_request_opened.json` |

```bash
cd /path/to/github-gitcode-pr
pip install -e GitCode-API -e "bot1[dev]"
export PYTHONPATH=/path/to/github-gitcode-pr
bot1/scripts/jenkins-run-pr-mirror.sh
```

Jenkins webhook job 推荐传入原始 GitHub payload（`WEBHOOK_PAYLOAD_FILE`、`WEBHOOK_PAYLOAD`、`GITHUB_EVENT_PATH` 或 `payload`）。如果只能传 PR 号，则设置 `GITHUB_REPO` + `GITHUB_PR` / `CHANGE_ID`，脚本会在 Jenkins 节点上通过 GitHub API 拉取 PR 详情后执行。

同时必须配置 GitHub 仓库到 GitCode 仓库的映射。推荐在 `bot1/bot1.env` 中写 `BOT_MIRROR_MAP=rainyhorse/openJiuwen:gitcode_owner/gitcode_repo`；也可以在 Jenkins 参数里设置同名变量。若只设置 `GITCODE_REPO=gitcode_owner/gitcode_repo`，脚本会自动按当前 `GITHUB_REPO` 生成 `BOT_MIRROR_MAP`。

脚本默认会自动使用 `bot1/bot1.env`，并创建 `$WORKSPACE/.openjiuwen-sync-data/bot1` 作为状态目录；如果 workspace 会被清理，请设置 `OPENJIUWEN_SYNC_DATA_ROOT` 到 Jenkins 节点上的持久目录。

完整 Jenkins 模式说明见 [`docs/JENKINS-WEBHOOK-MODE.md`](../docs/JENKINS-WEBHOOK-MODE.md)。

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
        opt merged=true
            B1->>GC: pulls.get 轮询，确认镜像 PR 已被 GitCode 标为 merged
        end
        B1->>GC: close 未合入的镜像 PR（合入的保持 merged）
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

### GitHub PR 合入后的镜像 PR 状态

GitCode 更新接口只支持 `open` / `closed`，不能直接设为「已合入」。镜像 PR 显示为已合入，靠的是 GitCode 自己的自动判定：目标分支收到一次包含该 PR 全部提交的 push（即 Bot 0 把 GitHub base 分支同步过来）后，几秒内会把 PR 自动标成 merged。因此：

1. 总入口 `scripts/jenkins-run-github-sync.sh` 在 `pull_request.closed + merged=true` 时先跑 Bot 0 分支同步，再跑 Bot 1；
2. Bot 1 清理时，对 `merged=true` 的事件先轮询镜像 PR 状态（最多 `BOT1_MERGED_VERIFY_TIMEOUT_SECONDS`，每 `BOT1_MERGED_VERIFY_INTERVAL_SECONDS` 一次）。已是 merged 的不再关闭；
3. 超时仍是 open（Bot 0 未同步或延迟，或 squash / rebase 合入使提交 SHA 不同）的，照旧关闭，并在日志里输出 `WARNING: GitHub PR ... was merged but mirror PRs [...] were not merged on GitCode`。

GitHub 端「Create a merge commit」合入才能被自动标记；squash / rebase 合入后镜像 PR 仍会是 closed。`cleanup-sweep` 处理的是早已合入的 PR，只检查一次，不等待。

## 配置要点

凭据：GitHub App 或 `GITHUB_TOKEN` / `GITHUB_TOKEN_FILE`；GitCode `GITCODE_TOKEN_FILE`。外部 branch 仓用 `GITCODE_BRANCH_TOKEN`。

| 变量 | 说明 | 默认 |
|------|------|------|
| `BOT_MIRROR_MAP` | `github_org/repo:gitcode_org/repo`；外部 branch 仓可写 `gh:gc@branch_org/branch_repo` | 必填 |
| `BOT1_SKIP_BOT0_EXPORT_PRS` | 跳过 Bot 0 导出 PR | `true` |
| `BOT1_SKIP_BOT4_SYNC_PRS` | 跳过 Bot 4 `sync-managed` PR | `true` |
| `BOT1_TRIGGER_CODEARTS_CI` | 是否显式 `request_test` | `0`（流水线监听 PR 创建时不必开） |
| `BOT1_MERGED_VERIFY_TIMEOUT_SECONDS` | PR 合入后等待镜像 PR 变为 merged 的最长秒数；`0` 只检查一次 | `30` |
| `BOT1_MERGED_VERIFY_INTERVAL_SECONDS` | 上述轮询间隔（秒） | `3` |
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

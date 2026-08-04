# openJiuwen-sync

GitHub ↔ GitCode 镜像同步流水线：六个 bot 协同完成 PR 镜像、CI 回写、合入后分支同步、Issue 镜像、GitCode 原生 open PR 搬运，以及 Release 同步。

生产部署以 **webhook `serve`** 为主（Bot 5 为 CronJob）；prod / studio 可共用或拆分 PVC，通过不重叠的 `BOT_MIRROR_MAP` 隔离仓库。

| Bot | 目录 | 职责 |
|-----|------|------|
| Bot 0 | [`bot0/`](bot0/) | GitCode MR 合入 → GitHub 分支同步；收尾 Bot1 镜像 MR / Bot4 sync PR；可选原生 MR 导出 GitHub PR + 评论同步 |
| Bot 1 | [`bot1/`](bot1/) | GitHub PR → GitCode 镜像 MR + CI；跳过 Bot0 export / Bot4 sync PR；双向 PR↔Issue 关联（含 tombstone） |
| Bot 2 | [`bot2/`](bot2/) | GitCode CI → GitHub PR 评论/`ci-*` 标签；镜像 MR 与 Bot4 PR 评论双向同步；CLA 标签 |
| Bot 3 | [`bot3/`](bot3/) | GitCode Issue / 评论 ↔ GitHub Issue（GitHub App）；持久化 webhook 队列；关闭 Issue 评论映射可按保留期清理 |
| Bot 4 | [`bot4/`](bot4/) | GitCode open PR（CLA yes、非 conflicted）→ GitHub（fork `sync/pr-{n}`）；可选双向 Issue 关联 |
| Bot 5 | [`bot5/`](bot5/) | GitCode Release → GitHub Release（CronJob；与 Bot0 共用 GitHub App） |

### 协作关系（简图）

```
GitHub PR ──Bot1──► GitCode 镜像 MR ──CI──► Bot2 ──► GitHub CI 评论/标签
                │                              ▲
                │                              └── 评论双向（含 Bot4 PR）
GitCode 合入 ──Bot0──► GitHub 分支 + PR 收尾
GitCode Issue ──Bot3──► GitHub Issue（反向可选）
GitCode 原生 open PR ──Bot4──► GitHub sync PR
GitCode Release ──Bot5──► GitHub Release
```

### 共享与状态

- 公共库：[`shared/`](shared/)（`mirror_map`、`gitcode_comments` 评论过滤、`issue_links` tombstone/planner、跨平台链接改写、`state_lock` 等）
- 跨 bot 只读挂载对方 state（链接改写 / 注册表），不是共用业务数据库
- PVC：Bot1 / Bot3 / Bot4 的 prod↔studio **可共用**同一 claim（map 不可重叠）；Bot0 / Bot2 studio 用**独立** PVC；Bot5 无自有 PVC

更完整的技术说明见 [`PIPELINE-TECHNICAL-REPORT.md`](PIPELINE-TECHNICAL-REPORT.md)；能力对照见 [`docs/bot-capabilities.md`](docs/bot-capabilities.md)。

## 部署

各 bot 的 K8s 部署文档：

- [bot0/DEPLOY-UBUNTU-K8S.md](bot0/DEPLOY-UBUNTU-K8S.md)
- [bot1/DEPLOY-UBUNTU-K8S.md](bot1/DEPLOY-UBUNTU-K8S.md)
- [bot2/DEPLOY-UBUNTU-K8S.md](bot2/DEPLOY-UBUNTU-K8S.md)
- [bot3/DEPLOY-UBUNTU-K8S.md](bot3/DEPLOY-UBUNTU-K8S.md)
- [bot4/DEPLOY-UBUNTU-K8S.md](bot4/DEPLOY-UBUNTU-K8S.md)
- [bot5/DEPLOY-UBUNTU-K8S.md](bot5/DEPLOY-UBUNTU-K8S.md)

## Acknowledgments

本仓库 vendored 了 [GitCode-API](GitCode-API/) Python SDK，用于与 GitCode REST API 交互。上游项目：

- **Repository:** [https://github.com/Trenza1ore/GitCode-API](https://github.com/Trenza1ore/GitCode-API)
- **Clone:** `git@github.com:Trenza1ore/GitCode-API.git`

感谢上游维护者的工作。`GitCode-API/` 目录中的代码遵循其原有许可证（见 [GitCode-API/LICENSE](GitCode-API/LICENSE)）。

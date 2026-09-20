# openJiuwen-sync

[English](README_en.md)

GitHub ↔ GitCode 镜像同步流水线：六个 bot 协同完成 PR 镜像、评论/CI 同步、合入后分支对齐、Issue 搬运、GitCode 原生 open PR 搬运，以及 Release 同步。

生产以 webhook 触发为主。若部署环境可访问 GitHub / GitCode 外网，Bot 0 / 1 / 2 / 3 / 4 可跑 `serve`；若只有 Jenkins 能访问外网，则不要部署常驻 Bot 服务，改为 webhook 触发 Jenkins job，再由 Jenkins 执行 `bot*/scripts/jenkins-*.sh`。Bot 5 为 CronJob。prod / studio 可共用或拆分 PVC，通过不重叠的 `BOT_MIRROR_MAP` 隔离仓库。

| Bot | 目录 | 职责 |
|-----|------|------|
| Bot 0 | [`bot0/`](bot0/) | GitCode PR 合入 → GitHub 分支同步；收尾 Bot1 镜像 PR / Bot4 sync PR；**未被 Bot4 搬运过**的已合入原生 PR 可导出为 GitHub PR |
| Bot 1 | [`bot1/`](bot1/) | GitHub PR → GitCode 镜像 PR + CI；跳过 Bot0 export / Bot4 sync PR；双向 PR↔Issue 关联（含 tombstone） |
| Bot 2 | [`bot2/`](bot2/) | 镜像 PR / Bot4 PR 评论双向同步（默认 blacklist）；CI 结果回写 + GitCode→GitHub 全量标签同步（无白名单）；GitCode CLA `no`→`yes`（镜像 PR 与「回合」PR） |
| Bot 3 | [`bot3/`](bot3/) | GitCode 原生 Issue → GitHub（反向可选）；「安全漏洞」及 private issue 不同步 |
| Bot 4 | [`bot4/`](bot4/) | GitCode open PR（`cla/yes`、非 conflicted）→ GitHub fork `sync/pr-{n}`；双向 PR Issue 关联（依赖 Bot3） |
| Bot 5 | [`bot5/`](bot5/) | GitCode Release → GitHub Release（CronJob；与 Bot0 共用 GitHub App） |

更细的能力表见 [`docs/bot-capabilities.md`](docs/bot-capabilities.md)（[English](docs/bot-capabilities_en.md)）。

### 协作关系（简图）

```
GitHub PR ──Bot1──► GitCode 镜像 PR ──CI──► Bot2 ──► GitHub CI 评论/标签
                │                              ▲
                │                              └── 评论双向（镜像 PR + Bot4 PR）
GitCode 合入 ──Bot0──► GitHub 分支 + PR 收尾
GitCode Issue ──Bot3──► GitHub Issue（反向可选）
GitCode 原生 open PR ──Bot4──► GitHub sync PR
GitCode Release ──Bot5──► GitHub Release
```

### 共享与状态

- 公共库：[`shared/`](shared/)（`mirror_map`、`gitcode_comments` 评论过滤、`issue_links` tombstone/planner、跨平台链接改写、`state_lock` 等）
- 跨 bot 只读挂载对方 state（链接改写 / 注册表），不是共用业务数据库
- PVC：Bot1 / Bot3 / Bot4 的 prod↔studio **可共用**同一 claim（map 不可重叠）；Bot0 / Bot2 studio 用**独立** PVC；Bot5 无自有 PVC

端到端说明见 [`docs/PIPELINE-TECHNICAL-REPORT.md`](docs/PIPELINE-TECHNICAL-REPORT.md)。仅 Jenkins 可出网的部署见 [`docs/JENKINS-WEBHOOK-MODE.md`](docs/JENKINS-WEBHOOK-MODE.md)。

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

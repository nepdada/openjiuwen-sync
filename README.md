# openJiuwen-sync

GitHub ↔ GitCode 镜像同步流水线：六个 bot 协同完成 PR 镜像、CI 回写、合入后分支同步、Issue 镜像、GitCode open PR 搬运，以及 Release 同步。

| Bot | 目录 | 职责 |
|-----|------|------|
| Bot 0 | [`bot0/`](bot0/) | GitCode MR 合入 → GitHub 分支同步；镜像 MR / Bot4 PR 收尾；**原生 MR** 可导出 GitHub PR + 评论同步 |
| Bot 1 | [`bot1/`](bot1/) | GitHub PR → GitCode 镜像 MR + CI（跳过 Bot0 export / Bot4 sync PR） |
| Bot 2 | [`bot2/`](bot2/) | GitCode CI 结果 → GitHub PR 评论/标签；镜像 MR / Bot4 PR 评论同步 |
| Bot 3 | [`bot3/`](bot3/) | GitCode Issue / 评论 ↔ GitHub Issue（GitHub App） |
| Bot 4 | [`bot4/`](bot4/) | GitCode open PR（CLA yes、非 conflicted）→ GitHub PR（fork `sync/pr-{n}`） |
| Bot 5 | [`bot5/`](bot5/) | GitCode Release → GitHub Release（CronJob；与 Bot0 共用 GitHub App） |

共享配置与工具见 [`shared/`](shared/)（含 [`shared/gitcode_comments/`](shared/gitcode_comments/)，Bot 0 / Bot 2 评论过滤共用）。更完整的技术说明见 [`PIPELINE-TECHNICAL-REPORT.md`](PIPELINE-TECHNICAL-REPORT.md)；能力对照见 [`docs/bot-capabilities.md`](docs/bot-capabilities.md)。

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

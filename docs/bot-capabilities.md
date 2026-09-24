# Bot 能力表（GitHub → GitCode）

生产由 GitHub webhook 触发 Jenkins，一次性执行对应脚本。GitHub 是唯一事实源。

| Bot | 方向 | Jenkins 事件 | 能力 |
|---|---|---|---|
| Bot0 | GitHub → GitCode | `push`；合并 PR 兜底 | 将 GitHub 分支的精确 SHA 推到 GitCode 同名分支 |
| Bot1 | GitHub → GitCode | `pull_request` | PR 创建、更新、关闭；标题、正文、普通标签、代码和关联 Issue；保留 GitCode CI/CLA 管理标签 |
| Bot2 | GitHub → GitCode | PR 评论与 Review 事件 | PR 评论、Review 评论、Review submitted、编辑、删除、resolve/unresolve |
| Bot3 | GitHub → GitCode | `issues`、普通 Issue `issue_comment` | Issue 创建、编辑、关闭、重开；评论、标签、类型和优先级 |
| Bot4 | 不启用 | — | 旧 GitCode → GitHub PR 路径，仅保留迁移兼容代码 |
| Bot5 | 不启用 | — | 旧 GitCode → GitHub Release 路径，仅保留迁移兼容代码 |

单向保护：`BOT2_ENABLE_GITCODE_TO_GITHUB_SYNC=false`、`BOT3_ENABLE_GITCODE_TO_GITHUB_SYNC=false`，且生产不配置 GitCode webhook。

部署见 [JENKINS-WEBHOOK-MODE.md](JENKINS-WEBHOOK-MODE.md)。

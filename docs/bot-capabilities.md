# Bot 能力一览

五个 Bot 分工协作，完成 GitHub 与 GitCode 之间的 PR / CI / Issue / Release 同步。


| Bot       | 同步方向                        | 何时工作                                               | 能做什么                                                                                                                                                                                                                                                                                    |
| --------- | --------------------------- | -------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Bot 0** | GitCode → GitHub            | GitCode 上的 PR **合入之后**，由 webhook 触发 | • 把 GitCode 已合入的代码同步到 GitHub 对应分支 • 对由 Bot 1 镜像过去的 GitHub PR：留言说明已合入、打「已合并」标签，并在 GitHub 上把该 PR 标记为合并 • 对 GitCode 上**已合入**的原生 PR（非镜像）：可在 GitHub 侧自动建 PR、合入，并把评论同步到 GitHub                                                                                                                     |
| **Bot 1** | GitHub → GitCode            | GitHub 上有新的 / 更新的 PR，或 PR 关闭时，由 webhook 触发；若当时条件未就绪（如 CLA、检查状态），会在后台自动重试 | • 把符合条件的 GitHub PR 镜像到 GitCode，生成镜像 PR，供代码门禁 CI 运行 • 条件包括：PR 可合并、CLA 已通过、检查状态通过等 • 在 GitHub 上标记「CI 进行中」、冲突状态等 • CLA 未通过时，可留言引导作者签署 • 若 GitHub PR 已关联 Issue，会按 Bot3 映射把对应 GitCode Issue 挂到镜像 MR（API 或 `Fixes #`；映射未就绪则延后重试） • GitHub 原生 PR 关闭时，清理对应的 GitCode 镜像 PR 和临时分支                                                                                                                              |
| **Bot 2** | 以 GitCode → GitHub 为主；评论可双向 | 以 GitCode / GitHub 的 webhook 即时处理为主；同时默认每 15 分钟定时扫描镜像 PR，作为 webhook 的兜底 | • 读取镜像 PR 上的 CI 结果，回写到对应 GitHub PR（评论 + CI 成功/失败标签） • 若 GitHub PR 已有新提交导致结果过期，留言说明、不改掉「CI 进行中」状态 • 把镜像 PR 上的讨论评论同步到 GitHub（含普通评论与代码行评论） • 处理 GitCode 侧 CLA 相关标签（no 改成 yes） • 镜像 PR 合入或对应 GitHub PR 关闭后，清理 GitCode 上的临时镜像 PR / 分支 • GitHub 与 GitCode 之间的评论双向同步（新建、编辑、删除、Review、讨论已解决状态等） |
| **Bot 3** | GitCode → GitHub            | GitCode 上 Issue 或 Issue 评论有变动时（webhook）            | • 在 GitHub 上创建 / 更新 / 关闭 / 重开对应 Issue • 同步 Issue 评论的新建与更新 • 同步标签、优先级、Issue 类型                                                                                                                                                                                                           |
| **Bot 5** | GitCode → GitHub            | K8s CronJob（默认每 2 小时）；上一轮未结束时跳过（`Forbid`） | • 把 GitCode Release（标题、描述、附件）同步到 GitHub 镜像仓（`BOT_MIRROR_MAP`） • 与 Bot0 共用 GitHub App（`bot0-github-app`） • 校验 tag SHA；缺 commit 则暂停该仓 • 默认跳过 GitCode 自动源码包；失败可告警 |



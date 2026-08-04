# Bot 能力一览

六个 Bot 分工协作，完成 GitHub 与 GitCode 之间的 PR / CI / Issue / Release 同步。


| Bot       | 同步方向                        | 何时工作                                               | 能做什么                                                                                                                                                                                                                                                                                    |
| --------- | --------------------------- | -------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Bot 0** | GitCode → GitHub            | GitCode MR **合入之后**：webhook 为主，也可用 `poll` 扫已合入 MR | • 把 GitCode 已合入代码同步到 GitHub 同名目标分支 • 对 Bot 1 镜像 MR：可留言、打 `merged` 标签，并按配置合并/关闭对应 GitHub PR • 对 GitCode **原生**已合入 MR（可选）：导出为 GitHub PR 并合入；可选后台把该 MR 评论同步到 GitHub（镜像 MR 评论仍归 Bot 2） |
| **Bot 1** | GitHub → GitCode            | 生产默认 **`serve`**（webhook + 后台 poller）；条件未就绪时 pending 重试 | • 把符合条件的 GitHub PR 镜像到 GitCode，生成镜像 MR 供 CI • 条件包括可合并、CLA、检查状态等；可打「CI 进行中」、冲突等标签；CLA 未过可留言引导 • 双向 PR↔Issue 关联（Bot3 映射 + tombstone；映射未就绪则延后） • GitHub PR 关闭时清理对应 GitCode 镜像 MR / 临时分支 |
| **Bot 2** | 以 GitCode → GitHub 为主；评论可双向 | 生产默认 **`serve`**（GitCode/GitHub webhook + reconcile） | • 读镜像 MR 上的 CI 结果评论，回写到 GitHub PR（评论 + `ci-*` 标签）；head 已过期则只留言、不改掉 `ci-running` • 镜像 MR / Bot4 PR 讨论与 GitHub 双向同步（新建、编辑、删除、Review 等） • 处理 GitCode 侧 CLA 相关标签 • 回写成功后可清理镜像 MR / 分支 |
| **Bot 3** | 默认 GitCode → GitHub；反向可选 | GitCode Issue / 评论 webhook；启用反向时再听 GitHub Issue webhook | • 正向：在 GitHub 创建/更新/关闭/重开对应 Issue，同步评论与标签、优先级、Issue 类型 • 反向（`BOT3_ENABLE_REVERSE_STATE_SYNC`，默认关）：GitHub → GitCode 的 Issue 状态同步 • 持久化 webhook 队列；关闭 Issue 的评论映射可按保留期 prune |
| **Bot 4** | GitCode → GitHub            | GitCode 原生 PR 打开/更新/关闭（webhook）；Issue 关联由后台 poller 兜底 | • 符合条件（open、CLA yes、无冲突）的原生 PR：推 fork 分支并在 GitHub 建/更新 PR，打 `sync-managed` • 未合入关闭：关 GitHub PR、删 fork 分支、清映射；合入后只清自己的映射（GitHub 合入清理归 Bot 0） • 可选双向同步 PR↔MR 的 Issue 关联（依赖 Bot3）；同步描述时改写 Issue / PR 链接 |
| **Bot 5** | GitCode → GitHub            | K8s CronJob（默认每 2 小时）；上一轮未结束则跳过（`Forbid`） | • 把 GitCode Release（标题、描述、附件）同步到 GitHub 镜像仓（仅 `BOT_MIRROR_MAP`） • 与 Bot0 共用 GitHub App（`bot0-github-app`） • 校验 tag SHA；缺 commit 则暂停该仓 • 默认跳过 GitCode 自动源码包；失败可告警 |

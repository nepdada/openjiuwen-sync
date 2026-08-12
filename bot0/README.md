# Bot 0 — GitCode Merge → GitHub 代码同步

监听 GitCode **Merge Request / Pull Request merged** 事件（webhook 或 poll），将 GitCode **target branch** 同步到 GitHub 同名分支，并按 MR 类型做 GitHub 侧收尾。

同一 webhook URL 也可接收 **Push Hook**：仅同步**非默认分支**的 **create/delete**（`before`/`after` 一方为全 0）；普通 commit push 立即 `ignored`，不入队。

## 职责边界

| Bot | 方向 | 职责 |
|-----|------|------|
| **Bot 0** | GitCode → GitHub | MR 合入后同步目标分支；非默认分支建/删同步；镜像 MR 收尾；**原生 GitCode MR** 可导出为 GitHub PR + 后台评论同步 |
| **Bot 1** | GitHub → GitCode | PR 镜像 + CI MR |
| **Bot 2** | GitCode → GitHub | 镜像 MR 的 CI 结果回写；镜像 MR 评论同步（与 Bot0 共用黑白名单规则） |

Bot 0 **不**处理 GitHub→GitCode、CodeArts CI 触发。  
**镜像 MR 的评论**由 Bot 2 搬运；**原生 GitCode MR 的评论**由 Bot 0 后台 worker 搬运（可选）。

## 目录结构

```
bot0/
├── README.md
├── DEPLOY-UBUNTU-K8S.md      # 生产 K8s 部署（含 studio 变体说明）
├── Dockerfile
├── bot0.env.example
├── deploy/
│   ├── bot0-deploy.yaml
│   ├── bot0-deploy-studio.yaml
│   └── nipio/
├── bot0_gitcode_sync/
│   ├── handler.py            # 主流程编排
│   ├── native_pr_exporter.py # 原生 MR → GitHub PR 导出
│   ├── comment_sync/         # 后台评论同步 worker
│   ├── repo_queue.py         # 同 GitCode 仓串行队列
│   └── ...
└── tests/
```

依赖仓库根目录的 `shared/`（含 `shared/gitcode_comments/`）、`GitCode-API/`。

**生产部署**见 **[DEPLOY-UBUNTU-K8S.md](./DEPLOY-UBUNTU-K8S.md)**。

## 运行

```bash
cd bot0
pip install -e ../GitCode-API -e .
python -m bot0_gitcode_sync serve          # webhook（生产默认）
python -m bot0_gitcode_sync poll            # 无 webhook 时轮询已合入 MR
python -m bot0_gitcode_sync handle tests/fixtures/merge_request_merged.json
```

启动日志会打印关键配置，例如：

`export_gitcode_native_pr=… delete_exported_branch_after_merge=… comment_sync_enabled=… comment_sync_transport_filters=…`

## 两条合入路径

### A. Bot 1 镜像 MR（描述含 `bot1-mirror-meta`）

1. 解析 metadata → 得到 `github_repo` / `github_pr`
2. 若 `BOT0_MERGE_GITHUB_PR=true`：在 push 前 Merge 对应 GitHub PR（先 `merge`，失败再按 `BOT0_GITHUB_PR_MERGE_METHOD` 回退）
3. `git fetch gitcode <target>` → `reset --hard` → `git push github <target>`（默认 force）
4. push 后：评论 + `merged` 标签；Close 模式且 PR 仍 open 则 Close  
5. **不做** Bot0 评论同步（由 Bot 2 负责）

### B. GitCode 原生 MR（无 Bot1 metadata，`BOT0_EXPORT_GITCODE_NATIVE_PR=true`）

1. 从 GitCode 拉 MR 详情，向 **GitHub fork 仓** push export 分支（默认 **MR head**，head 已在 base 里时 fallback **merge commit**）
2. 在 upstream 创建 PR（使用 GitCode MR 原标题），打 `check-successful` 标签
3. 调用 GitHub API merge 该导出 PR（`BOT0_NATIVE_PR_MERGE_METHOD`，默认 `merge`）
4. 可选：删除 fork 上的 export 分支（`BOT0_DELETE_EXPORTED_BRANCH_AFTER_MERGE`，需 `GITHUB_FORK_TOKEN` 对个人 fork 有写权限）
5. 同上 code sync（GitCode `develop` → GitHub `develop`）
6. 评论 + `merged` 标签；若 `BOT0_COMMENT_SYNC_ENABLED=true`，入队后台评论同步任务

原生导出失败默认 **不阻塞** code sync（`BOT0_EXPORT_NATIVE_PR_NON_FATAL=true`）。

## 并发与幂等

- **幂等键**：`gitcode_repo:mr_id:merge_commit_sha`
- **同 GitCode 仓串行**：`repo_queue.py` 保证同一 `owner/repo` 的 merge 事件顺序处理，避免 git workdir 竞态；不同仓可并行
- **状态**：`BOT0_DATA_DIR` 下 `bot0-state.json` + `git-sync/` 缓存

## GitCode 合入方式（squash / merge）

**当前 Bot0 不区分** GitCode 上是 squash merge 还是普通 merge commit：

- `MergeEvent` 只解析 `merge_commit_sha`、`target_branch` 等，**不读取** `squash` / `merge_method`
- 原生导出默认推 **MR head**，使 GitHub PR Commits 与 GitCode MR Commits 页一致；仅在开不出 PR 时再推 merge commit

若需区分，可在合入后调 GitCode `pulls.get`，响应里有 `squash: bool`（见 GitCode-API `PullRequest` 模型）。Webhook `object_attributes` 在部分版本也可能带 `squash` 字段，但 Bot0 **尚未解析**；需要时可抓一条原始 webhook JSON 确认字段名后再扩展。

> 设计假设：GitCode 侧对需要完整历史的仓使用 **merge commit**；squash 合入会丢失分支拓扑，与「导出 PR 保留 review 记录」的目标不完全一致。

## 配置摘要

| 变量 | 说明 | 默认 |
|------|------|------|
| `BOT_MIRROR_MAP` | 与 Bot1 相同；可写 `github@fork:gitcode` 指定 fork 仓 | — |
| `GITHUB_FORK_TOKEN_FILE` | fork 仓 push/删分支（个人 fork 常用） | 回退 `GITHUB_TOKEN` |
| `BOT0_FORCE_PUSH` | GitHub 强制对齐 GitCode | `true` |
| `BOT0_MERGE_GITHUB_PR` | 镜像 MR：push 前 Merge GitHub PR | `false` |
| `BOT0_GITHUB_PR_MERGE_METHOD` | 镜像 MR merge API 回退：`squash`/`rebase` | `merge` |
| `BOT0_EXPORT_GITCODE_NATIVE_PR` | 启用原生 MR 导出 | `false` |
| `BOT0_NATIVE_PR_MERGE_METHOD` | 导出 PR 的 GitHub merge 方式 | `merge` |
| `BOT0_DELETE_EXPORTED_BRANCH_AFTER_MERGE` | 合入后删 fork export 分支 | `true` |
| `BOT0_EXPORT_NATIVE_PR_NON_FATAL` | 导出失败仍 code sync | `true` |
| `BOT0_COMMENT_SYNC_ENABLED` | 原生 MR 后台评论同步 | `false` |
| `BOT0_COMMENT_SYNC_MODE` | 与 Bot2 相同：`blacklist`/`whitelist` | 同 `BOT2_…` 或 blacklist |
| `BOT0_COMMENT_SYNC_TRANSPORT_FILTERS` | Bot0 额外过滤（issue 评论/系统消息/bot 作者） | `true` |
| `BOT0_DATA_DIR` | 状态与 git 工作目录 | `/data/bot0` |
| `BOT0_LISTEN_PORT` | Webhook 端口（studio 常用 8083） | `8082` |

完整列表见 `bot0.env.example`。

### 评论同步过滤（与 Bot2 共享）

规则定义在 `shared/gitcode_comments/rules.py`（`DENYLIST_SNIPPETS` 等）。  
Bot0 worker 先走共享黑白名单，再可选应用 Bot0 **transport** 过滤（`BOT0_COMMENT_SYNC_TRANSPORT_FILTERS=false` 时仅用 Bot2 规则）。

### env 文件注意

- 布尔值请单独一行，**不要**写 `true # 注释`（会被当成 false）
- K8s 注入的环境变量优先于 env 文件（`load_env_file_into_os` 不覆盖已有变量）

## Webhook

- 路径：`POST /webhook` 或 `POST /gitcode/webhook`
- 校验：`X-Gitcode-Token` = `GITCODE_WEBHOOK_SECRET`

## Docker

```bash
# 构建上下文为仓库根目录
docker build -f bot0/Dockerfile -t bot0-gitcode-sync:latest .
```

## 测试

```bash
cd bot0
PYTHONPATH=.. pytest -q
```

# Bot 0 — GitCode 合入 → GitHub 分支同步

> 当前生产模式已切换为 GitHub → GitCode 单向 Jenkins 同步。生产仅使用 `scripts/jenkins-run-github-merge-sync.sh`；下文 GitCode → GitHub 服务说明属于迁移期兼容能力，不再部署。

生产默认 **`serve`**：只听 GitCode **PR 合入 webhook**，不轮询已合入 PR。把 GitCode **target branch** 同步到 GitHub 同名分支，并按 PR 类型做 GitHub 侧收尾。

如果只有 Jenkins 节点能访问 GitHub / GitCode 外网，不要在普通内网服务器部署 Bot0 服务；改由 Jenkins webhook job 执行 `scripts/jenkins-run-gitcode-merge-sync.sh`。

同一 webhook URL 也可接收 **Push Hook**：仅同步**非默认分支**的 **create/delete**（`before`/`after` 一方为全 0）；普通 commit push 立即 `ignored`，不入队。

能力对照见 [`docs/bot-capabilities.md`](../docs/bot-capabilities.md)。

## 职责边界

| Bot | 方向 | 职责 |
|-----|------|------|
| **Bot 0** | GitCode → GitHub | 合入后同步目标分支；非默认分支建/删同步；Bot1 / Bot4 对应 GitHub PR 收尾；**未被 Bot 4 搬运过**的已合入原生 PR 可导出为 GitHub PR |
| **Bot 1** | GitHub → GitCode | 镜像 PR + CI |
| **Bot 2** | GitCode ↔ GitHub | 评论双向同步 + CI 回写（镜像 PR / Bot4 PR） |

Bot 0 **不**处理 GitHub→GitCode、CodeArts CI 触发。  
**镜像 PR / Bot4 PR 的评论**由 Bot 2 搬运；**Bot 0 原生导出 PR 的评论**由 Bot 0 后台 worker 搬运（可选）。

## 三条合入路径

### A. Bot 1 镜像 PR（描述含 `bot1-mirror-meta`）

1. 解析 metadata → `github_repo` / `github_pr`
2. 若 `BOT0_MERGE_GITHUB_PR=true`：在 push 前 Merge 对应 GitHub PR（先 `merge`，失败再按 `BOT0_GITHUB_PR_MERGE_METHOD` 回退）
3. `git fetch gitcode <target>` → `reset --hard` → `git push github <target>`（默认 force）
4. push 后：评论 + `merged` 标签；Close 模式且 PR 仍 open 则 Close
5. **不做** Bot0 评论同步（由 Bot 2 负责）

### B. Bot 4 已搬运的原生 PR（描述含 `bot4-pr-sync-meta`）

合入对应 GitHub `sync/pr-*` PR，清理 fork 分支；**不再**走原生导出。评论仍归 Bot 2。

### C. 未被 Bot 4 搬运过的已合入原生 PR（无 Bot1 / Bot4 meta，`BOT0_EXPORT_GITCODE_NATIVE_PR=true`）

1. 向 **GitHub fork 仓** push export 分支（默认 **PR head**，head 已在 base 里时 fallback **merge commit**）
2. 在 upstream 创建 PR（使用 GitCode PR 原标题），打 `check-successful` 标签
3. 调用 GitHub API merge 该导出 PR（`BOT0_NATIVE_PR_MERGE_METHOD`，默认 `merge`）
4. 可选：删除 fork 上的 export 分支（`BOT0_DELETE_EXPORTED_BRANCH_AFTER_MERGE`）
5. 同上 code sync
6. 评论 + `merged` 标签；若 `BOT0_COMMENT_SYNC_ENABLED=true`，入队后台评论同步

原生导出失败默认 **不阻塞** code sync（`BOT0_EXPORT_NATIVE_PR_NON_FATAL=true`）。

## 运行

```bash
cd bot0
pip install -e ../GitCode-API -e .
python -m bot0_gitcode_sync serve          # webhook（生产默认）
scripts/jenkins-run-gitcode-merge-sync.sh  # Jenkins 直跑
python -m bot0_gitcode_sync poll            # 无 webhook 时的后备，生产不用
python -m bot0_gitcode_sync handle tests/fixtures/merge_request_merged.json
```

**生产部署**见 **[DEPLOY-UBUNTU-K8S.md](./DEPLOY-UBUNTU-K8S.md)**。依赖仓库根目录的 `shared/`、`GitCode-API/`。

## 并发与幂等

- **幂等键**：`gitcode_repo:mr_id:merge_commit_sha`（实现字段名仍是 `mr_id`）
- **同 GitCode 仓串行**：`repo_queue.py`；不同仓可并行
- **状态**：`BOT0_DATA_DIR` 下 `bot0-state.json` + `git-sync/` 缓存

Bot 0 **不区分** GitCode 上是 squash 还是 merge commit：只使用 webhook 已给出的 SHA。原生导出默认推 **PR head**，使 GitHub Commits 页与 GitCode 一致。

## 配置摘要

| 变量 | 说明 | 默认 |
|------|------|------|
| `BOT_MIRROR_MAP` | 与其它 bot 相同；可写 `github@fork:gitcode` 指定 fork 仓 | — |
| `BOT0_FORCE_PUSH` | GitHub 强制对齐 GitCode | `true` |
| `BOT0_MERGE_GITHUB_PR` | 镜像 PR：push 前 Merge GitHub PR | `false` |
| `BOT0_GITHUB_PR_MERGE_METHOD` | 镜像 PR merge API 回退 | `merge` |
| `BOT0_EXPORT_GITCODE_NATIVE_PR` | 启用「未被 Bot4 搬运」的原生 PR 导出 | `false` |
| `BOT0_COMMENT_SYNC_ENABLED` | 原生导出 PR 后台评论同步 | `false` |
| `BOT0_COMMENT_SYNC_MODE` | 与 Bot2 相同：`blacklist` / `whitelist` | `blacklist` |
| `BOT0_DATA_DIR` | 状态与 git 工作目录 | `/data/bot0` |
| `BOT0_LISTEN_PORT` | Webhook 端口（studio 常用 8083） | `8082` |

完整列表见 `bot0.env.example`。评论过滤规则在 `shared/gitcode_comments/rules.py`。

## Webhook / Docker / 测试

- 路径：`POST /webhook` 或 `POST /gitcode/webhook`
- 校验：`X-Gitcode-Token` = `GITCODE_WEBHOOK_SECRET`

```bash
docker build -f bot0/Dockerfile -t bot0-gitcode-sync:latest .
cd bot0 && PYTHONPATH=.. pytest -q
```

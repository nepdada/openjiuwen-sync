# Bot 2 — PR 评论同步 + CI 回写

> 当前生产只启用 GitHub → GitCode PR 评论/Review，并由 Jenkins 单次脚本触发。`BOT2_ENABLE_GITCODE_TO_GITHUB_SYNC=false` 时不会把 GitCode 评论、CI 或标签写回 GitHub；下文双向/CI 回写说明仅用于迁移兼容。

生产默认 **`serve`**：GitCode / GitHub **webhook 为主**，后台 **reconcile 定时扫描兜底**（`BOT2_RECONCILE_INTERVAL_SECONDS`，默认 900s；启动后先等一个 interval 再扫）。独立的 `poll` 命令是无 webhook 时的后备，生产不用。

如果只有 Jenkins 节点能访问 GitHub / GitCode 外网，不要在普通内网服务器部署 Bot2 服务；改由 Jenkins webhook job 执行 `scripts/jenkins-run-ci-writeback.sh`，脚本会调用 `python -m bot2_ci_writeback handle <payload>`，没有 payload 时回退到 `once`。

对 **Bot 1 镜像 PR** 和 **Bot 4 搬运的 PR** 做评论双向同步，并把 GitCode 上的 CI 结果回写到 GitHub。
GitHub PR 评论 / review 评论走 Bot2；GitHub Issue 评论走 Bot3。

能力对照见 [`docs/bot-capabilities.md`](../docs/bot-capabilities.md)。  
**生产部署**见 **[DEPLOY-UBUNTU-K8S.md](./DEPLOY-UBUNTU-K8S.md)**。

## 评论同步（主路径）

生产默认 **`BOT2_COMMENT_SYNC_MODE=blacklist`（denylist）**：不在黑名单里的评论都会同步（普通讨论、CI 结果正文等）。黑名单过滤欢迎语、CLA 引导、元数据、纯斜杠命令、Bot 2 自己的同步标记等（`shared/gitcode_comments/rules.py`）。

`BOT2_ENABLE_GITHUB_COMMENT_SYNC=true`（生产常开）时双向：**新建 / 编辑 / 删除 / Review**（含 resolve）。反向会跳过 bot 账号；裸 `ci-pipeline` / `ci-pipeline-enterprise` 可用 `CI_PIPELINE_TOKEN`。

遗留的 `whitelist` 模式仍只放行 CI 类评论。

调试：`python -m bot2_ci_writeback probe-comments`（需指定 GitHub PR 与 GitCode PR）。

Bot 0 **仅**为「未被 Bot4 搬运」的原生导出 PR 做评论同步；镜像 PR / Bot4 PR 归本 bot。

## CI 回写

从 GitCode PR 评论区识别 `check.py` 写出的 CI 结果，回写到对应 GitHub PR（**始终带 mirror `head_sha`**）：

- head 仍新鲜：评论 + 同步标签，去掉 `ci-running`
- head 已过期：只留言，**不改** `ci-running`

## 标签同步（无白名单）

GitCode PR 上的**全部标签**会按集合对齐到 GitHub PR（不再只限 `ci-pipeline-*`）：

- GitCode 有、GitHub 没有 → 加到 GitHub
- GitCode 删掉、GitHub 还有 → 从 GitHub 移除
- **例外：`mindspore-cla/no`、`mindspore-cla/yes` 不同步**（CLA 门控状态仅存在于 GitCode 侧）
- CI 状态标签保持互斥：终态只保留解析出的那一个（terminal 优先于 running）
- 集合未变化时跳过，不产生 API 调用

GitHub 上手工改 `ci-*` **不会**回写到 GitCode。识别规则见 `bot2_ci_writeback/scanner/ci_comment.py`。

元数据优先解析 PR 正文里的 `bot1-mirror-meta` / `bot4-pr-sync-meta`；也会**只读** Bot 1 / Bot 4 状态文件做注册表与反查（「Bot 2 从不读 Bot 1 状态」已过时）。

## GitCode CLA 标签

不是给所有镜像 PR 一律打 `cla/yes`。仅当已有 `openJiuwen-cla/no` 时，换成 `openJiuwen-cla/yes`，且只针对：

- **Bot 1 镜像 PR**（正文有 `bot1-mirror-meta`）
- 标题含 **「回合」** 的 PR（翻成 yes 后 Bot 4 才能搬）

## 运行

| 场景 | 命令 |
|------|------|
| **生产 / studio K8s** | 镜像 `CMD serve`（webhook + reconcile），见 [DEPLOY-UBUNTU-K8S.md](./DEPLOY-UBUNTU-K8S.md) |
| **本地** | `python -m bot2_ci_writeback serve`（推荐）；`poll` 仅无 webhook 时 |
| **单次** | `python -m bot2_ci_writeback once`；`--gitcode-pr 42` 指定 PR |

```bash
cd /path/to/github-gitcode-pr
pip install -e GitCode-API -e "bot2[dev]"
export PYTHONPATH=/path/to/github-gitcode-pr
cp bot2/.env.example bot2/.env
python -m bot2_ci_writeback serve
```

## 配置摘要

| 变量 | 说明 | 默认 |
|------|------|------|
| `BOT_MIRROR_MAP` | 镜像映射 | 必填 |
| `BOT2_DATA_DIR` | 状态（去重 + pending） | `data/bot2` |
| `BOT2_COMMENT_SYNC_MODE` | `blacklist` / `whitelist` | `blacklist` |
| `BOT2_ENABLE_GITHUB_COMMENT_SYNC` | 双向评论 | 代码默认 `false`；生产 env 为 `true` |
| `BOT2_ENABLE_CHECK_RUN` | GitHub Check Run | `false` |
| `BOT2_RECONCILE_INTERVAL_SECONDS` | 全量 reconcile 间隔 | 见 env.example |
| `BOT1_STATE_FILE` / `BOT4_STATE_FILE` | 只读注册表 | Deployment 已挂载 |

完整列表见 `bot2.env.example`。studio 用独立 PVC（`bot2-studio-data`）。

## 测试

```bash
cd bot2
PYTHONPATH=.. pytest -q
```

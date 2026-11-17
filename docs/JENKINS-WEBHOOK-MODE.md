# Jenkins 单向同步模式

生产链路固定为：

```text
GitHub webhook → Jenkins Job → scripts/jenkins-run-github-sync.sh → GitCode
```

GitHub 是唯一事实源。不要再把 GitCode webhook 配置到 Jenkins，也不要在生产启动 Bot0/1/2/3 的 `serve` / `poll`。

## 1. Jenkins Job

Job checkout 本仓库后执行：

```bash
set -Eeuo pipefail

python -m pip install -e GitCode-API -e bot0 -e bot1 -e bot2 -e bot3

export OPENJIUWEN_SYNC_DATA_ROOT="$JENKINS_HOME/openjiuwen-sync-data"
export BOT_MIRROR_MAP="github_org/repo:gitcode_org/repo"
export ENV_FILE="$WORKSPACE/jenkins-sync.env"

bash scripts/jenkins-run-github-sync.sh
```

Webhook 插件需要把原始 JSON 请求体放入以下任一变量：

- `WEBHOOK_PAYLOAD_FILE`
- `WEBHOOK_PAYLOAD`
- `GITHUB_EVENT_PATH`
- `payload`

事件名通过 `GITHUB_EVENT_NAME` 传入最佳；也兼容 `GITHUB_EVENT`、`X_GITHUB_EVENT`、`HTTP_X_GITHUB_EVENT`。常见 payload 可在缺少事件名时自动识别。

## 2. GitHub webhook 事件

Webhook 至少订阅：

- Pushes
- Pull requests
- Issues
- Issue comments
- Pull request review comments
- Pull request reviews
- Pull request review threads

路由规则：

| 事件 | 脚本 | 行为 |
|---|---|---|
| `push` | `bot0/scripts/jenkins-run-github-merge-sync.sh` | 同步 `refs/heads/*`；忽略 tag 和删除事件 |
| `pull_request` | `bot1/scripts/jenkins-run-pr-mirror.sh` | 处理 opened/synchronize/reopened/edited/labeled/unlabeled/closed |
| PR `issue_comment`、Review 相关事件 | `bot2/scripts/jenkins-run-ci-writeback.sh` | 评论/Review 创建、编辑、删除及 resolve 状态同步到 GitCode |
| `issues`、普通 Issue `issue_comment` | `bot3/scripts/jenkins-run-issue-sync.sh` | Issue、评论、标签、类型、优先级和关闭/重开同步到 GitCode |

合入 PR 通常还会产生 `push` 事件。总入口也会在 `pull_request.closed + merged=true` 时执行一次分支同步作为兜底，操作是幂等的。

`pull_request.closed + merged=true` 时执行顺序是 **Bot0 分支同步 → Bot1 镜像清理**。GitCode 在目标分支收到包含镜像 MR 全部提交的 push 后会自动把该 MR 标为「已合入」，所以必须先同步分支；Bot1 随后轮询确认镜像 MR 已是 merged（`BOT1_MERGED_VERIFY_TIMEOUT_SECONDS`，默认 30 秒），只关闭没有变成 merged 的 MR 并输出 WARNING。Bot0 失败不会跳过 Bot1，但构建最终以 Bot0 的退出码失败。squash / rebase 合入不会被自动标记，镜像 MR 仍显示 closed。

## 3. 单向保护

Jenkins 子脚本会强制设置：

```bash
BOT2_ENABLE_GITHUB_COMMENT_SYNC=true
BOT2_ENABLE_GITCODE_TO_GITHUB_SYNC=false
BOT3_ENABLE_REVERSE_STATE_SYNC=true
BOT3_ENABLE_GITCODE_TO_GITHUB_SYNC=false
```

Bot2/Bot3 的命令行入口在旧方向关闭时也会跳过 GitCode 来源事件。`bot4` 和 `bot5` 不属于新的生产链路，不应配置 Job。

## 4. 凭据

推荐通过 Jenkins Credentials 注入文件变量：

```bash
GITHUB_TOKEN_FILE=/path/to/github-token
GITCODE_TOKEN_FILE=/path/to/gitcode-token
```

也可使用 `GITHUB_TOKEN`、`GITCODE_ACCESS_TOKEN` / `GITCODE_TOKEN`。Bot1 如果把临时 PR 分支推到独立 GitCode 仓库，还需 `GITCODE_BRANCH_TOKEN`。

仅执行 GitHub → GitCode Issue 同步时不需要 GitHub App 私钥；GitHub API 读取可使用 PAT。请勿把 token 或私钥提交到仓库。

## 5. 仓库映射

```bash
export BOT_MIRROR_MAP="github_org/repo:gitcode_org/repo"
```

多仓用空格分隔：

```bash
export BOT_MIRROR_MAP="gh/a:gc/a gh/b:gc/b"
```

Bot1 使用独立分支仓时：

```bash
export BOT_MIRROR_MAP="gh/a:gc/a@gc/bot1-branches-a"
```

## 6. 持久状态与并发

所有 Job 必须共享同一个持久根目录：

```text
$OPENJIUWEN_SYNC_DATA_ROOT/bot0/bot0-state.json
$OPENJIUWEN_SYNC_DATA_ROOT/bot1/bot1-state.json
$OPENJIUWEN_SYNC_DATA_ROOT/bot2/bot2-state.json
$OPENJIUWEN_SYNC_DATA_ROOT/bot3/bot3-issue-state.json
```

Bot2 读取 Bot1 的 PR 映射，Bot1 读取 Bot3 的 Issue 映射。不要把状态仅放在可能被清理的 workspace 中。

同一仓库建议在 Jenkins 启用 `disableConcurrentBuilds()`。如果必须并发，至少保证同一 PR/Issue 的事件按顺序执行，否则编辑/删除事件可能先于创建事件。

## 7. 分脚本调试

可以绕过总入口单独重放 GitHub webhook：

```bash
GITHUB_EVENT_NAME=pull_request \
WEBHOOK_PAYLOAD_FILE=/tmp/pull_request.json \
bash bot1/scripts/jenkins-run-pr-mirror.sh

GITHUB_EVENT_NAME=issue_comment \
WEBHOOK_PAYLOAD_FILE=/tmp/pr_comment.json \
bash bot2/scripts/jenkins-run-ci-writeback.sh

GITHUB_EVENT_NAME=issues \
WEBHOOK_PAYLOAD_FILE=/tmp/issues.json \
bash bot3/scripts/jenkins-run-issue-sync.sh
```

脚本返回非零时让 Jenkins 构建失败，不要吞掉退出码；GitHub webhook 可由 Jenkins 插件或人工重放。

## 8. 悬挂镜像 MR 兜底清理

webhook 丢失（如 `pull_request.closed` 未送达或事件名推断失败）会留下"GitHub PR 已合入/关闭，但 GitCode 镜像 MR 仍 open"的悬挂镜像，与刚同步的 base 分支显示冲突。可用 Bot1 的清理扫描兜底（可手动或定时触发），必须与同步 Job 使用相同的环境（`OPENJIUWEN_SYNC_DATA_ROOT`、`ENV_FILE`/`BOT_MIRROR_MAP`、token）：

```bash
bash bot1/scripts/jenkins-run-cleanup-sweep.sh --dry-run                  # 预览所有映射仓
bash bot1/scripts/jenkins-run-cleanup-sweep.sh --github-repo gh_org/repo  # 执行清理
```

扫描 Bot1 状态中的 active 记录，对 GitHub 端已关闭的 PR 重放标准 `closed` 清理（关镜像 MR + 删镜像分支），幂等。若 state 记录已丢失（如状态目录被重建），加 `--scan-mirrors` 直接翻页扫描 GitCode 上带 bot1 元数据的 open 镜像 MR 并反查 GitHub 状态清理：

```bash
bash bot1/scripts/jenkins-run-cleanup-sweep.sh --scan-mirrors --dry-run
```

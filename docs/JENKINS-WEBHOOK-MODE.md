# Jenkins Webhook Mode

当只有 Jenkins 节点能访问 GitHub / GitCode 外网时，不要把 Bot 服务部署到无法出网的服务器上。Webhook 入口和实际同步动作都应在 Jenkins 执行：

```text
GitHub / GitCode webhook -> Jenkins job -> repo scripts -> python -m botX ...
```

## Bot1：GitHub PR -> GitCode 镜像 PR

Jenkins job 中 checkout 本仓库后执行：

```bash
python -m pip install -e GitCode-API -e bot1
bot1/scripts/jenkins-run-pr-mirror.sh
```

脚本会自动使用 `$WORKSPACE/bot1/bot1.env`（如果存在），并自动创建默认数据目录 `$WORKSPACE/.openjiuwen-sync-data/bot1`。如果 Jenkins workspace 会被清理，建议显式指定一个 Jenkins 节点上的持久目录：

```bash
export OPENJIUWEN_SYNC_DATA_ROOT="$JENKINS_HOME/openjiuwen-sync-data"
bot1/scripts/jenkins-run-pr-mirror.sh
```

推荐让 Jenkins webhook 插件把原始请求体传给 `WEBHOOK_PAYLOAD` 或保存成文件并设置 `WEBHOOK_PAYLOAD_FILE`。脚本也兼容常见变量：

- `GITHUB_EVENT_PATH`
- `payload`
- `GITHUB_REPO` + `GITHUB_PR`
- `CHANGE_ID`

还需要配置 GitCode 目标仓库，任选一种：

```bash
export BOT_MIRROR_MAP="rainyhorse/openJiuwen:gitcode_owner/gitcode_repo"
```

或者在已有 `GITHUB_REPO=rainyhorse/openJiuwen` 时只配置：

```bash
export GITCODE_REPO="gitcode_owner/gitcode_repo"
```

第二种写法会由脚本自动生成 `BOT_MIRROR_MAP=$GITHUB_REPO:$GITCODE_REPO`。

如果 Jenkins 只能拿到 PR 号，没有完整 webhook payload，脚本会调用：

```bash
python -m bot1_pr_mirror handle-pr --github-repo "$GITHUB_REPO" --github-pr "$GITHUB_PR"
```

也就是说，GitHub / GitCode API 和 git push 都发生在 Jenkins 节点上。

若只是临时验证 Jenkins webhook 链路，GitHub PR 的 CLA Assistant 还没通过时可以显式设置：
```bash
export BOT1_SKIP_CLA_CHECK=1
```
开启后 Bot1 不再因 GitHub `license/cla` / `CLA Assistant` 状态失败而停在 `cla_not_signed`；生产环境建议保持关闭。

## Bot0：GitCode 合入 -> GitHub 分支同步

```bash
python -m pip install -e GitCode-API -e bot0
bot0/scripts/jenkins-run-gitcode-merge-sync.sh
```

Jenkins webhook job 推荐把 GitCode merge / push payload 传给 `WEBHOOK_PAYLOAD_FILE` 或 `WEBHOOK_PAYLOAD`。没有 payload 时，脚本会执行一次 `python -m bot0_gitcode_sync poll-once` 作为后备扫描。

## Bot2：GitCode CI / 评论 -> GitHub 回写

Bot2 已有单次扫描命令，可先用 Jenkins job 包装：

```bash
python -m pip install -e GitCode-API -e bot1 -e bot2
bot2/scripts/jenkins-run-ci-writeback.sh
```

GitHub PR 评论、review 评论、review submitted / resolve 事件也走 Bot2，不走 Bot3。GitHub webhook 需要把 `issue_comment`、`pull_request_review_comment`、`pull_request_review`、`pull_request_review_thread` 事件触发到 Bot2 Jenkins job。

Bot2 脚本同样会自动使用 `$WORKSPACE/bot2/bot2.env`，并创建：

```bash
$OPENJIUWEN_SYNC_DATA_ROOT/bot1
$OPENJIUWEN_SYNC_DATA_ROOT/bot2
```

如果传入 webhook payload，脚本会执行 `python -m bot2_ci_writeback handle <payload>` 并按 GitHub / GitCode 事件定向处理；没有 payload 时才回退到 `python -m bot2_ci_writeback once`。

## Bot3：GitCode / GitHub Issue 同步

```bash
python -m pip install -e GitCode-API -e bot1 -e bot3 -e bot4
bot3/scripts/jenkins-run-issue-sync.sh
```

脚本需要一个 issue webhook payload，并调用：

```bash
python -m bot3_issue_sync handle <payload> --source auto
```

GitHub 反向 webhook 建议同时传 `GITHUB_EVENT_NAME=issues` 或 `issue_comment`；也可设置 `BOT3_WEBHOOK_SOURCE=github` / `gitcode` 强制来源。

Bot3 的 GitCode -> GitHub 方向需要配置 GitHub App：`GITHUB_APP_ID` + `GITHUB_APP_PRIVATE_KEY` 或 `GITHUB_APP_PRIVATE_KEY_FILE`。GitHub -> GitCode 反向 Jenkins job 只需要 GitCode token 与 `BOT_MIRROR_MAP`，不会强制要求 GitHub App。

## Bot4：GitCode open PR -> GitHub PR

```bash
python -m pip install -e GitCode-API -e bot1 -e bot3 -e bot4
bot4/scripts/jenkins-run-pr-sync.sh
```

脚本需要 GitCode PR webhook payload，并调用：

```bash
python -m bot4_pr_sync handle <payload>
```

## Bot5：GitCode Release -> GitHub Release

Bot5 本来就是一次性进程，在 Jenkins 中可用定时 job 替代 K8s CronJob：

```bash
python -m pip install -e GitCode-API -e bot1 -e bot3 -e bot4 -e bot5
bot5/scripts/jenkins-run-release-sync.sh
```

## 状态文件

Jenkins 化之后，状态文件必须放在 Jenkins 节点可持久化的位置，例如：

```bash
$OPENJIUWEN_SYNC_DATA_ROOT/bot1/bot1-state.json
$OPENJIUWEN_SYNC_DATA_ROOT/bot0/bot0-state.json
$OPENJIUWEN_SYNC_DATA_ROOT/bot2/bot2-state.json
$OPENJIUWEN_SYNC_DATA_ROOT/bot3/bot3-issue-state.json
$OPENJIUWEN_SYNC_DATA_ROOT/bot4/bot4-pr-state.json
```

如果不同 bot 互相读取 state，例如 Bot2 读取 Bot1 的镜像映射，路径要在 Jenkins job 环境变量中显式对齐。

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

## Bot2：GitCode CI / 评论 -> GitHub 回写

Bot2 已有单次扫描命令，可先用 Jenkins job 包装：

```bash
python -m pip install -e GitCode-API -e bot1 -e bot2
bot2/scripts/jenkins-run-ci-writeback.sh
```

Bot2 脚本同样会自动使用 `$WORKSPACE/bot2/bot2.env`，并创建：

```bash
$OPENJIUWEN_SYNC_DATA_ROOT/bot1
$OPENJIUWEN_SYNC_DATA_ROOT/bot2
```

如果 webhook payload 中能解析到 GitCode MR 编号，脚本会执行 `python -m bot2_ci_writeback once --gitcode-pr <n>`；否则回退到 `python -m bot2_ci_writeback once`。

## 状态文件

Jenkins 化之后，状态文件必须放在 Jenkins 节点可持久化的位置，例如：

```bash
$OPENJIUWEN_SYNC_DATA_ROOT/bot1/bot1-state.json
$OPENJIUWEN_SYNC_DATA_ROOT/bot2/bot2-state.json
```

如果不同 bot 互相读取 state，例如 Bot2 读取 Bot1 的镜像映射，路径要在 Jenkins job 环境变量中显式对齐。

## 仍需改造的 Bot

Bot3 当前 `once/poll` 仍是占位；Bot4 当前只有 `serve`。后续要完全迁到 Jenkins，需要给它们补“读取 webhook payload 并单次处理”的 CLI，再按 Bot1/Bot2 的方式由 Jenkins job 调用。

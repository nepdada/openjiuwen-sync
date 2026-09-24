# openJiuwen-sync

[English](README_en.md)

GitHub → GitCode 单向同步流水线。GitHub 是开发主仓和唯一事实源；GitCode 作为代码、PR、评论、标签及 Issue 的下游镜像，不再向 GitHub 反向同步。

生产环境采用 GitHub webhook → Jenkins Job → 一次性脚本的方式运行，不需要部署常驻 webhook 服务。推荐 Jenkins 只配置一个入口：

```bash
python -m pip install -e GitCode-API -e bot0 -e bot1 -e bot2 -e bot3
bash scripts/jenkins-run-github-sync.sh
```

总入口按 GitHub 事件分发：

| GitHub 事件 | 执行脚本 | 同步内容 |
|---|---|---|
| `push` | Bot0 | GitHub 分支 → GitCode 同名分支 |
| `pull_request` | Bot1 | PR 创建/更新/关闭、标题、正文、标签、关联 Issue |
| PR `issue_comment` / Review | Bot2 | PR 普通评论、Review 评论、Review、resolve/unresolve |
| `issues` / Issue `issue_comment` | Bot3 | Issue 创建/编辑/关闭/重开、评论、标签、类型和优先级 |

```text
GitHub webhook
      │
      ▼
Jenkins: scripts/jenkins-run-github-sync.sh
      ├── push ─────────────────────────► GitCode branch
      ├── pull_request ─────────────────► GitCode mirror PR
      ├── PR comments / reviews ────────► GitCode PR comments
      └── issues / issue comments ──────► GitCode Issue
```

GitCode webhook 不应再配置到这些 Job。旧的 GitCode → GitHub 实现仅用于迁移期兼容，默认关闭：

- `BOT2_ENABLE_GITCODE_TO_GITHUB_SYNC=false`
- `BOT3_ENABLE_GITCODE_TO_GITHUB_SYNC=false`

详细 Jenkins 配置、事件列表、凭据和状态目录见 [docs/JENKINS-WEBHOOK-MODE.md](docs/JENKINS-WEBHOOK-MODE.md)。

## 组件

- [bot0](bot0/)：GitHub 分支同步到 GitCode。
- [bot1](bot1/)：GitHub PR 同步到 GitCode 镜像 PR；普通标签按 GitHub 集合对齐，GitCode CI/CLA 管理标签会保留。
- [bot2](bot2/)：GitHub PR 评论与 Review 同步到 GitCode。
- [bot3](bot3/)：GitHub Issue、评论、标签与状态同步到 GitCode。
- `bot4` / `bot5`：旧 GitCode → GitHub PR / Release 路径，单向 Jenkins 生产链路不再启用。

## 状态目录

Jenkins workspace 可能被清理，生产必须把状态放到持久目录：

```bash
export OPENJIUWEN_SYNC_DATA_ROOT="$JENKINS_HOME/openjiuwen-sync-data"
```

Bot1 的 PR 映射会被 Bot2 读取，Bot3 的 Issue 映射会被 Bot1 用于关联 Issue，因此相关 Job 必须使用同一个 `OPENJIUWEN_SYNC_DATA_ROOT`；同一仓库的 Job 还应禁用并发构建。

## Acknowledgments

本仓库 vendored 了 [GitCode-API](GitCode-API/) Python SDK。其代码遵循原项目许可证，见 [GitCode-API/LICENSE](GitCode-API/LICENSE)。

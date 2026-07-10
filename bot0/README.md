# Bot 0 — GitCode Merge → GitHub 代码同步

监听 GitCode **Merge Request / Pull Request merged** webhook，将 GitCode **target branch** 同步到 GitHub 同名分支。

## 职责边界

| Bot | 方向 | 职责 |
|-----|------|------|
| **Bot 0** | GitCode → GitHub | MR/PR 合入后同步目标分支 |
| Bot 1 | GitHub → GitCode | PR 镜像 + CI MR |
| Bot 2 | GitCode → GitHub | CI 结果回写评论/标签 |

Bot 0 **不**处理 GitHub→GitCode、CI 同步、评论/标签同步。

## 目录结构

```
bot0/
├── README.md
├── DEPLOY-UBUNTU-K8S.md   # 服务器 / K8s 部署（推荐阅读）
├── Dockerfile
├── bot0.env.example       # 生产环境变量模板
├── .env.example           # 本地开发模板
├── deploy/bot0-deploy.yaml
├── deploy/nipio/          # HTTPS Ingress 模板
├── scripts/build-image.sh
├── bot0_gitcode_sync/     # 主程序
└── tests/
```

依赖仓库根目录的 `shared/` 与 `GitCode-API/`。

**生产部署**（Ubuntu + K8s，与 Bot 1 / Bot 2 同集群）见 **[DEPLOY-UBUNTU-K8S.md](./DEPLOY-UBUNTU-K8S.md)**。

## 运行

```bash
# 本地
cd bot0
pip install -e ../GitCode-API -e .
python -m bot0_gitcode_sync serve

# 调试单条 webhook
python -m bot0_gitcode_sync handle tests/fixtures/merge_request_merged.json
```

## 核心流程

1. 收到 GitCode MR merged webhook
2. 解析 `repository`、`merge_request_id`、`target_branch`、`merge_commit_sha`
3. 幂等检查（键：`repo:mr_id:merge_sha`）
4. 若 GitCode PR 含 Bot 1 元数据且 `BOT0_MERGE_GITHUB_PR=true`：**先 Merge** 对应 GitHub PR，再 push
5. `git fetch gitcode <target_branch>` → `reset --hard` → `git push github <target_branch>`（默认 `--force`）
6. 若 GitCode PR 含 Bot 1 元数据（`github_pr` / `github_repo`）：
   - 在 GitHub PR 评论说明已同步
   - **默认**（`BOT0_MERGE_GITHUB_PR=false`）：若 PR 仍为 Open，则 **Close**（不 Merge）
   - **Merge 模式**（`BOT0_MERGE_GITHUB_PR=true`）：push 前已 Merge，push 后仅评论 + 标签
7. 原生 GitCode PR（无 `github_pr`）仅做代码同步

## 配置

| 变量 | 说明 | 默认 |
|------|------|------|
| `BOT_MIRROR_MAP` | 与 Bot 1 相同的 GitHub→GitCode 映射 | — |
| `BOT0_FORCE_PUSH` | GitHub 强制对齐 GitCode | `true` |
| `BOT0_MERGE_GITHUB_PR` | push 前 Merge GitHub PR（false=Close 模式，可随时回滚） | `false` |
| `BOT0_GITHUB_PR_MERGE_METHOD` | merge 失败（405/422）时的回退方式：`squash` / `rebase`；会先尝试普通 `merge` | `merge` |
| `BOT0_DATA_DIR` | 状态与 git 工作目录根 | `/data/bot0` |
| `BOT0_LISTEN_PORT` | Webhook 端口 | `8082` |
| `GITCODE_WEBHOOK_SECRET` | Webhook Token（`X-Gitcode-Token`） | — |

Webhook 路径：`POST /webhook` 或 `POST /gitcode/webhook`

## Docker

```bash
# 构建上下文为仓库根目录
docker build -f bot0/Dockerfile -t bot0-gitcode-sync:latest .
# 或
bash bot0/scripts/build-image.sh
```

## 测试

```bash
cd bot0
pytest -q
```

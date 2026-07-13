# Bot 1 — GitHub PR → GitCode CI 镜像同步

监听 GitHub `pull_request` 事件（`opened` / `synchronize` / `reopened` / `closed`），将 PR 当前 `head_sha` 同步到 GitCode CI 镜像仓，创建镜像 MR，触发 CodeArts CI，并在 PR 关闭时清理。

**生产部署**（Ubuntu + K8s，与 Bot 3 同集群）见 **[DEPLOY-UBUNTU-K8S.md](./DEPLOY-UBUNTU-K8S.md)**。本文侧重开发与配置说明。

## 目录结构

```
bot1/
├── README.md
├── DEPLOY-UBUNTU-K8S.md     # 服务器 / K8s 部署（推荐阅读）
├── Dockerfile
├── bot1.env.example         # 生产环境变量模板
├── .env.example             # 本地开发模板
├── deploy/bot1-deploy.yaml    # K8s Deployment + PVC + Service
├── deploy/nipio/              # 无域名：nip.io + HTTPS Ingress 模板
├── pyproject.toml
├── bot1_pr_mirror/          # 主程序
└── tests/
```

依赖仓库根目录的 `shared/` 与 `GitCode-API/`。

## 运行方式概览

| 场景 | 命令 / 入口 |
|------|-------------|
| **生产 K8s** | 镜像 `CMD python -m bot1_pr_mirror poll`（GitHub API 轮询，无需公网 webhook） |
| **本地开发** | `python -m bot1_pr_mirror poll` |
| **单次调试** | `python -m bot1_pr_mirror handle tests/fixtures/pull_request_opened.json` |
| **Bot 2 查询** | `python -m bot1_pr_mirror query --github-repo org/repo --github-pr 123` |

## 配置与环境变量

### 凭据（二选一）

与 Bot 3 相同，**生产推荐文件挂载**，不写进 env 明文：

| 方式 | 变量 |
|------|------|
| 环境变量 | `GITHUB_TOKEN`、`GITCODE_ACCESS_TOKEN` |
| 文件（K8s Secret） | `GITHUB_TOKEN_FILE`、`GITCODE_TOKEN_FILE` |

默认文件路径（与 `shared.config.defaults` 一致）：

- `/opt/prowx-secrets/github-token`
- `/opt/prowx-secrets/gitcode-token`

### 仓库与 CI

| 变量 | 说明 | 默认 |
|------|------|------|
| `GITCODE_OWNER` / `GITCODE_REPO` | 单仓 legacy 镜像目标 | 可从 `PROW_CONFIG` 解析 |
| `BOT_MIRROR_MAP` | 多仓映射：`github_org/repo:gitcode_org/repo`（空格分隔） | 推荐 |
| `BOT1_SKIP_BOT0_EXPORT_PRS` | 跳过 Bot 0 native export PR（`gitcode-mr-*` 分支或 PR body 内隐藏标记） | `true` |
| `BOT1_BOT0_EXPORT_BRANCH_PREFIX` | Bot 0 导出分支前缀 | `gitcode-mr-` |
| `CODEARTS_TEST_ENV` | `pulls.request_test` 的 `env`（仅 `BOT1_TRIGGER_CODEARTS_CI=1`） | `ci` |
| `BOT1_TRIGGER_CODEARTS_CI` | 是否调用 `pulls.request_test` 显式触发 CI | `0`（流水线监听 MR 创建时无需开启） |
| `GITCODE_TESTERS` | MR 测试员 login（仅显式触发时需要） | 自动 `users.me()` |
| `PROW_CONFIG` | prow-config 路径 | `/opt/prowx-deploy/prow-config.yaml` |

镜像 MR 的 **target 分支**取自 GitHub PR 的 base branch（webhook `pull_request.base.ref`），无需单独配置。

### 数据持久化（生产必配）

| 变量 | 说明 |
|------|------|
| `BOT1_DATA_DIR` | **推荐**。状态文件与 git 缓存根目录，K8s 中挂载 PVC 到此路径 |
| `BOT1_STATE_FILE` | 未设 `BOT1_DATA_DIR` 时生效，默认 `data/bot1-state.json` |
| `BOT1_GIT_WORKDIR` | 未设 `BOT1_DATA_DIR` 时生效，默认 `data/git-mirror` |

K8s Deployment 已设置 `BOT1_DATA_DIR=/data/bot1` 并挂载 PVC。

### Webhook 服务

| 变量 | 说明 |
|------|------|
| `BOT1_LISTEN_HOST` | 监听地址，生产 `0.0.0.0` |
| `BOT1_LISTEN_PORT` | 端口，默认 `8080` |
| `GITHUB_WEBHOOK_SECRET` | GitHub HMAC 校验（生产务必设置） |

### 环境文件加载顺序

1. `ENV_FILE`（如 `/opt/prowx-deploy/bot1.env`）
2. `bot1/.env` 或 pair-sync 等已有 env 文件
3. `/opt/prowx-deploy/bot1.env`

复制模板：

```bash
# 本地
cp bot1/.env.example bot1/.env

# 服务器
cp bot1/bot1.env.example /opt/prowx-deploy/bot1.env
```

## 本地安装与运行

```bash
cd /path/to/github-gitcode-pr
pip install -e GitCode-API -e "bot1[dev]"
export PYTHONPATH=/path/to/github-gitcode-pr

# 使用 .env 或导出变量
export GITHUB_TOKEN=...
export GITCODE_ACCESS_TOKEN=...
export GITCODE_OWNER=...
export GITCODE_REPO=...

python -m bot1_pr_mirror serve
# POST http://localhost:8080/webhook
```

### GitHub Webhook

- **无域名**：`https://<公网IP>.nip.io/webhook`（见 [DEPLOY §8a](./DEPLOY-UBUNTU-K8S.md#8a-nipio--https无自有域名推荐)）
- **有域名**：`https://your-host/webhook`
- 本地调试可用 ngrok 等隧道
- Content type: `application/json`
- Events: **Pull requests**
- Secret: 与 `GITHUB_WEBHOOK_SECRET` 一致

## 数据流与核心约定

```mermaid
sequenceDiagram
    participant GH as GitHub Webhook
    participant B1 as Bot1 Handler
    participant ST as JsonFileStateStore
    participant GIT as GitMirrorSync
    participant GC as GitCode API

    GH->>B1: pull_request event
    alt opened/synchronize/reopened
        B1->>GIT: push -> github-pr-{n}-{sha7}
        B1->>GC: pulls.create (新 MR)
        B1->>GH: label ci-running
        opt BOT1_TRIGGER_CODEARTS_CI=1
            B1->>GC: pulls.request_test
        end
        B1->>ST: snapshots[] + last_head_sha
    else closed
        B1->>GC: close all mirror MRs
        B1->>GIT: delete all snapshot branches
    end
```

| 项目 | 规则 |
|------|------|
| 镜像分支 | 每次同步 `github-pr-{n}-{sha7}` |
| PR 更新 | 新 `head_sha` → 新分支 + 新 MR |
| 幂等 | `X-GitHub-Delivery` 去重；同 `head_sha` 已同步则跳过 |
| 状态 | `snapshots[]` 记录历史；Bot 2 可查 `last_head_sha` |

## 测试

```bash
cd bot1
PYTHONPATH=.. pytest -q
```

## 相关文档

- [DEPLOY-UBUNTU-K8S.md](./DEPLOY-UBUNTU-K8S.md) — 打包、Docker、K8s、Ingress、与 Bot 3 共用 Secret
- [bot1.env.example](./bot1.env.example) — 生产配置模板
- [../PIPELINE-TECHNICAL-REPORT.md](../PIPELINE-TECHNICAL-REPORT.md) — 三 bot 端到端流程

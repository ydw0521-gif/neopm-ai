# Jenkins 发布独立 AI 后端

日期：2026-10-16。根目录 `Jenkinsfile` 用于 Linux 服务器本机 Docker 发布。前端使用自己的 Jenkinsfile，可分别发布。Our 原 Jenkinsfile、数据库和业务容器不改动。

## 1. Jenkins 配置

创建两个 **Pipeline from SCM** Job，分别关联 `neopm_ai`、`neopm_ai_web` 仓库，Script Path 均为 `Jenkinsfile`。仓库地址和 Git 凭据在各 Job 的 SCM 配置中设置，文件中不硬编码仓库或密码。也支持 Multibranch Pipeline。

给目标服务器的 Linux Jenkins Agent 添加标签 `ai-deploy`。两个 Job 必须使用同一台服务器、同一个 Docker daemon；该标签只分配给这台目标机。若现有节点使用其他标签，修改两份 Jenkinsfile 的 `agent`。需要 Pipeline、Git、Timestamper 插件；不需要 Jenkins Docker Pipeline、NodeJS 或 Lockable Resources 插件。

节点需要 Docker Engine、Docker Compose v2（支持 `up --wait`、`--wait-timeout` 和多次 `--env-file`）、Bash、Git、flock、install；前端还需要 curl。Python 和 Node 均在 Docker 镜像中使用。Jenkins 用户需要 Docker 权限及部署目录读写权限。推荐直接运行在目标主机的 Agent；若 Agent 在容器内，部署目录必须以相同绝对路径挂载到 Agent 和宿主机，Alloy 的 Docker socket 必须对应目标主机。

默认生产分支为 `master`；实际使用 `main` 时将两个 Job 的 `PRODUCTION_BRANCH` 改为 `main`。只有生产分支且 `DEPLOY_ENABLED=true` 才部署，其他分支仍构建和测试。不要给不可信分支/外部 PR 使用具有生产 Docker 权限的 Agent。

## 2. 服务器首次准备

由服务器管理员创建并授权持久目录，例如：

```sh
# 将 jenkins:jenkins 替换为实际 Agent 用户和组；已有目录保持现有所有权策略。
sudo install -d -m 750 -o jenkins -g jenkins /opt/apps/neopm_ai /opt/apps/neopm_ai_web
```

在服务器 `/opt/apps/neopm_ai/.env` 中根据仓库 `.env.example` 配置：

| 配置 | 要求 |
| --- | --- |
| `DJANGO_SECRET_KEY` | 独立、长期保存的服务密钥 |
| `AI_ENCRYPTION_KEY` | 独立 Fernet 密钥；随意更换会导致已存模型密钥无法解密 |
| `DB_PASSWORD` | AI 专用 PostgreSQL 密码 |
| `DJANGO_ALLOWED_HOSTS` | 实际 AI 域名，多个用逗号分隔 |
| `AI_ENABLED` | 首次日志实验可用 `false` |
| `AI_ALLOWED_MODEL_HOSTS` | 启用模型后配置允许访问的服务域名 |
| `DOCKER_SOCKET_GID` | `LOG_SOURCE_MODE=docker`（默认模式）必填：`docker.sock` 的数字组ID，用 `stat -c %g /var/run/docker.sock` 获取。`.env.example` 出厂为空，留空或写非数字都会在部署前置校验失败 |
| `FILE_LOG_HOST_ROOT` | `LOG_SOURCE_MODE=file` 必填：宿主机已存在的绝对日志根目录 |

`scripts/ci/deploy.sh` 在覆盖部署目录的 Compose 文件、创建发布记录之前就会校验上述两项与 `LOG_SOURCE_MODE` 取值，校验失败时服务器配置与运行中的容器都不受影响；不要靠 `docker compose up` 手工绕过校验。

`DB_NAME`、`DB_USER` 如需定制，应首次部署前确定，之后不能把修改变量当作数据库迁移。Compose 固定使用 AI 自己的 PostgreSQL、Redis 和集中日志来源，不接 Our 数据库。建议用示例文档里的 URL-safe 随机密钥；dotenv 含 `$` 的值应按 Compose 规则使用单引号，避免被解释为变量。`.env` 权限为 600，保留在服务器，不提交 Git、不归档 Jenkins、不复制开发 `.local`。

首次运行后端 Job：

| 参数 | 默认值 / 使用方式 |
| --- | --- |
| `DEPLOY_DIR` | `/opt/apps/neopm_ai`，以后保持稳定 |
| `PRODUCTION_BRANCH` | `master`，按实际仓库调整 |
| `DEPLOY_ENABLED` | `true` |
| `INITIALIZE_OBSERVABILITY` | 首次设 `true`，以后设 `false` |

初始化日志选项会同步当前 Alloy/Loki 三份配置、验证后启动独立 `neopm-observability` Compose。日常关闭时不更新共享日志平台；需预先存在 `neopm-observability` 网络。已有日志平台使用自定义配置时，按原平台运维流程启动，保持此选项关闭，避免覆盖定制。Grafana 不由此流程启动。

## 3. 后端流水线执行内容

1. checkout 当前仓库，生成 `neopm-ai:<12位提交号>-<构建号>` 镜像。
2. 在该镜像中分别执行 ops/accounts、AI 核心测试及迁移一致性检查。测试容器 `--network none`，使用内存 SQLite，不加载生产 `.env`，不调用外部模型。
3. 仅生产分支进入发布，在持久目录通过 flock 串行部署；只同步 Compose 和可选日志配置，不做全目录 rsync/delete。
4. 启动 AI PostgreSQL/Redis 并等待健康；执行 `pg_dump -Fc`，非空备份成功才迁移。首次部署会备份尚无业务表的基础库。
5. 用候选镜像单独执行迁移，成功后只更新 backend/worker/alerts/maintenance；不启动根 Compose 中的 frontend，也不删除其他服务。
6. 等待 Web 健康，验证数据库连接与指定 Worker 的 Celery ping；成功后写入 `.release.env` 和版本记录。

后端成功后，按照 [同机部署文档](DEPLOY_TWO_SYSTEMS.md) 在后端容器中交互创建独立租户/管理员；流水线不自动设置默认账号或密码。再运行前端 Job。默认入口为 `http://127.0.0.1:18081`，继续由现有 Nginx/HTTPS 提供公网访问。

两套发布流程不需要把对方仓库放进 Jenkins workspace。后端构建自己的镜像，前端构建自己的镜像；它们通过 AI Docker 网络通信。Alloy/Loki 与 Our 的关系见 [CENTRAL_LOGGING.md](CENTRAL_LOGGING.md)。

## 4. 版本记录、故障与恢复

服务器目录：

```text
/opt/apps/neopm_ai/
  .env                    # 手工维护的生产配置，流水线不覆盖
  .release.env            # 最近成功发布的 AI_APP_IMAGE
  compose.yaml
  backups/*.dump          # 每次迁移前的 PostgreSQL 自定义格式备份
  releases/<版本-时间>/   # 上一版本镜像/Compose、本次备份路径、成功后本次配置
  deploy/observability/   # 仅初始化选项启用时更新
```

Jenkins 仅归档无密钥的构建元数据。生产业务日志、数据库 dump、`.env` 均不归档、不自动输出。旧镜像与数据库备份默认保留，不执行全局 prune；请按服务器容量另行安排保留策略和异机备份。首次流水线运行前的持久卷备份仍按现有运维流程管理。

发布失败不会自动反向迁移或恢复数据库。迁移成功而健康检查失败时，运行容器可能已是候选版本，`.release.env` 仍表示上一次成功版本；应查看失败日志及 `releases/`，不能把失败视为自动恢复成功。迁移会在旧服务仍运行时执行，需要采用向后兼容迁移；有破坏性迁移时先安排维护窗口。

确认新数据库结构仍兼容旧代码后，可在服务器使用上一记录的 Compose 和镜像恢复应用，例如（替换真实记录路径，不直接执行示例占位符）：

```sh
cd /opt/apps/neopm_ai
# 用 previous.compose.yaml 与 previous.release.env 作为配套记录。
docker compose -p neopm-ai --project-directory "$PWD" \
  --env-file .env --env-file releases/失败版本/previous.release.env \
  -f releases/失败版本/previous.compose.yaml \
  up -d --no-deps --no-build --wait backend worker alerts maintenance
```

恢复验证成功后，再将相应记录复制回根 `compose.yaml` / `.release.env`；首次发布没有旧镜像记录。数据库结构不兼容时需单独评估恢复 dump，禁止未经核对直接覆盖当前业务数据。

原来通过根 Compose 联合部署前端的服务器，切换两个独立 Job 前，需先停止旧 `neopm-ai` 项目的 frontend 服务以释放 18081 端口；保留其余后端容器和数据卷。之后前端由 `neopm-ai-web` 项目管理。日常不要再直接运行根 Compose 的无服务名 `up`；维护命令要明确服务名并带 `.release.env`，避免默认实验镜像替换已发布版本。

## 5. 验证状态

本次本地验证记录见 [测试文档](../ai/docs/TEST_CASES.md)。本机没有 Docker/Jenkins，Shell/受控 Docker 替身的流程验证不代表真实镜像、Jenkins Declarative 校验或服务器发布通过。上线后仍需检查迁移、Web/Worker、页面 API、真实 Alloy/Loki 采集以及 [check_central_logs.py](../scripts/check_central_logs.py)。

依据：[Jenkins Declarative Pipeline](https://www.jenkins.io/doc/book/pipeline/syntax/)、[Docker Compose up](https://docs.docker.com/reference/cli/docker/compose/up/)、[Compose 服务网络](https://docs.docker.com/compose/how-tos/networking/)。

## 6. 源码漏提交导致测试启动失败（2026-10-20）

本次 Jenkins 镜像构建成功，但测试启动报 `ModuleNotFoundError: No module named 'ai.knowledge'`。原因是引用知识库的现有文件已提交，而知识库目录、模型服务域名模块、合同输出解析模块及对应迁移等新增文件仍为 untracked；Docker 的 COPY 规则未排除这些模块。

提交前检查 `git status --short`，将本次功能所需的新增源码、迁移和测试一并 `git add` 后再提交；`git commit -a` 不包含未跟踪的新文件。不要将开发 `.local`、虚拟环境或服务器 `.env` 加入仓库。修复提交到 Jenkins 使用的分支后重新构建；本次失败发生在 Test 阶段，Deploy 已跳过，没有执行服务器迁移或替换服务。

验证应覆盖仅从 Git 文件生成的干净源码目录，并执行 Jenkins Test 阶段的三组测试及 `makemigrations --check --dry-run`，避免本机未跟踪文件掩盖源码不完整。该检查不代替真实 Linux Docker 构建和服务器发布验证。

本次验证结果：仅从 Git 索引文件复制生成干净源码目录，ops/accounts 85 项、AI 核心 110 项、合同/知识库 153 项，共 348 项测试通过；迁移检查返回 No changes detected。验证在 Windows 本地虚拟环境运行，未连接外部模型，未执行真实 Linux Docker/Jenkins 构建或服务器发布。遗漏文件已加入暂存区，尚未提交或推送。

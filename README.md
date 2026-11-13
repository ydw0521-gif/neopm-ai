# neopm_ai · AI 服务后端

独立 Django 服务，配套前端为同级项目 [neopm_ai_web](../neopm_ai_web/README.md)。生产部署使用同一台 Linux 服务器上的 Docker，支持 Jenkins 发布或 SSH 手动部署，前后端分别发布。

部署方式：[手动 Docker 部署（无需 Jenkins）](#manual-deploy) · [Jenkins 部署](#jenkins-deploy)

## 当前功能与边界

- AI 业务助手：对话、上传合同、合同信息提取与结果查询。
- 合同提取和项目资料总结：支持文本、TXT、文字型 PDF、DOCX，提供异步任务、取消、重试及结果查看。
- 知识库：资料解析、分段规则、Embedding 配置、版本发布和检索。
- 模型与场景管理：模型服务域名、加密 API Key、连接测试、租户默认模型和用量统计。
- 独立账号、租户和 JWT 权限；运维账号可按授权切换租户。
- 日志与告警：AI 自身运行日志、业务流程、同机 Docker 容器日志、告警规则及告警确认。

默认没有接入原业务系统的登录、项目/合同数据读取及正式合同保存接口。合同分析返回结构化结果，核对和正式保存由调用方业务系统完成；扫描件需先完成 OCR。模型调用与知识库向量化需要自行配置服务商，部署不会自动带入开发机的模型配置或凭证。

## 自定义业务场景

在「场景设置」为当前租户选定默认文本模型，然后新增场景。场景包含唯一标识、名称、分析要求和输出字段。字段包含 API 字段名、显示名称、类型和取值说明。内置合同和项目场景继续提供原有结构，Embedding 单独配置。

业务后端使用现有任务接口，提交自定义场景标识、文本或附件及幂等键，无需提交模型 ID。例如提交 {"scenario":"inspection_summary","text":"本周完成现场巡检，发现两处隐患。","idempotency_key":"inspection-001"}，按返回的任务 ID 查询结果。结果中的 JSON 键对应场景字段名，资料缺失的字段返回 null。任务保存提交时的字段定义，后续编辑场景不会改变历史结果。

- 管理员通过 GET/PUT /api/ai/default-model/ 查看或设置默认模型，PUT 提交 configuration_id。
- 管理员通过 POST /api/ai/scenarios/ 新增场景，提交 scenario、name、instruction 和 output_fields。每个输出字段包含 key、label、type 和可选的 description。type 支持 string、number、boolean、string_list。
- 管理员通过 PATCH /api/ai/scenarios/{code}/ 编辑字段或停用场景。调用方可以通过 GET /api/ai/scenarios/ 查询场景和输出定义。

## 业务系统通过 API 接入

管理员账号继续使用 `/api/auth/token/`。业务后端使用单独登记的 `client_id/client_secret`，通过 `/api/integration/token/` 换取 15 分钟系统令牌，再携带 `Authorization: Bearer <系统令牌>` 和 `X-External-User-Id` 调用分析、助手或知识检索接口；业务用户无需在 AI 服务注册或再次登录。系统令牌不能访问模型配置、运维或接入凭证管理接口。

系统凭证可按租户创建、轮换和停用，任务/对话按接入系统与外部用户隔离。频率、排队及并发保护使用 Redis 和 PostgreSQL 行锁；不设置每日调用量、Token 总量或费用上限，原 `call_limit` 仅保留兼容，已不阻断调用。Redis 不可用时 API 返回 503，不绕过限流。

完整请求示例、管理员操作、默认限流值及上线步骤见 [系统接入与接口保护](docs/PRD.md#system-integration-20261030)。本次仅新增后端管理 API，没有新增前端管理页面。

## 部署结构

```text
浏览器 → 现有 HTTPS 反向代理 → 127.0.0.1:18081（前端 Nginx）
                                      └─ /api/ → backend:8010
                                                    ├─ PostgreSQL + pgvector
                                                    ├─ Redis → worker
                                                    └─ 宿主机 Docker 日志
```

后端 Compose 项目名固定为 `neopm-ai`，创建网络 `neopm-ai_default`；前端独立项目 `neopm-ai-web` 加入该网络。数据库、Redis、后端 8010 均不发布宿主机端口。默认只有前端的 `127.0.0.1:18081` 供服务器上的反向代理访问。

| 服务 | 用途 |
| --- | --- |
| `postgres` / `redis` | 数据库存储与任务队列，使用持久数据卷 |
| `migrate` | 发布时执行数据库迁移，完成后退出 |
| `backend` / `worker` | API 服务；消费 `celery,knowledge` 两个队列 |
| `alerts` | 每 60 秒扫描告警 |
| `maintenance` | 单实例，每 60 秒回收超时任务及到期 AI 内容 |

## 1. 准备服务器与配置

服务器需有 Docker Engine、Docker Compose 插件，以及 `bash`、`flock`、`install`、`curl`。使用 Jenkins 时，`ai-deploy` 节点必须操作这台服务器的 Docker daemon；执行账号需有 Docker 权限和部署目录写权限。镜像内安装 Python/Node 依赖，宿主机无需安装这些运行时。

后端默认部署目录为 `/opt/apps/neopm_ai`，前端为 `/opt/apps/neopm_ai_web`；它们是持久部署目录，与 Jenkins 拉取源码的工作目录不同。以下仅在**首次部署**时，从后端源码目录执行，`jenkins` 换成实际发布账号：

```sh
DEPLOY_USER=jenkins
sudo install -d -m 700 -o "$DEPLOY_USER" -g "$(id -gn "$DEPLOY_USER")" /opt/apps/neopm_ai
sudo install -m 600 -o "$DEPLOY_USER" -g "$(id -gn "$DEPLOY_USER")" .env.example /opt/apps/neopm_ai/.env
stat -c %g /var/run/docker.sock
```

编辑服务器 `/opt/apps/neopm_ai/.env`，至少填写：

| 配置项 | 填写方式 |
| --- | --- |
| `DJANGO_SECRET_KEY` | 独立随机密钥 |
| `AI_ENCRYPTION_KEY` | Fernet 密钥，用于解密模型凭证等数据 |
| `DB_PASSWORD` | 独立数据库密码 |
| `DJANGO_ALLOWED_HOSTS` | 实际访问域名，多个域名用英文逗号分隔，不带协议和路径 |
| `DOCKER_SOCKET_GID` | 上面 `stat` 输出的数字组 ID |
| `AI_ENABLED` | 只使用日志可保持 `false`；使用模型分析和助手时设为 `true` |

首次安装可用下面的命令生成前三项，手动填入服务器 `.env` 并妥善保存输出：

```sh
docker run --rm -i python:3.10-slim-bookworm python - <<'PY'
import base64, secrets
print('DJANGO_SECRET_KEY=' + secrets.token_urlsafe(48))
print('AI_ENCRYPTION_KEY=' + base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())
print('DB_PASSWORD=' + secrets.token_urlsafe(32))
PY
```

Compose 默认使用容器内 `postgres:5432` 和 `redis:6379`，保留示例中的数据库、队列地址即可。`OPS_DOCKER_URL` 保持 `unix:///var/run/docker.sock`。其他模型域名可在页面管理，也可用 `AI_ALLOWED_MODEL_HOSTS` 配置。

已有部署应沿用原 `.env`，不要重新生成密钥或覆盖数据库密码；替换 `AI_ENCRYPTION_KEY` 会使旧密文无法解密。发布脚本不会覆盖服务器 `.env`。Django 本身不会自动加载 `.env`，这里由 Compose 注入配置。

<a id="jenkins-deploy"></a>

## 2. 使用 Jenkins 发布后端

在 Jenkins 创建指向本后端仓库的 Pipeline，脚本路径为根目录 [Jenkinsfile](Jenkinsfile)。首次发布使用以下参数：

| 参数 | 默认值与说明 |
| --- | --- |
| 节点标签 | `ai-deploy`，须在目标 Docker 服务器上执行 |
| `DEPLOY_DIR` | `/opt/apps/neopm_ai`，与准备配置的目录一致 |
| `PRODUCTION_BRANCH` | `master`，实际为 `main` 时修改此参数 |
| `DEPLOY_ENABLED` | `true`；关闭或分支不匹配时只测试和构建 |

流水线构建版本镜像并执行现有检查，再调用 [部署脚本](scripts/ci/deploy.sh)：启动数据库和 Redis → 备份数据库 → 执行迁移 → 更新 `backend/worker/alerts/maintenance` → 检查 Web、数据库连接和 worker。先等待后端 **Deploy 阶段成功**，再发布前端。

脚本会自动部署 [Docker 日志覆盖配置](deploy/compose.docker-logs.yml)，给 `backend` 和 `alerts` 挂载宿主 Docker socket 并补充对应组权限。`DOCKER_SOCKET_GID` 缺失或不是数字会在发布前检查失败。

根 `compose.yaml` 还保留联合部署的 `frontend` 服务，但这里的独立发布流程不会启动它。若旧部署已启动该服务，先停止旧前端释放 18081，再使用前端独立流水线；不要用两套 Compose 同时管理前端，也不要执行 `down -v` 删除数据卷。

## 3. 首次创建账号

后端首次发布成功后，在服务器执行：

```sh
cd /opt/apps/neopm_ai
docker compose -p neopm-ai --env-file .env --env-file .release.env \
  -f compose.yaml -f deploy/compose.docker-logs.yml \
  exec backend python manage.py bootstrap_admin --tenant '运维租户' --username opsadmin
```

按提示输入两次密码。没有默认密码，也不会自动生成账号凭证文件；账号已存在时命令拒绝覆盖。已有账号可跳过这一步。超级管理员可管理模型、知识库及日志；为其他已有账号授予统一运维权限，可使用相同 Compose 命令前缀执行 `python manage.py grant_ops 用户名`。

## 4. 发布前端与配置访问入口

按 [前端 README](../neopm_ai_web/README.md) 运行前端 Jenkins 流水线，默认部署到 `/opt/apps/neopm_ai_web`，宿主端口为 `127.0.0.1:18081`。现有 HTTPS 反向代理将该站点请求转发到此地址，并保留实际访问的 `Host`；该域名必须在 `DJANGO_ALLOWED_HOSTS` 中。

前端 Nginx 已将 `/api/` 转发至同机 Docker 网络的 `backend:8010`。无需向公网开放 8010、PostgreSQL 或 Redis。若反向代理自身运行在容器里，需配置它可达的前端容器网络地址；该容器内的 `127.0.0.1` 不代表宿主机。

## 5. 登录后配置与确认

1. 打开部署域名，使用上一步账号登录。
2. 需要 AI 功能时，确认服务器 `AI_ENABLED=true` 并重新发布后端；在“模型配置”填写服务地址、模型名、API Key，再配置场景模型。连接测试会实际调用服务商。
3. 需要知识库时，配置 Embedding 服务，创建知识库、上传资料，等待解析和向量化完成后发布版本。
4. 查看其他同机系统日志：进入“运行日志 → 日志来源”，选择 Docker Compose 项目/服务或容器，保存并测试来源，然后切换到该来源查看。无需修改被查看系统的 Compose；只能读取容器 stdout/stderr，应用只写入内部文件的内容不会自动出现。

发布脚本已检查后端数据库和 worker；前端脚本会检查首页及 `/api/auth/me/` 未登录返回 `401`。部署后可在服务器再确认访问链路：

```sh
curl -I http://127.0.0.1:18081/
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:18081/api/auth/me/
```

分别应为 `200` 和 `401`。这只表示页面与 API 代理可达，模型是否可用仍取决于配置和服务商。后端 `/health/` 是存活探针，前端未代理该路径。

<a id="manual-deploy"></a>

## 不使用 Jenkins：手动 Docker 部署

直接 SSH 登录目标 Linux 服务器即可完成部署，无需安装或配置 Jenkins。下面使用现有 Bash 部署脚本；虽然脚本位于 `scripts/ci/`，但它不依赖 Jenkins。它负责数据库备份、迁移、启动服务和基本就绪检查。

### 1. 准备源码和服务器配置

服务器需有 Docker Engine、Docker Compose 插件，以及 `bash`、`flock`、`install`、`curl`。当前操作账号需能执行 Docker 命令。将后端源码放到服务器，例如 `/srv/src/neopm_ai`；该源码目录与持久部署目录 `/opt/apps/neopm_ai` 分开保存。

仅在首次新安装时执行以下准备命令；已有部署直接沿用部署目录和 `.env`，跳过创建步骤：

```sh
cd /srv/src/neopm_ai
sudo install -d -m 700 -o "$(id -u)" -g "$(id -g)" /opt/apps/neopm_ai
if [ ! -e /opt/apps/neopm_ai/.env ]; then
  (umask 077; cp .env.example /opt/apps/neopm_ai/.env)
fi
stat -c %g /var/run/docker.sock
```

使用编辑器修改 `/opt/apps/neopm_ai/.env`：

- 填入 `DJANGO_SECRET_KEY`、`AI_ENCRYPTION_KEY` 和 `DB_PASSWORD`。生成方式见上文“准备服务器与配置”，已有部署不要更换原值。
- `DJANGO_ALLOWED_HOSTS` 填实际访问域名；只做服务器本地访问时可使用 `127.0.0.1,localhost`。
- `DOCKER_SOCKET_GID` 填刚才 `stat` 输出的数字；`OPS_DOCKER_URL` 保持 `unix:///var/run/docker.sock`。
- 需要 AI 助手与分析时设置 `AI_ENABLED=true`，仅查看日志可保持 `false`。
- 数据库和 Redis 使用示例中的容器地址，无需在宿主机另外安装。

### 2. 构建并部署后端

在后端源码目录执行，每次使用新的镜像标签：

```sh
cd /srv/src/neopm_ai
release_tag="manual-$(date +%Y%m%d%H%M%S)"
docker build -t "neopm-ai:$release_tag" . && \
  DEPLOY_DIR=/opt/apps/neopm_ai AI_APP_IMAGE="neopm-ai:$release_tag" \
  bash scripts/ci/deploy.sh
```

等待脚本提示“AI 后端发布完成”。它会启动 PostgreSQL、Redis、API、worker、告警和维护服务，并自动接入同机 Docker 日志。后端不会开放宿主机 8010 端口，也不会在这一步启动前端。

成功后，部署目录会有 `compose.yaml`、`deploy/compose.docker-logs.yml`、`.release.env`、`backups/` 和 `releases/`；其中 `.release.env` 由脚本生成，不需要手动创建。失败时先查看终端报错和后端容器日志，成功后再进行下面步骤。

### 3. 创建首次登录账号

```sh
cd /opt/apps/neopm_ai
docker compose -p neopm-ai --env-file .env --env-file .release.env \
  -f compose.yaml -f deploy/compose.docker-logs.yml \
  exec backend python manage.py bootstrap_admin --tenant '运维租户' --username opsadmin
```

按提示输入密码；已有账号跳过。该命令不覆盖已有账号，也没有默认密码。

### 4. 部署前端并访问

继续执行 [前端手动 Docker 部署](../neopm_ai_web/README.md#manual-deploy)。前端默认监听服务器 `127.0.0.1:18081`，再按前端 README 配置现有 HTTPS 入口、保留访问域名并完成登录。

暂时没有 HTTPS 入口时，可在自己的电脑执行 SSH 隧道，用实际服务器账号和地址替换 `deploy@your-server`：

```sh
ssh -N -L 18081:127.0.0.1:18081 deploy@your-server
```

保持 SSH 连接，在电脑浏览器打开 `http://127.0.0.1:18081`。该方式无需把应用端口公开到公网。

### 5. 后续升级

将后端源码更新到要发布的版本，重新执行本节第 2 步构建和部署即可。沿用原 `.env`，无需重复创建账号或数据库；数据库备份和迁移仍由脚本执行。前端有修改时，再独立发布前端。

不要执行不带服务名的后端根 `docker compose up`，它会同时启动联合部署的 `frontend`。如果已有旧前端占用 18081，可先停止旧服务：

```sh
cd /opt/apps/neopm_ai
docker compose -p neopm-ai --env-file .env --env-file .release.env \
  -f compose.yaml -f deploy/compose.docker-logs.yml stop frontend
```

只在确实由后端 Compose 启动过旧前端时执行。保留数据卷，日常状态、日志和失败处理见下文。


## 日常维护与常见问题

在后端部署目录可定义命令函数，避免漏掉日志覆盖文件或镜像版本：

```sh
cd /opt/apps/neopm_ai
dc() {
  docker compose -p neopm-ai --env-file .env --env-file .release.env \
    -f compose.yaml -f deploy/compose.docker-logs.yml "$@"
}
dc ps
dc logs --tail=100 backend worker alerts maintenance
dc exec -T backend python manage.py ops_cleanup_logs
```

最后一条清理到期 AI 日志索引，默认保留 14 天，可安排每日执行；`maintenance` 的 AI 任务回收不替代日志清理。外部容器日志由各自 Docker 日志保留策略管理。

| 现象 | 优先检查 |
| --- | --- |
| Jenkins 成功但页面未更新 | `Deploy` 是否被跳过，生产分支与 `DEPLOY_ENABLED` 是否匹配 |
| 前端部署提示网络不存在 | 后端是否先成功发布，Docker daemon 是否为同一个 |
| 页面可打开但 API 为 400/502 | 域名白名单、前端与后端网络、`backend` 状态 |
| 任务长期等待 | `worker`、Redis 及 `celery,knowledge` 队列消费状态 |
| Docker 日志来源不可用 | socket 是否存在、组 ID 是否正确、来源匹配的容器是否存在 |
| AI 功能提示未启用/未配置 | `AI_ENABLED`、模型及场景配置、服务域名和 API Key |

每次后端发布的数据库备份在部署目录 `backups/`，版本和旧 Compose 记录在 `releases/`。发布失败不会自动回滚数据库；根据迁移情况审查备份及版本后再恢复，不能只换旧镜像就假定恢复完成。

## 文档维护

README 维护当前功能和可执行部署步骤。详细需求、接口、设计以及历史记录只保留以下三个文件；后续在对应文件末尾追加带日期条目，不新增专题文档，冲突时以较新的条目为准。

- [PRD](docs/PRD.md)
- [修改记录](docs/修改记录.md)
- [测试记录](docs/测试记录.md)

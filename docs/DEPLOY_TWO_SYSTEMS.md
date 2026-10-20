# 同一服务器实验：AI + Our 独立日志

> 2026-10-20 新增[文件目录日志来源](FILE_LOG_SOURCES.md)。可在页面配置各系统目录，无需业务容器采集标签或 Loki。

日期：2026-10-16。代码、API、页面和配置已实现；本地无 Docker，本文 Docker 命令及真实采集验收须在目标服务器执行。受控 HTTP Loki 联调不等同于真实容器采集验收。

## 边界和组成

三个独立 Compose 项目：`neopm-ai`（AI 后端、Worker、维护回收、告警、前端、AI PostgreSQL、Redis、一次性迁移），`our-place`（Our 原有服务），`neopm-observability`（Alloy、Loki）。Grafana 为可选附加面板，使用现有 AI 运维页时无需部署。

```mermaid
flowchart LR
  subgraph AI系统
    AW[AI Web / Worker] --> AD[(AI PostgreSQL)]
    AF[AI 前端日志页] --> AQ[经过授权的只读查询 API]
  end
  subgraph Our系统
    OW[Our Next.js] --> OD[(Our PostgreSQL)]
  end
  AW -->|stdout / stderr| AA[Alloy：AI 采集管道]
  OW -->|stdout / stderr| OA[Alloy：Our 采集管道]
  AA --> AL[(Loki 空间 neopm-ai)]
  OA --> OL[(Loki 空间 our)]
  AQ -->|固定空间与 system 条件| AL
  AQ -->|固定空间与 system 条件| OL
```

- 两应用不导入对方代码，不共用业务数据库，不互设启动依赖，不向对方推送日志。
- 共享一个 Alloy 进程和 Loki 实例，但使用两个采集管道和 Loki tenant。逻辑空间独立，并非两套物理存储实例；如需独立保留策略、容量或故障域，可后续拆为两个 Loki 实例。
- `logs.system` 的 Docker 标签决定采集来源；Alloy 对两管道固定 `stage.tenant`。日志正文内的 system/tenant 字段不能改变写入目标。
- 后端同时固定 `X-Scope-OrgID` 和 `{system="..."}`，并丢弃来源不符的响应流。浏览器不能指定 Loki 地址、空间头或任意 LogQL。
- Our 的用户、`couple_id` 等不映射为 AI 租户。Our 页面查看其独立系统空间；AI 页面可按顶栏 AI 租户筛选。
- 集中日志目前限统一运维账号（超级管理员或同时具有 `ops.view_runtimelog`、`ops.cross_tenant_access`）。它是主机运维能力，不是面向普通业务客户的日志入口。

## 1. 服务器目录与配置

建议目录（可按实际路径修改）：

```text
/opt/apps/neopm_ai/
/opt/apps/neopm_ai_web/
/opt/apps/our/
```

保留 Our 原有 `.env`、数据库卷、照片卷与部署方式，不使用 AI 的数据库配置。不要上传 Windows `.venv`、`node_modules`、`.local/settings.json` 或本地测试账号文件。

AI 项目根目录复制 `.env.example` 为 `.env`，填写独立的 `DJANGO_SECRET_KEY`、Fernet 格式的 `AI_ENCRYPTION_KEY`、`DB_PASSWORD` 和实际 `DJANGO_ALLOWED_HOSTS`。`AI_ENABLED=false` 时也可以测试日志，不需要模型 API Key。Compose 固定使用自己的 PostgreSQL/Redis，不使用本地 SQLite 或 Windows 数据库。

可用 Python 标准库生成密钥：

```python
import base64, secrets
print('DJANGO_SECRET_KEY=' + secrets.token_urlsafe(64))
print('AI_ENCRYPTION_KEY=' + base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())
print('DB_PASSWORD=' + secrets.token_hex(24))
```

默认 AI 前端构建目录是同级 `../neopm_ai_web`，不同布局设置 `AI_WEB_CONTEXT`。两个应用示例入口都仅绑定服务器回环地址，公网访问继续由宿主机 Nginx/HTTPS 转发；临时验收可使用 SSH 端口转发，不直接公开 Loki 或 Docker API。

## 2. 启动集中日志基础设施

在 `neopm_ai/deploy/observability`：

```sh
docker compose -f compose.yml config --quiet
docker compose -f compose.yml pull
docker compose -f compose.yml run --rm --no-deps loki -config.file=/etc/loki/config.yml -verify-config=true
docker compose -f compose.yml run --rm --no-deps alloy validate /etc/alloy/config.alloy
docker compose -f compose.yml up -d
docker compose -f compose.yml ps
docker compose -f compose.yml logs --tail=100 alloy loki
```

已核对公开仓库存在 Loki 3.7.8、Alloy v1.20.1 镜像标签及 Python >=3.10 的 Gunicorn 26.2.0 发布；可通过 `LOKI_IMAGE` / `ALLOY_IMAGE` 固定其他已验证版本或 digest。镜像标签可用性、配置验证与运行兼容性以服务器实际结果为准。首次启动的短暂连接重试应恢复；持续 401、400、429 或写入失败需处理后再验收。

该 Compose 创建 `neopm-observability` 内部网络。Loki 3100 和 Alloy 均不发布宿主端口；只有 AI 查询后端加入该网络，Our 不加入。Loki 开启多空间但自身不做账号认证，因此该内网必须限制为可信运维组件；不得直接公开 3100，也不能把浏览器请求头直接转发为 Loki 空间。

Alloy 读取宿主 Docker socket（挂载 `:ro` 不代表 Docker API 只读权限）。这是主机级采集权限，生产如需进一步收紧应使用限制接口的 Docker socket 代理。只采集显式标记为 `logs.collect=true` 且 system 为 `our` / `neopm-ai` 的应用容器，不采集日志平台自身。

## 3. 分别启动两个应用

AI 项目根目录：

```sh
docker compose config --quiet
docker compose up -d --build
docker compose ps
docker compose logs --tail=100 backend worker maintenance
```

默认入口为 `http://127.0.0.1:18081`。AI 数据库、Redis 不发布宿主端口。迁移容器必须成功退出后 Web 与 Worker 才启动。`/health/` 是存活检查，并不代表模型、队列或数据库业务全部就绪。`maintenance` 每 60 秒回收超时任务和到期内容；不启动它时，worker 异常退出留下的运行中调用会一直占用该模型配置的并发槽位。

首次创建 AI 运维租户和管理员（交互密码不写入命令行）：

```sh
docker compose exec backend python manage.py shell
```

在 Django shell 中执行：

```python
from accounts.models import Tenant, User
from django.contrib.auth.password_validation import validate_password
from getpass import getpass
tenant, _ = Tenant.objects.get_or_create(name='运维租户')
password = getpass('管理员密码：')
validate_password(password)
User.objects.create_superuser(username='opsadmin', password=password, tenant=tenant)
```

已有同名管理员时不要重复创建；为已有普通运维账号授权可用 `python manage.py grant_ops 用户名`。不要使用本地开发账号文件当服务器凭据。

Our 项目根目录沿用原部署：

```sh
docker compose config --quiet
docker compose up -d --build
docker compose ps
docker compose logs --tail=50 app
```

Our 默认 Compose 的 app 已附加自身的采集标签与日志轮转。原 Jenkins 流水线无需额外 Compose 覆盖文件；如果沿用不可变 `APP_IMAGE`，必须构建并部署包含本次改动的新镜像，而不能只重启旧镜像。已有数据库初始化、迁移和密钥仍按 Our 原 README/Jenkins 流程执行，本文不替代它。

## 4. 页面与真实采集验收

登录 AI 前端 → 运行日志 → 日志系统：选择 **AI 系统** 或 **Our 业务系统**。每次只展示一个系统，切换时清空旧列表和详情；异常、关键词、级别、分类、服务、时间、请求号可筛选。集中查询展示最新 100 条，超限明确提示缩小范围，统计是本次返回计数而非完整总量。

触发 Our `/api/health`：应出现接收请求 → 开始健康检查 → 数据库检查通过 → 健康检查完成；数据库失败会记录检查数据库失败和 HTTP 503。触发 AI `/api/auth/me/` 或分析任务应在 AI 空间看到对应记录。允许数秒采集延迟。

可在服务器宿主机上运行验收脚本（只需 Python 3 标准库；密码交互输入）：

```sh
python3 scripts/check_central_logs.py --ai-url http://127.0.0.1:18081 --our-url http://127.0.0.1:18080
```

脚本触发真实 Our 健康检查与 AI 登录后请求，经过当前查询 API 等待新日志，并交叉检索两个 request ID，确认不会返回另一系统记录。它不向 Loki 人工写入假日志，不调用外部模型。需两个应用健康且集中采集已就绪。

验收至少包括：新请求可见；系统切换不混入；关键词可搜索步骤；异常可定位失败阶段；重启采集器后继续采集；停止 Loki 后两个业务应用仍能处理请求、日志页明确不可读，恢复后可查询；普通业务账号无法读取其他系统日志。后两项需按实际部署安排执行，勿在生产业务高峰停止组件。

## 5. 日志范围与故障定位

- Our 本次记录启动、接收请求/登录跳转、框架捕获异常、健康检查、照片处理、定时提醒推送阶段；未给每个现有功能补齐成功/失败全链路。请求正文、Cookie、认证头、私人照片文本与异常原文不由新日志器采集。现有非 JSON stdout/stderr 仍按原行采集；其他旧日志的内容规范需逐步治理。
- AI 控制台输出保留阶段及脱敏请求/响应。Docker 示例关闭文件与数据库日志索引，当前集中页从 Loki 查询；本地未配集中来源时继续原数据库日志页。
- 两套 Loki tenant 是存储空间，与 AI 业务租户字段不同。共享底层实例仍共享容量和可用性，不是物理故障隔离；不宣称零丢失审计。
- Loki 默认保留 14 天；Docker 各应用本地轮转为 10MiB × 3 文件；两者分别生效。SQLite/AI 数据库中的旧日志不会自动导入 Loki。
- 若系统选项缺失：检查账号 `grant_ops`、`OPS_LOG_SYSTEMS`，重启后端读取新配置。
- 若查询 503：检查 Loki 内网、Alloy 写入错误及配置版本，不是“没有匹配日志”。
- 若结果为空：检查所选系统/时间/AI 租户、应用是否更新镜像、容器标签是否完整、stdout 是否产生新行；先用 `docker compose logs app` / `logs backend worker` 确认源头。
- Our 的 tenant_mode 为 independent，不能用 AI 租户筛选其数据；以后要按 Our 共同空间隔离，必须在 Our 内建立自己的授权方案。

## 官方依据

[Alloy Docker 采集](https://grafana.com/docs/alloy/latest/reference/components/loki/loki.source.docker/)、[固定写入空间](https://grafana.com/docs/alloy/latest/reference/components/loki/loki.process/#stagetenant)、[Loki 空间隔离](https://grafana.com/docs/loki/latest/operations/multi-tenancy/)、[Loki 查询 API](https://grafana.com/docs/loki/latest/reference/loki-http-api/)、[Next.js instrumentation](https://nextjs.org/docs/app/api-reference/file-conventions/instrumentation)。

## Jenkins 分开发布 AI 后端与前端

两个 AI 项目现在各有根 Jenkinsfile，服务器本机 Docker 构建和发布说明见 [JENKINS.md](JENKINS.md)。首次后端 Job 可启用 INITIALIZE_OBSERVABILITY 校验/启动日志设施，备份后迁移并部署 Web/Worker；再发布独立前端 Job。原有 Our Jenkinsfile 继续沿用。

该方式后端项目名仍为 neopm-ai，前端独立项目名为 neopm-ai-web，通过后端网络通信。旧联合部署需先停止旧 frontend 释放端口，不删除卷。之后不要再运行根 Compose 的无服务名 up，以免创建第二个前端或使用默认实验镜像；具体服务维护与恢复命令见 Jenkins 文档。

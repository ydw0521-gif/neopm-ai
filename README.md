# neopm_ai · 独立 AI 服务

> 同机 Docker 部署现优先使用[Docker 日志来源](docs/DOCKER_LOG_SOURCES.md)：页面选择项目/容器即可，无需配置文件目录。

> 2026-10-20 新增[文件目录日志来源](docs/FILE_LOG_SOURCES.md)。可在页面配置各系统目录，无需业务容器采集标签或 Loki。

从 `neopm_server/ai` 拆分的独立 Django 后端，前端位于同级 `neopm_ai_web`。本服务无需原业务项目即可启动、迁移和运行文本 / 文件分析，默认端口 8010。

## 已有能力

- 通用 Chat Completions 模型配置、加密 API Key、场景绑定、连接测试及调用用量。
- 合同信息提取、项目资料总结，支持文本及 TXT、文字型 PDF、DOCX。
- 异步任务、来源校验、幂等、取消、有限重试、额度、并发限制及到期清理。
- 独立用户、租户、JWT 登录及权限；不复用原系统签名密钥，不接受原系统 JWT 作为本服务身份。

原业务对象自动读取尚未接入：`source_type/source_id/attachment_ids` 保留协议位置，但默认明确拒绝。项目总结目前可提交项目资料文本或文件。业务系统接入契约见 [INTEGRATION.md](docs/INTEGRATION.md)。

## 本地运行（Windows / Python 3.10）

本次交付已准备 `.venv`、独立 Python 运行时及本地 SQLite 数据库，不使用原项目路径。

```powershell
.venv/Scripts/python.exe -B scripts/init_local.py
.venv/Scripts/python.exe -B manage.py migrate
.venv/Scripts/python.exe -B manage.py bootstrap_admin
.venv/Scripts/python.exe -B manage.py runserver 127.0.0.1:8010 --noreload
```

`bootstrap_admin` 不覆盖已有账号，不提供固定默认密码。首次交付生成的本地管理员凭证存于忽略的 `.local/admin_credentials.json`，只供本机查看；需要新账号时使用管理后台。此文件不是部署配置，不应共享。

本地私有配置在 `.local/settings.json`，自动生成独立 Django 和 Fernet 密钥，初始 `AI_ENABLED=false`。实际分析前：

1. 设置 `AI_ALLOWED_MODEL_HOSTS` 为服务域名（逗号分隔，不含协议和路径）。
2. 将 `AI_ENABLED` 改为 `true`，重启 Web 和 worker。
3. 在前端模型配置页填入 HTTPS 基础地址、模型名及客户 API Key，再将场景绑定到配置。
4. 启动 Redis 与 worker，或仅用于本地单人联调时显式开启下述同步模式。

支持思考模式的服务（例如当前 DeepSeek）可能默认先生成思考内容，占用输出预算。模型配置可选择“关闭思考”并启用“JSON 输出模式”（需服务支持），合同提取建议先用 4096 输出 Token 验证。默认选项不向其他兼容服务发送扩展参数。截断、思考无最终答案与空答案分别显示错误，失败响应中的有效 Token 用量也会记录。连接测试使用固定最小 JSON 请求，并遵循所配置输出预算。

正常异步模式（另一个终端，Windows 使用 solo）：

```powershell
.venv/Scripts/python.exe -B -m celery -A config worker --pool=solo --loglevel=info
```

无 Redis 的本地同步联调模式会在请求中执行模型调用，不适合长任务或生产，取消也无法及时响应；仍需真实模型配置：

```powershell
$env:CELERY_TASK_ALWAYS_EAGER='true'
$env:CELERY_BROKER_URL='memory://'
.venv/Scripts/python.exe -B manage.py runserver 127.0.0.1:8010 --noreload
```

本机 AI 服务已切换到 PostgreSQL 16（`127.0.0.1:5434`，独立数据库/账号 `neopm_ai`）并启用 pgvector，连接配置保存在忽略的 `.local/settings.json`。默认数据库引擎为 PostgreSQL；SQLite 仅供显式隔离验证或历史数据迁移。迁移与验证记录见 [POSTGRES_LOCAL.md](docs/POSTGRES_LOCAL.md)。生产连接参数见 `.env.example`，Django 不会自动读取 `.env`。

新机器安装：创建 Python 3.10 虚拟环境，`python -m pip install -r requirements.txt`。依赖沿用拆分前的验证基线，本次未进行框架升级。

## API 与前端

- `GET /health/`：无需登录的存活探针，不证明队列或模型就绪。
- `POST /api/auth/token/`：本服务账号换取 JWT；`POST /api/auth/token/refresh/` 刷新。
- `GET /api/auth/me/`：当前用户与租户信息。
- `/api/ai/`：配置、场景、任务、取消 / 重试、结果及用量；完整接口见 [API.md](docs/API.md)。

前端开发代理把 `/api` 转发到 8010；生产示例使用同源 Nginx 代理，不要求开放跨域。页面不会读取后端加密密钥。

## 测试与维护

```powershell
.venv/Scripts/python.exe -B -m django test ai.tests.test_module ai.tests.test_response_options --settings=ai.tests.settings --noinput
.venv/Scripts/python.exe -B manage.py test accounts --settings=config.test_settings --noinput
.venv/Scripts/python.exe -B manage.py makemigrations --check --dry-run
.venv/Scripts/python.exe -B manage.py ai_maintenance
```

原 66 项测试使用最小业务替身验证 AI 权限和执行规则，不能视为已对接原业务系统。独立账号与 API 测试使用本服务真实账号模型、内存 SQLite 和模拟模型响应。

部署时由根 `compose.yaml` 的 `maintenance` 服务每分钟执行 `ai_maintenance --watch` 回收超时任务和到期内容；未启动该服务时须自行安排 cron 或 Celery Beat，否则 worker 异常退出留下的运行中调用会永久占用模型配置的并发槽位。手工单次执行仍使用 `manage.py ai_maintenance`。模型请求、正文及完整密钥不写入普通日志；输入与 API Key 加密，结果 JSON 尚未做应用层加密。真实服务商、PostgreSQL 并发和生产部署需分别验收。

## 文档

- [当前独立架构](docs/ARCHITECTURE.md)
- [业务接入契约](docs/INTEGRATION.md)
- [上传合同自动填单后端、接口及实际接入边界](docs/CONTRACT_AUTOFILL_BACKEND.md)
- [拆分及原项目恢复记录](docs/EXTRACTION.md)
- [总体目标设计](ai/docs/TARGET_ARCHITECTURE.md)
- [原需求及历史记录](ai/docs/REQUIREMENTS.md)、[修改日志](ai/docs/CHANGELOG.md)、[测试用例](ai/docs/TEST_CASES.md)

`ai/docs` 保留模块开发历史，其中嵌入式部署、原系统 JWT 和 `core` 直接读取描述仅适用于拆分前版本。当前部署与使用方式以本 README 和根 `docs` 为准。
# 运维日志

新增运行日志页面与顶栏全局租户切换。先执行 `python manage.py migrate`；超级管理员可直接使用，其他统一运维账号执行 `python manage.py grant_ops 用户名` 授权。默认每进程 JSONL 文件位于 `.local/logs`，搜索索引保存至数据库。请安排每日执行 `python manage.py ops_cleanup_logs`，默认保留 14 天。权限、接口和配置见 [运行日志文档](docs/OPERATIONS_LOGS.md)。

# 合同结果人工确认

合同提取 v3 对字段差异标记待确认，不因一项与原文表述不同丢弃整份结果。客户可勾选、编辑后生成待填数据；真正失败显示中文原因与建议。规则、数据边界及测试见 [合同确认文档](docs/CONTRACT_REVIEW.md)。

# 业务流程与 Docker 集中日志

运行日志默认展示业务流程，能查看文件解析、模型调用和整理结果等步骤及失败位置，详情支持流程时间线。多个 Docker 系统的集中采集架构、标准输出配置和参考 Compose 见 [CENTRAL_LOGGING.md](docs/CENTRAL_LOGGING.md)。未配置集中来源时查询 AI 自身索引；按部署配置可分别查询 AI/Our 的 Loki 日志。代码已实现，本机尚未运行真实 Docker 采集。

## 同机部署 AI 与 Our，按系统分别查看日志

新增根 `Dockerfile` / `compose.yaml`，前端从同级 `neopm_ai_web` 构建。两个应用独立部署，Alloy/Loki 为单独的日志基础设施 Compose；两条采集管道和 Loki 空间隔离，前端“日志系统”切换查询。无需部署 Grafana；未配置集中来源的本地环境继续原 AI 数据库日志页。

服务器目录、环境变量、首次管理员、启动顺序与真实采集验收见 [DEPLOY_TWO_SYSTEMS.md](docs/DEPLOY_TWO_SYSTEMS.md)。本地无 Docker，当前配置尚须目标服务器验证。测试日志不需要启用模型或配置模型 API Key。

## Jenkins 发布

根目录新增 [Jenkinsfile](Jenkinsfile)，沿用服务器本机 Docker 发布；前端项目使用自己的 Jenkinsfile。部署目录默认 /opt/apps/neopm_ai，生产 .env 由服务器预先配置，流水线不覆盖。后端先在镜像内隔离测试，再备份数据库、迁移并更新 Web/Worker；首次可选初始化 Alloy/Loki。节点标签、生产分支、首次发布顺序和失败恢复见 [JENKINS.md](docs/JENKINS.md)。本机尚未运行真实 Jenkins/Docker。

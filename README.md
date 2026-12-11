# neopm_ai · AI 服务后端

## 使用许可：禁止商用

本项目公开源码，采用 [PolyForm Noncommercial License 1.0.0](LICENSE)，仅允许该许可证范围内的非商业使用，例如个人学习、研究和非商业实验。

未经著作权人另行书面授权，不得将本项目用于商业目的，包括商业产品、收费服务、商业托管或面向商业业务的企业内部部署。需要商业授权，请通过 [GitHub 仓库](https://github.com/ydw0521-gif/neopm-ai) 联系维护者。

复制、修改或分发时，须遵守许可证并保留 [版权声明](NOTICE)。第三方依赖仍受各自许可证约束。具体权利与义务以 [LICENSE](LICENSE) 正文为准。

仪表盘支持导出布局、图表配置和 SQL 的 JSON 模板，供相同表结构的目标系统使用自己的数据库连接查询展示。入口在仪表盘“导出仪表盘”，接口与导入约定见 [仪表盘导出格式](docs/仪表盘导出格式.md)。需同时更新前后端，无新增数据库迁移。

本文迁移清单与部署检查说明核对日期：2026-12-04。历史迁移编号仅用于说明旧库升级关系，当前文件及执行方式以以下清单为准。

## 本地测试目录

测试代码、替身和测试配置统一保存在 `local_tests/`，已取消 Git 跟踪，并从 Docker 构建上下文排除。本地已有文件保留；新克隆仓库不包含这些文件，需要另行复制该目录才能运行测试。后续新增测试及冒烟脚本也放在该目录。

```sh
python manage.py test local_tests.accounts --settings=local_tests.settings.test_settings --noinput
python manage.py test local_tests.ai --settings=local_tests.ai.settings --noinput
python manage.py test local_tests.contracts --settings=local_tests.settings.contract_test_settings --noinput
# 已安装 Docling SDK 的本地环境：
HF_HUB_OFFLINE=1 python local_tests/smoke/docling_smoke.py
```

`local_tests/settings/` 保存独立账号、合同与隔离 PostgreSQL 测试配置；`local_tests/ai/settings.py` 保存旧模块替身配置。Jenkins 仅构建镜像，并使用隔离 SQLite 配置执行 Django 系统及迁移检查，不执行本地测试或 Docling 冒烟；部署日志不代表测试通过。

独立 Django 服务，配套前端为同级项目 [neopm_ai_web](../neopm_ai_web/README.md)。生产部署使用同一台 Linux 服务器上的 Docker，支持 Jenkins 发布或 SSH 手动部署，前后端分别发布。

想了解系统功能及其实现，先阅读 [业务逻辑与技术流程](docs/业务逻辑与技术流程.md)：涵盖账号权限、系统接入、Agent、合同与项目分析、自定义场景、知识库、企业微信、日志告警，以及数据存储、状态流转和技术实现。

部署方式：[手动 Docker 部署（无需 Jenkins）](#manual-deploy) · [Jenkins 部署](#jenkins-deploy)

## AI 数据库合并迁移

`ai/migrations/0001_consolidated.py` 合并了原 `0001` 至 `0018`，包含合并时有效的模型及 pgvector 初始化，不再创建随后删除的 `ContractDraft` 和 `Simulation*` 表。

原 18 个迁移文件已删除；合并后新增 `0002_knowledgebase_access_mode_and_more.py`，用于知识库及文档的角色授权。合并文件保留 `replaces` 声明，以识别现有数据库中的旧迁移记录；不要删除这些数据库记录。

新库自动执行合并迁移及后续增量迁移；已完成旧 `0018` 的数据库不会重复建表，仍会执行尚未应用的后续增量迁移。部署继续执行 `python manage.py migrate --noinput`，无需清空数据库或使用 `--fake`。只完成部分旧迁移的其他环境，必须先使用旧版本升级到 `0018`，再部署本版本。

本地迁移验证脚本为 `local_tests/verify_consolidated_migration.py`，使用临时 SQLite 数据库验证空库初始化及全部旧迁移已完成的数据库升级；不覆盖 PostgreSQL 的 pgvector 实际安装。

## Accounts 数据库合并迁移

`accounts/migrations/0001_consolidated.py` 合并原 `0001` 至 `0006`，涵盖用户、租户、接入身份、聊天渠道及投递记录，保留 Django 认证依赖、索引和约束。原 6 个文件已删除；合并后新增 `0002_require_password_change.py`（首次改密状态）和 `0003_identitysource_identitytenantbinding_localrole_and_more.py`（身份来源、租户绑定、本地角色及相关身份字段和约束）。合并文件通过 `replaces` 识别旧库迁移记录，不要清除这些记录。

新库和已完成原 `0006` 的旧库均执行正常的 `python manage.py migrate --noinput`。仅完成部分旧迁移的环境，需要先用旧版本升级至 `0006`。本地验证脚本位于 `local_tests/verify_accounts_migration.py`，测试代码和数据库样本均不纳入 Git。

### 当前迁移文件清单

以下不含各目录的 `__init__.py`；合并并不意味着后续功能不再新增迁移文件。

| 应用 | 当前迁移文件（按执行顺序） |
| --- | --- |
| `ai` | `0001_consolidated.py` → `0002_knowledgebase_access_mode_and_more.py` |
| `accounts` | `0001_consolidated.py` → `0002_require_password_change.py` → `0003_identitysource_identitytenantbinding_localrole_and_more.py` |
| `ops` | `0001_initial.py` → `0002_monitoring_alerts.py` → `0003_filelogsource.py` → `0004_dockerlogsource.py` → `0005_retire_file_log_source.py` |

部署前备份数据库，再执行 `python manage.py migrate --noinput`；可用 `python manage.py showmigrations accounts ai ops` 查看实际应用状态，用 `python manage.py migrate --plan` 查看待执行计划。不要按历史功能章节中的旧编号单独执行迁移，也不要直接删除数据库的迁移记录。Django 自带应用另有自己的迁移文件，不在此清单中。

## 当前功能与边界

- AI 业务助手：对话、上传合同、合同信息提取与结果查询。
- 合同提取和项目资料总结：支持文本、TXT、文字型 PDF、DOCX，提供异步任务、取消、重试及结果查看。
- 知识库：资料解析、分段规则、Embedding 配置、版本发布和检索。
- 模型与场景管理：模型服务域名、加密 API Key、连接测试、租户默认模型和用量统计。
- 独立账号、租户和 JWT 权限；运维账号可按授权切换租户。
- 日志与告警：AI 自身运行日志、业务流程、同机 Docker 容器日志、告警规则及告警确认。
- 文本模型主备切换、任务延迟重试、Redis 熔断及健康探测；Embedding 不参与文本模型容灾。
- 智能问数与个人看板：只读 PostgreSQL 数据源、结构同步、查询结果、图表及页签布局。
- 同机附件读取：通过 `attachment_paths` 从按租户配置的只读目录解析附件。

身份来源与文档权限支持本地角色及外部 PostgreSQL 只读目录，详见 [身份来源与知识库授权](docs/身份来源与知识库授权.md)。外部模式复用系统接入凭证，由可信客户后端声明身份并在原目录复核，不提供浏览器单点登录。

默认没有接入原业务系统的登录、项目/合同数据读取及正式合同保存接口。合同分析返回结构化结果，核对和正式保存由调用方业务系统完成；扫描件需先完成 OCR。模型调用与知识库向量化需要自行配置服务商，部署不会自动带入开发机的模型配置或凭证。

## 自定义业务场景

在「场景设置」为当前租户选定默认文本模型，然后新增场景。场景包含唯一标识、名称、分析要求和输出字段。字段包含 API 字段名、显示名称、类型和取值说明。内置合同和项目场景继续提供原有结构，Embedding 单独配置。

运维超级管理员（包括 `opsadmin`）可在运维租户直接选择业务连接数据源中已同步并启用的业务表，勾选主表及明细字段，预览导入并保存、编辑场景，无需先绑定原系统身份目录。导入仅读取表结构，不要求 `app_list`、合同配置表或固定的 ID、名称、租户字段。字段类型根据数据库类型生成；必填、关联资料、明细参数名和新增接口由用户配置。保存后的提取、确认及接口载荷均使用场景字段定义。业务任务执行继续使用外部用户的真实租户身份。

`GET /api/ai/workflow/forms/?connection_id=…` 返回可选业务表及字段元数据。`POST /api/ai/workflow/import/` 使用 `connection_id`、`table`、`columns` 和可选的 `details`（每项包含 `table`、`columns`、`key`、可选 `label`）；不再接收固定表单的 `app_id` 或 `contract_category_id`。旧场景中已保存的字段和执行映射继续可用，重新导入时需选择业务表。

业务后端使用现有任务接口，提交自定义场景标识、文本或附件及幂等键，无需提交模型 ID。例如提交 {"scenario":"inspection_summary","text":"本周完成现场巡检，发现两处隐患。","idempotency_key":"inspection-001"}，按返回的任务 ID 查询结果。结果中的 JSON 键对应场景字段名，资料缺失的字段返回 null。任务保存提交时的字段定义，后续编辑场景不会改变历史结果。

同机附件可通过 `POST /api/ai/tasks/` 的 `attachment_paths` 参数读取，无需上传文件：

```json
{"scenario":"contract_autofill","idempotency_key":"contract-local-001","attachment_paths":["contracts/2026/example.pdf"]}
```

共享附件目录只需在 `.env` 配置两个路径，无需查询或填写租户 ID：

```dotenv
AI_ATTACHMENT_SOURCE=/data/attachments
AI_ATTACHMENT_ROOT=/mnt/source-attachments
```

仓库提供可选挂载配置 `deploy/compose.attachments.yml`，把宿主机 `AI_ATTACHMENT_SOURCE` 只读挂载到 backend 的 `/mnt/source-attachments`。例如上述请求读取服务器上的 `/data/attachments/contracts/2026/example.pdf`。宿主机目录必须已存在且容器用户有读取权限。Docker 命名卷也可手动挂载到同样的容器路径。

已有发布环境在部署目录执行 `docker compose -p neopm-ai --env-file .env --env-file .release.env -f compose.yaml -f deploy/compose.docker-logs.yml -f deploy/compose.attachments.yml up -d --no-build --no-deps backend`；新代码须先构建发布。当前发布脚本不会自动复制或加载附件覆盖文件，需要将文件放入部署目录，并在后续发布命令中持续包含它。根目录默认留空，不会自动扫描磁盘。

共享目录模式下，所有有分析提交权限的调用者均可读取根目录内的附件，不提供逐租户或逐附件隔离。仅开放允许共享的目录，源目录由可信系统维护，分析服务只读。若需多租户目录隔离，可选设 `AI_ATTACHMENT_ROOTS='{"7":"/mnt/source-attachments/tenant7"}'`；非空映射优先于统一根目录，未登记租户拒绝读取，不会回退到共享目录。逐附件业务授权应使用 `attachment_ids` 并实现业务适配器。

路径必须为使用 `/` 分隔的相对路径，不支持 URL、绝对路径、`..` 或符号链接。支持的类型及大小限制沿用上传附件；`attachment_paths`、上传文件和业务附件 ID 合计受文件数量上限约束。任务受理时由 backend 读取并解析文件、加密保存文字快照，worker 使用快照执行；本入口不要求 worker 挂载原附件目录。原文件后续变化不影响已受理任务，重试复用快照；重新读取请提交新幂等键。原系统负责源文件的存储和删除。

- 管理员通过 GET/PUT /api/ai/default-model/ 查看或设置默认模型，PUT 提交 configuration_id。
- 管理员通过 POST /api/ai/scenarios/ 新增场景，提交 scenario、name、instruction 和 output_fields。每个输出字段包含 key、label、type 和可选的 description。type 支持 string、number、boolean、string_list。
- 管理员通过 PATCH /api/ai/scenarios/{code}/ 编辑字段或停用场景。调用方可以通过 GET /api/ai/scenarios/ 查询场景和输出定义。

## 业务系统通过 API 接入

新版后端提供在线接口参考 `/api/docs/` 和可导入开发工具的 OpenAPI 3 JSON `/api/schema/`，覆盖 21 个外部业务接口操作。无需登录即可阅读规范；实际业务调用仍须认证及 scope 授权。页面资源随镜像部署，不依赖 CDN，也不保存真实密钥。页面仅展示文档，不在线执行请求。

API 错误统一返回 `result/code/message/client_msg/data/request_id/details`；字段校验信息位于 `details`，原有 `detail` 在适用时保留兼容。系统令牌端点 `/api/integration/token/` 保留原认证协议响应。成功响应保持原结构。

请求可携带有效 UUID 格式的 `X-Request-ID`，缺失或无效则服务端生成，响应头返回实际编号。错误正文同时返回该编号，日志和 Celery 任务携带关联；新建分析任务将来源编号保存到执行状态，维护重投仍沿用。它不代替 `idempotency_key` 或助手消息正文的 `request_id`。本次改动无需新增迁移或依赖，重新发布后端后生效。

接入方开发人员请先阅读 [对外接口接入指南](docs/对外接口接入指南.md)：包含系统认证、场景查询、任务提交与轮询、附件路径和上传、幂等重试、助手对话、知识检索、错误处理及 curl 示例。

管理员账号继续使用 `/api/auth/token/`。业务后端使用单独登记的 `client_id/client_secret`，通过 `/api/integration/token/` 换取 15 分钟系统令牌，再携带 `Authorization: Bearer <系统令牌>` 和 `X-External-User-Id` 调用分析、助手或知识检索接口；业务用户无需在 AI 服务注册或再次登录。系统令牌不能访问模型配置、运维或接入凭证管理接口。

系统凭证可按租户创建、轮换和停用，任务/对话按接入系统与外部用户隔离。频率、排队及并发保护使用 Redis 和 PostgreSQL 行锁；不设置每日调用量、Token 总量或费用上限，原 `call_limit` 仅保留兼容，已不阻断调用。Redis 不可用时 API 返回 503，不绕过限流。

完整请求示例、管理员操作、默认限流值及上线步骤见 [系统接入与接口保护](docs/PRD.md#system-integration-20261030)。本次仅新增后端管理 API，没有新增前端管理页面。

## 企业微信聊天入口

获准员工可以和机器人单聊发送文本，使用现有业务助手查询知识库或继续已有会话。渠道独立部署。接入云之家时可增加渠道适配器，复用现有 Agent API 和通用客户端。

1. 在企业微信保存 API 模式的长连接机器人，限制使用人员，取得 Bot ID 和 Secret。
2. 给目标租户登记企业微信专用 AI 系统接入凭证，开启 agent 权限。涉及知识库时另开 knowledge 权限，并发布对应资料。模型使用业务助手的现有配置。
3. 在独立 Python 环境执行 \`python -m pip install -r scripts/chat_gateway/requirements.txt\`。
4. 注入下表变量，执行 \`python scripts/chat_gateway/wecom.py\`。每个 Bot ID 运行一个接入进程。看到连接成功后，使用白名单成员在企业微信发消息测试。

拿不到测试员工 userid 时，在企业微信把机器人使用范围限定为测试员工，设置 Bot ID 和 Secret 后运行 \`python scripts/chat_gateway/wecom.py --discover-user\`。在机器人单聊里发送终端显示的验证码，终端会输出 userid 并退出。把得到的值填入 \`WECHAT_ALLOWED_USERS\`，再按正常方式启动。获取 ID 时请停止该机器人的其他长连接进程。

| 环境变量 | 设置 |
| --- | --- |
| WECHAT_BOT_ID / WECHAT_BOT_SECRET | 企业微信机器人凭证 |
| WECHAT_ACCESS_MODE | 填 `platform` 时按企业微信机器人后台的使用范围放行。默认 `allowlist`，额外校验成员白名单 |
| WECHAT_ALLOWED_USERS | 仅在 `allowlist` 模式必填，成员 userid 用空格分隔 |
| NEOPM_AI_URL | AI 后端基地址，使用 HTTPS。本机可用 http://127.0.0.1:8010 |
| NEOPM_AI_CLIENT_ID / NEOPM_AI_CLIENT_SECRET | AI 系统接入凭证 |
| NEOPM_CHAT_RECEIPTS_DB | 本地持久 SQLite 路径，父目录须已存在。保存七天的消息去重记录 |

进程需要能访问企业微信长连接和 AI 后端。环境变量由运行环境注入。本版本支持单聊文本及群内 @ 提问；普通群聊消息不处理。群消息需由企业微信回调路由至当前机器人，并在正文包含独立 @ 标记；只有 @、没有问题时忽略。同一员工在不同群与私聊中的 Agent 上下文隔离，成员白名单仍按真实 userid 校验。耗时操作需在渠道回复有效期内完成。进程中断时请重新发送消息。

### 通过管理台配置企业微信

1. 发布新后端并运行数据库迁移，然后发布新前端。使用超级管理员或有 `accounts.manage_integrations` 权限的账号进入「渠道接入」。
2. Docker 默认部署和 Jenkins 发布会自动启动 `channels` 常驻进程，镜像已包含渠道 SDK。在服务器 `.env` 设置 `NEOPM_AI_URL=https://实际后端域名`，使用与后端相同的数据库配置、`DJANGO_SECRET_KEY` 和 `AI_ENCRYPTION_KEY`。非 Docker 本地运行时，安装 `python -m pip install -c requirements.lock.txt -r scripts/chat_gateway/requirements.txt`，设置 `NEOPM_AI_URL` 后执行一次 `python manage.py run_chat_channels`。
3. 在「渠道接入」录入 Bot ID 和 Secret，选「按企业微信设置」或额外填写试点白名单，启用后等待「已连接」。AI 接入客户端自动创建。管理员可继续编辑或停用。
4. 用获准员工的企业微信单聊发一条消息，确认收到答案。迁移已有机器人时先退出旧的独立 `wecom.py` 进程。同一个 Bot ID 只运行一处。管理台新建渠道使用独立 AI 接入身份，原有会话不会自动迁移。

默认部署的渠道进程每 4 秒检查已提交的配置；保存并启用后自动建立连接，修改配置自动重连，停用后断开。进程异常退出由 Docker 自动重启，无需每次保存后执行命令。没有启用渠道时，进程保持待命。

管理台渠道的消息投递状态保存在同一 PostgreSQL 数据库，不依赖本地 SQLite 去重文件。本机开发可将 `NEOPM_AI_URL` 设置为 `http://127.0.0.1:8010`。

已有部署升级时，先在服务器 `.env` 配置 `NEOPM_AI_URL`，使用新镜像重新部署。若之前手动运行了独立机器人进程或容器，应先停止它，避免同一个 Bot ID 重复连接。可用以下命令查看状态：

```bash
docker compose ps channels
docker compose logs --tail=100 channels
```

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
| `channels` | 自动发现启用的渠道配置，维护企业微信连接并处理消息 |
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

## 3. 首次登录账号

首次部署时，迁移服务会在空用户库中自动创建「运维租户」及超级管理员：用户名 `opsadmin`，初始密码 `123456`。首次登录必须修改密码；修改前仅能查看当前账号及提交改密，不能访问业务、配置和运维接口。新密码遵循现有密码校验规则；修改成功后旧访问及刷新令牌失效。

已有任意用户时，初始化会跳过，不覆盖账号、密码或权限。后续发布不会重置管理员。需要手动补做空库初始化时，在后端容器执行 `python manage.py initialize_admin`；需要额外创建管理员时仍可使用交互式 `bootstrap_admin`。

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

### 3. 首次登录账号

部署脚本已通过迁移服务自动初始化空用户库。使用 `opsadmin / 123456` 登录前端，按页面要求修改密码后进入系统。已有用户库跳过初始化，继续使用原账号和密码。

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

README 维护当前功能和可执行部署步骤。[业务逻辑与技术流程](docs/业务逻辑与技术流程.md) 维护当前业务全貌、状态流转及代码实现索引，随功能变化直接更新对应章节。详细需求、接口、设计以及历史记录继续维护以下三个文件；后续在对应文件末尾追加带日期条目，冲突时以较新的条目为准。

- [PRD](docs/PRD.md)
- [修改记录](docs/修改记录.md)
- [测试记录](docs/测试记录.md)


## 渠道并发和多进程

管理台新建渠道的处理并发默认 8、消息容量默认 100，并发 API 可设置 1–64。容量包括正在处理和排队中的消息。同一员工顺序处理，不同员工并发执行。持久渠道在 240 秒本地恢复窗口内排队；独立脚本排队仍为 45 秒。容量已满时明确返回稍后重发。新增渠道默认每分钟写请求 600、读请求 1200、突发每秒 50。已有渠道沿用原有接入客户端限流。模型配置的最大并发仍需按实际服务能力调整。

可按机器人 ID 分片启动渠道服务。例如分别执行 python manage.py run_chat_channels --shard-count 2 --shard-index 0 和 python manage.py run_chat_channels --shard-count 2 --shard-index 1。各实例共用 PostgreSQL 中的渠道投递记录。所有实例使用同一 PostgreSQL 数据库、相同分片总数和不同分片序号。每个机器人持有独立 PostgreSQL 会话锁，避免重叠进程同时连接。同一机器人不能靠增加进程扩容，分片用于分担不同机器人的负载。改变分片总数时停掉旧实例再启动整组新实例。

管理台渠道先将消息、回复所需上下文和处理状态加密保存到 PostgreSQL，再确认收到。重启后恢复未完成记录，同一员工保持顺序；已保存答案只恢复发送。Agent 会话在提交问题前固定，恢复使用相同请求 ID，已受理但尚未完成的请求只等待原运行结果，不重新执行工具。投递状态包括 pending、processing、ready、sending、sent、failed、expired 和 send_unknown。sending 阶段中断或最终发送未确认时标记 send_unknown，不自动重发。当前使用从本服务接收起 240 秒的本地恢复窗口，平台可能更早拒绝过期回复；超时标记 expired，不继续自动回复。Agent 本身中断的运行不会自动重新执行有副作用的工具。正文和回复在终态一天后清除，去重及状态保留七天；维护进程也清理停用渠道记录。独立 wecom.py 入口仍使用 SQLite 去重，不具备这套恢复机制。上线前执行数据库迁移并重启 maintenance 和渠道进程；旧 SQLite 去重记录不导入，新流程从切换后的新消息开始记录。真实平台回复有效期和重连发送仍需联调验证。


## Web 与渠道吞吐配置

### 渠道容器运行

可使用 [渠道 Compose 覆盖文件](deploy/compose.channels.yml) 单独运行管理台渠道进程。渠道镜像需在当前后端镜像基础上安装 `scripts/chat_gateway/requirements.txt`（构建示例见上文）。把覆盖文件放到部署目录的 `deploy/` 下，在 `deploy/channels.env` 设置 `AI_CHANNELS_IMAGE` 为该渠道镜像标签、`NEOPM_AI_URL` 为实际后端 HTTPS 基地址，然后运行：

```bash
cd /opt/apps/neopm_ai
docker compose -p neopm-ai --env-file .env --env-file .release.env \
  --env-file deploy/channels.env -f compose.yaml -f deploy/compose.channels.yml \
  up -d --no-deps channels
docker compose -p neopm-ai --env-file .env --env-file .release.env \
  --env-file deploy/channels.env -f compose.yaml -f deploy/compose.channels.yml \
  logs --tail=50 channels
```

先确认数据库迁移和 backend 已就绪；该命令仅启动渠道容器，设置 `restart: unless-stopped`，不重建后端。渠道镜像独立固定版本，后续升级渠道代码时需重新构建对应镜像、更新 `AI_CHANNELS_IMAGE` 并再次执行上述启动命令；现有后端发布流水线不会自动升级该独立镜像。数据库中的渠道须启用且填写有效机器人凭证。

生产 Web 改为 Gunicorn gthread，默认 WEB_WORKERS=2、WEB_THREADS=16，即总计 32 个请求处理线程；可在部署 .env 调整。模型网络等待不再占满原来的两个同步 worker。该数字是请求并发容量，不等于每秒回复数；数据库需为这些线程和 worker、维护进程等预留连接。

新模型配置默认最大并发为 8，渠道与模型管理 API 的并发上限均为 64。迁移只修改字段定义和索引，不批量更改已有渠道、接入客户端或模型的并发值；已有值为 2 时需在管理台分别提高渠道与实际使用模型的配置。实际吞吐仍受模型服务商的并发、RPM/TPM 和耗时限制。提升到更高并发时应同时调整 Web 线程或扩展 Web 副本，并检查共享模型被其他业务占用的情况。普通系统接入客户端的新建默认并发仍为 2。

渠道有新消息或任务结束时立即唤醒调度器，仅按空闲槽位从数据库取每位员工最早的记录，空闲时每秒兜底检查。不再每秒加载整批消息和清理历史正文；保留期限清理由 maintenance 负责，须持续运行。


## 知识文档自动转换

知识库直接接收 DOCX、文字型 PDF、TXT 和 Markdown，无需用户先整理成 Markdown。处理流程为：保存加密原件 → 提取并转换为 Markdown → 按知识库分段规则切分 → Embedding → 等待人工发布。DOCX 保留可识别的标题层级、列表和普通表格；PDF 保留可提取文字、段落及页定位，复杂排版、图片和扫描件不保证还原，扫描件仍需外部 OCR。原有 Markdown/TXT 内容保留，不用大模型改写资料。

版本详情接口在转换完成后提供 content_format=markdown、markdown 和带位置的 segments，正文继续加密保存；原文件下载保持不变。新解析引擎参与版本指纹，旧已发布版本保持不变；如需应用新转换流程，在原文档上主动重建并检查结果后重新发布，不会自动发起付费向量重算。Word .doc、Excel 等其他格式当前不在支持范围。


## Docling SDK 试用（通过 Jenkins 发布）

Docling 直接作为本地 SDK 在现有知识库 worker 中执行，不新增服务。一次任务启动一个短生命周期 Python 子进程，执行结束释放 SDK 内存；默认 CPU、2 个推理线程、300 秒超时。原件及 Markdown 保持加密保存，并在 segments 中保留 SDK 结构化 JSON。当前切片位置是转换后 Markdown 的偏移，尚未把每个切片映射回原 PDF 页面坐标。

### 先试 Word

1. Jenkins 构建保留 `WITH_DOCLING=true`；无需勾选 `DOCLING_DOWNLOAD_MODELS`。镜像安装固定版本 Docling 及 CPU 版 Torch，流水线增加无网络 DOCX 标题、正文、表格及结构化 JSON 冒烟检查。
2. 在你维护的服务器部署 `.env` 中设置 `AI_KNOWLEDGE_PARSER=docling`，然后由 Jenkins 发布后端和 worker。已有 `.env` 不会被 `.env.example` 自动覆盖。默认 `basic` 保持原解析器；仅安装 SDK 不会自动切换。
3. 上传 DOCX 或重建一个未用于正式发布的测试版本，查看版本详情接口中的 `markdown` 和 `segments[].structure`，核对后再发布。TXT/MD 仍直接读取，不启动 SDK。

### 再试 PDF / OCR

PDF 版式分析需要本地模型。可在 Jenkins 勾选 `WITH_DOCLING=true` 和 `DOCLING_DOWNLOAD_MODELS=true`，构建阶段通过 `docling-tools models download --output-dir /opt/docling/models` 预下载到镜像。首次构建和镜像体积会增加，构建节点需能访问 PyTorch CPU wheel 源、PyPI 及模型下载源。运行时设置：

```dotenv
AI_KNOWLEDGE_PARSER=docling
AI_DOCLING_ARTIFACTS_PATH=/opt/docling/models
AI_DOCLING_OCR=false
AI_DOCLING_THREADS=2
AI_DOCLING_TIMEOUT=300
```

扫描件试用时把 `AI_DOCLING_OCR` 改为 `true`，使用本地 RapidOCR/ONNX CPU 引擎。也可预先准备同版本模型并自行挂载到容器，再配置对应路径。当前没有新增默认模型数据卷；不预下载、不挂载模型时，Word 可试用，PDF 会明确报模型未准备。

不配置外部解析 API，不启用 Docling 远程服务及外部插件。运行时设置 Hugging Face 离线标志；缺少依赖、模型、超时或部分转换失败均记录失败，不悄悄退回基础解析，不把残缺结果发布。模型下载只应在明确的准备阶段进行。

`AI_KNOWLEDGE_PARSER=basic` 可恢复原解析路径；无需删除知识库。解析器、SDK 版本及 OCR 选项参与新版本指纹，旧已发布资料不会被自动重算。`WITH_DOCLING=false` 可构建不含 SDK 的镜像，此时 `.env` 必须使用 `basic`。本次无数据库迁移，未直接部署服务器。

本地单独安装可使用 `python -m pip install -r requirements.docling.txt`；Linux CPU 环境可先安装 Dockerfile 中固定的 CPU Torch wheels，避免引入 CUDA 依赖。验证命令为 `HF_HUB_OFFLINE=1 python local_tests/smoke/docling_smoke.py`（Windows 用环境变量语法设置）。该脚本使用临时生成的 Word，不需要真实文档、数据库或模型权重；PDF/OCR 效果仍需用准备好模型的环境和真实样本验证。


## 2026-11-25 · 模型容灾阶段一（历史记录）

本节记录当时的阶段状态；后续已实现 V1 主备切换及 Redis 熔断与健康恢复，以下“尚未实现”不代表当前代码状态。

已新增文本调用错误的发送阶段证据、独立安全切换白名单，以及 Retry-After 秒数/HTTP 日期解析。unknown=True 始终禁止重试或切换；网络错误只有 request_sent=False 才有安全切换资格，不扩大原 retryable 范围。AI_MAX_RETRY_WAIT 默认 30 秒，AI_AGENT_MAX_RETRY_WAIT 默认 5 秒，等待不得短于供应商要求。

当前仅完成公共决策及现有 Worker 的防提前重试保护：不超过 5 秒的等待在原调用事务和并发槽释放后进行；更长等待暂按原异常结束，不提前请求。持久化延迟重投、备用绑定、Agent 接入、Redis 熔断、健康恢复和日志隐私专项修复尚未实现，不能视为 V1 验收通过。没有新增迁移或依赖，Embedding 调用未接入容灾。


## 2026-11-25 · 模型容灾 V1 实施进度

模型容灾结构现已包含在 `ai/migrations/0001_consolidated.py` 中（原迁移 `0014_model_failover` 已合并删除）：DefaultAnalysisModel.fallback_configuration 使用 SET_NULL，主备不同检查约束；ModelConfiguration.capabilities；AnalysisTask.execution_state。没有增加依赖，没有恢复已停用的累计额度限制。

默认模型接口新增可选 fallback_configuration_id，null 清除，省略保留；变更主模型导致主备相同且未显式传备用时清除绑定。新任务按实际 default/scenario/explicit/sole_available 来源固定备用；原 configuration/input_hash 不变。历史 execution_state={} 继续原执行路径。人工重试创建新任务时重新选择，保持旧语义。

execution_state v1 固定字段：version、source、fallback_id、actual_id、counts（配置 ID 字符串到实际调用计数）、switched、reason、not_before（Unix 秒）、request_options（max_output_tokens/json_mode/thinking_mode）。主模型 ID 由任务 configuration 提供，不重复保存。调用计数在 invoke 原模型行锁事务内预留，与 CallAttempt 和 calls_used 同事务提交。一次新任务投递最多执行一次实际调用，等待写为 pending/retry_wait；not_before 阻止提前消息，running 状态阻止重复 Worker。延迟重投不重置 started_at、deadline 或预算；维护进程重新投递已到期的等待意图，执行中/unknown 不恢复重放。

安全错误独立于 retryable，unknown 优先停止；主备各最多 3 次、最多切换一次。超过 Retry-After 等待上限或任务剩余预算时，不截短供应商等待，可用合格备用则切换，否则失败。取消、权限、输出及本地并发错误不切换。实际调用仍使用原 invoke 的系统并发和 select_for_update；主备 calls_used 各计各的，未调用备用不增加计数。

capabilities 只接受 tools/tool_history/json_object/json_schema/thinking_enabled/thinking_disabled 三态 true/false/null，以及正整数或 null 的 context_chars。缺失即未知。context_chars 必须是服务明确保证的输入字符容量，不是 Token 换算估值，未知即拒绝自动切换。资格校验按当前工具/历史消息/JSON/思考参数及原输出上限要求进行，不删参数或截断内容。当前 provider 未发送 JSON Schema，因此声明该能力不代表新增严格 Schema 协议。

Agent 新会话保存 model_binding 于加密会话文档；旧会话不补绑。重试仅在当前 caller 内执行，默认同步退避上限 5 秒，保留 240 秒/8 步限制。首次切换后当前执行继续备用，不重新 agent.run，不重复成功工具；调用预算按当前模型请求重新开始。未实现崩溃后的 Agent 自动重放。

任务响应增加 original_configuration_id、actual_configuration_id、used_fallback、fallback_reason。仅成功结果显示实际生成配置与备用标记，失败不宣称备用生成。前端在现有默认设置、能力表单和结果详情展示，未新建页面。

模型日志不再输出完整输入、响应或供应商错误正文；任务/Agent/知识库 HTTP 交换屏蔽正文和查询参数。异常记录仍使用现有 safe_stack，只保留异常类型及文件/函数/行号，不记录异常消息或局部变量。业务持久化、工具事件与结果保持正常，不删除历史日志。

V1 阶段当时尚未实现 V2 Redis 熔断和自动健康探测；后续实现见下一节。本阶段记录不代表最终全功能验收。


## 2026-11-26 · Redis 熔断与健康恢复

本节更新此前“V2 尚未实现”的阶段记录：已实现 ai/circuit.py、Celery 健康探测任务，以及 ai_maintenance 的到期调度。没有新增迁移、依赖或调度框架。

默认启用 AI_CIRCUIT_ENABLED；连接复用 API_RATE_LIMIT_REDIS_URL，可用 AI_CIRCUIT_REDIS_URL 覆盖。键前缀 AI_CIRCUIT_KEY_PREFIX 默认 neopm:ai:circuit:。AI_CIRCUIT_WINDOW=60、AI_CIRCUIT_FAILURES=3、AI_CIRCUIT_MIN_SAMPLES=10、AI_CIRCUIT_FAILURE_PERCENT=50、AI_CIRCUIT_COOLDOWN=60；配置示例已写入 .env.example。维护进程默认每 60 秒调度，恢复要求一次有效探测成功。以上是初始参数，未做生产流量调优。

状态 Hash 与窗口 ZSET 按租户/配置隔离，Lua 使用 Redis TIME 原子清理窗口、统计、CallAttempt 去重及状态转换。失败去重 TTL 为 24 小时，窗口 TTL 为两倍窗口；OPEN 状态没有会自动恢复的 TTL。连续失败只计窗口内有效事件；本地并发、业务/输出错误、已确认未发送的异常不计入。供应商 unknown 可统计但不能触发当前请求重放。熔断日志带连续失败、样本数和失败率。

仅明确来自默认模型且已固定备用的新请求应用提前路由；没有备用/来源不明等请求保留原路由。备用 OPEN/HALF_OPEN 则拒绝使用，不递归。切换原因 circuit_open 与 safe_error:<code> 分开记录。普通成功和旧版本结果不能关闭 OPEN。Redis 操作异常只降级新增熔断，不绕过既有限流、身份、调用计数或并发控制；降级警告限频。

到期索引最多取 100 个候选，原子认领 HALF_OPEN 和 90 秒所有权租约，任务消息有效期 40 秒；探测连接/响应超时分别不超过 5/10 秒，不 sleep 等待。仅 Token 与状态版本匹配的探测能提交恢复；锁失效可重新认领，旧结果不能删新锁。探测失败/无合法 owner 均重新 OPEN 并保留后续机会。健康任务读取最多 20 条最近非健康调用寻找真实归属本租户的有效 owner，身份与原 analysis/agent scope、模型并发仍走 invoke，purpose=health_check 单独标识，不伪造账号；无合法 owner 不扣次数、不恢复。管理员手动连接测试在取得有效到期探测租约并验证响应成功后也可原子恢复。

自动探测固定最小输入、最多 128 输出 Token，通过现有响应解析才算成功，正常增加实际配置 calls_used 并保留 CallAttempt；不触发 fallback。文本探测成功只证明基础服务可用，不证明工具或结构化业务能力全部恢复。正在使用备用的执行不会因为主模型恢复而切回。Embedding 不参与统计、路由或探测。

边界：Redis 状态依赖现有 Redis 持久化与运维，未建立独立熔断数据库；普通 CI 默认跳过真实 Redis 专项，必须单独显式运行。已有 ops 告警基础设施保留，此次提供结构化事件，未配置新的主动通知规则。浏览器验收使用全量 API 替身，不代表生产供应商兼容性验证；未进行真实模型收费测试或生产部署。


## 数据源与智能问数

原生问数模块位于 `ai/insights/`，不依赖 SQLBot 服务或代码。首版支持 PostgreSQL 业务表。

发布时按现有流程安装依赖、执行 `python manage.py migrate --noinput`，再发布前端；问数基础数据库结构已纳入 `ai/migrations/0001_consolidated.py`（原 `0015`、`0016` 已合并删除），`0006_dataquestion_stage.py` 增加处理阶段。SQL 解析依赖固定为 `sqlglot==30.35.0`。未自动创建任何生产数据源，也未修改现有模型配置。

1. AI 配置管理员进入「数据源配置」，填写从**后端容器**可达的数据库地址、数据库名及专用只读账号。`127.0.0.1` 指后端容器自身。服务器同机的数据库可使用共享 Docker 网络别名，不需要开放公网端口。
2. 测试连接 / 获取 Schema，保存后点击“同步表结构”，搜索并勾选所需业务表，再同步所选表。单个数据源对应一个 Schema，不设固定的表数或字段总数上限；不收集业务数据样本或系统表、视图。重新同步只保留所选表，保留这些表已有的业务说明与启用状态。连接参数变更会清空原表结构，需要再次同步；规模较大时仍受数据库查询超时、请求大小和可用资源约束。
3. 管理参与查询的表，维护字段业务说明、金额单位、状态枚举和关联关系。可关联当前租户已有知识库，检索其已发布内容辅助解释业务口径。表结构检索复用现有关键词评分，业务知识复用现有向量检索；没有另建向量模型。
4. 「智能问数」选择数据源及模型，提问或继续追问。信息不足时澄清；查询后展示模型解读、统计口径、结果表格、基础柱状 / 折线图及 SQL。模型解读仅收到最多20行、有长度限制的预览；大结果会提示截断。

### 执行与数据边界

- 沿用现有身份、租户、AI 配置管理权限及 `agent` 接入 scope；对话按用户隔离。**尚未实现原业务系统行级/项目级数据权限映射**，只读账号仍可读取其获授的全部数据；普通业务用户上线前需要完成该对接或使用数据库侧已隔离的数据源。
- 数据库密码、问题和结果在数据库中加密；HTTP 诊断日志不采集问数接口正文。会话标题保存问题前100字用于列表展示。不要在问题中粘贴密码。
- AST 仅允许经过限制的单条 SELECT / 集合查询及常见统计函数；禁止修改数据的 CTE、系统表、未启用表、自定义函数、SELECT INTO、锁与递归 CTE。SQL 全部业务表限定 Schema，函数搜索路径仅 `pg_catalog`，数据库事务强制只读。
- 每个数据源最多两轮正在处理的问数，每个会话只允许一轮。生成查询仍使用模型配置的连接/响应超时；可选结果解读的连接和响应超时分别不超过5秒和20秒，且不改写模型配置。数据库查询完成后先加密保存结果，页面可在解读完成前展示结果。异常中断请求的并发占位最多10分钟；刷新状态时持久化超时状态，已有查询结果会保留，迟到响应不能覆盖终态。单次 SQL 限时10秒、锁等待1秒，最多返回200行、60列及约250KB的结果；单元格预览最多2000字符。
- 历史列表保留最近50个会话、每会话展示最近50轮；上下文使用最近4轮同版本查询。数据源更新/停用后隐藏旧结果；知识引用每次读取均复核。未配置自动删除历史问数内容的保留策略。
- 问数同步执行，未增加常驻服务、本地大模型或独立数据库。页面每2秒读取处理状态，展示检索、生成查询、执行查询、结果解读阶段及等待时间，处理中仍可手动刷新；单次浏览器连接等待最多15秒，发送连接中断后继续读取原请求状态，不自动重新发送计费请求。状态读取连续失败会提示手动刷新，保留请求编号供显式重试复用。问数各阶段日志归入业务日志，模型与问数使用相同请求编号，日志不记录问题、SQL或结果正文。
- 多数据库、SQL自动纠错及Agent/企业微信自动选用问数工具不在本次实现范围。仪表盘与当前结果CSV导出已实现。

### 验证

`python manage.py test local_tests.ai.test_insights --settings=local_tests.ai.settings --noinput` 验证查询安全、凭据、租户/归属、幂等、并发、元数据编辑、RAG调用、解读降级和历史失效。模型响应与业务查询由测试替身提供，不调用真实模型。真实 PostgreSQL 连接、表注释、聚合、只读会话、精确小数及截断另使用隔离临时实例验收。

### 手动 SQL 查询参数

`POST /api/ai/insights/sources/{id}/sql/` 接受 `sql` 以及三个可选整数参数：`max_rows`（默认200，范围1–10000）、`max_columns`（默认60，范围1–1000）、`timeout_seconds`（默认10秒，范围1–300秒）。页面留空时不发送该参数，后端使用默认值；这些参数仅作用于本次手动查询，智能问数和看板仍沿用原限制。GET 同一地址返回 `query_limits`，包含默认值和允许范围。

例如：`{"sql":"SELECT id FROM project","max_rows":500,"max_columns":100,"timeout_seconds":30}`。SQL 中更小的 LIMIT 会保留；列数超过所选上限时报错，不会静默删列。结果仍有约250KB总大小和单元格2000字符的截断限制，返回 `truncated` 提示。超时时间设置为数据库端 statement_timeout，不会关闭只读事务或表/函数校验；部署时代理和应用服务器超时应覆盖查询等待时间。


### 个人仪表盘

个人看板数据库结构已纳入 `ai/migrations/0001_consolidated.py`（原 `0017` 已合并删除），部署时先更新后端并执行数据库迁移，再发布前端。

- 在智能问数结果右上角点击“保存到仪表盘”，选择已有仪表盘或新建一个，填写卡片标题。保存当前SQL、图表类型、横轴和数值字段；仅已执行且仍有效的本人问数结果可保存。单个仪表盘最多20张卡片。
- 侧栏“仪表盘”可新建、修改名称和说明、删除仪表盘；卡片支持标题、半宽/整行、上下移动和移除。删除仪表盘会移除其中卡片，不删除原问数记录。
- 卡片展示保存时的缓存，可手动刷新单卡或全部。刷新重新校验并执行已保存SQL，不调用大模型；相对日期是否滚动取决于该SQL是否使用CURRENT_DATE等日期表达式，固化的日期字面量不会自动改写。
- SQL和结果加密保存，HTTP日志不采集仪表盘接口正文。仪表盘按现有租户及创建者隔离，当前为个人使用，不提供共享或发布功能，也未新增独立权限管理。
- 数据源停用或修订后隐藏旧结果并阻止刷新，需重新问数后保存卡片；知识引用同样复核。刷新失败保留上次成功数据及更新时间，并提示失败；不会把旧模型解读作为新数据解读。
- 刷新与智能问数共享数据源并发上限2。前端“刷新全部”逐卡请求，单次SQL仍限时10秒，最多200行、60列。首版未做定时刷新、统一筛选和拖拽布局。

专项验证：`python manage.py test local_tests.ai.test_dashboards local_tests.ai.test_insights --settings=local_tests.ai.settings --noinput`。

问数结果支持折线图、柱状图、饼图和横向条形图，保存至仪表盘后保留图形类型及所选字段。饼图按正数计算占比并合并同名分类；含负数或没有正数时提示切换图形，空值及零值不参与占比。条形图支持负数及分类滚动查看。


仪表盘支持从已有问数会话选择查询结果直接添加图表，以及使用 Tab 分组（每个仪表盘最多12个 Tab、共20张图表）。主区域和每个 Tab 均可放置多张图表；编辑卡片可调整半宽/整行及所在区域，排序在当前区域内生效。问数结果“保存到仪表盘”也可选择目标 Tab。Tab 名称和布局操作即时保存；删除 Tab 会把其中图表移回主区域，不删除查询。预览收起布局编辑操作。刷新全部仍更新所有区域的图表，不调用模型。

此功能需前后端同时更新，并在启动新版后端前执行 `python manage.py migrate --noinput`。页签结构已纳入 `ai/migrations/0001_consolidated.py`，原 `0018_dashboard_tabs` 已合并删除。已有图表默认保留在主区域。浏览器验收脚本应放在前端项目本地的 `local_tests/` 下；干净检出不包含本地测试脚本，不能将构建成功视为浏览器验收通过。


添加图表使用对话预览选择器：左侧搜索和选择问数对话，右侧预览其中的图表或数据表并勾选，支持多选。标题、图形和字段沿用原查询配置，无需重新填写；部分添加失败时保留已完成项，只重试剩余项。Tab 内容区域支持右下角拖动调整宽高，或通过“调整尺寸”设置，宽度为4–12格、高度为320–1400像素；每个 Tab 独立保存尺寸，重新打开和预览保留布局，小屏宽度自动适配。尺寸保存在已有 tabs JSON 中，无新增数据库迁移，但需同时更新前后端以启用尺寸校验与保存。


## 知识资料的组织范围

创建知识库时默认选择原系统的指定组织，可多选，并通过“是否包含下级组织”决定是否允许这些组织的下级组织用户访问；默认不包含。添加知识库文档时默认选择允许访问的角色，组织范围继承知识库。用户必须同时满足知识库组织范围和文档角色限制。已有资料的权限继续保留，编辑时不会自动扩大范围。

知识库目录上方提供“组织范围”下拉筛选，默认展示全部知识库。选择组织后，显示直接授权给该组织、授权给其上级且包含下级组织，以及全部组织共享的知识库。目录和详情同时显示配置的组织名称；此筛选表示组织访问范围，不新增知识库归属字段。筛选后新建知识库默认选中该组织，仍需确认后保存。筛选仅作用于管理页面展示，业务访问继续由后端权限校验。

身份与权限统一接入一个原系统的多租户身份目录。表单配置一次数据源及租户、用户、角色和组织表，不再填写固定的原系统租户 ID。租户表必配 `id`，可选 `name`；其他身份表必须映射 `tenant_id`。验证保存时检查所有映射字段并读取原系统租户列表，为各原系统租户登记内部数据分区。原系统的用户、角色、组织仍为只读查询，不复制定义；内部租户映射只用于隔离知识库等业务数据，不是另一套独立部署。知识库目录内依次提供“租户”“行政组织”下拉框：选择后重新加载该租户的组织、角色和资料，清空原组织筛选和弹窗，新建知识库写入所选租户。知识库页面的选择不修改顶栏的全局租户；普通业务账号仍限于自身租户。`GET /api/ai/knowledge/tenants/` 仅供知识库管理账号获取授权范围内的启用租户，也保留已有知识库的数据范围，避免更换身份目录后丢失管理入口；超级管理员可选择“平台知识库”维护平台资料，不迁移或合并旧数据。

平台操作手册等资料可由超级管理员在知识库设置中显式勾选“共享给所有租户”（`is_shared=true`）。已有知识库默认不共享，不会自动扩大授权。共享库不能设置租户角色或组织限制，已发布且继承权限的文档供全部租户检索、引用和下载；单独限制角色或组织的文档仍仅按原租户权限访问。共享资料由平台管理员维护，关闭共享、停用、删除或撤回发布后，业务检索及历史引用即时重新校验。共享索引使用所属范围的 Embedding 配置，调用身份仍为实际请求用户，不向客户返回平台模型凭证。

管理前端在当前标签页的 `sessionStorage` 仅保存 refresh token 和当前租户编号，access token 保持在内存中，不保存密码或用户资料。刷新页面时先换取 access token，再向服务端加载账号及权限；退出或 refresh token 失效会清理会话。临时网络或服务故障保留会话并允许重试。令牌有效期仍由后端控制（默认 refresh token 为 8 小时），不会因浏览器刷新自动延长。

新建来源省略 `external_tenant_id`，默认进入多租户模式，前端显式提交 `multi_tenant=true`。旧版配置通过“编辑配置 → 验证并保存”升级，已有租户映射、知识库和文档归属不变；刷新租户只补充新映射，不删除历史数据或自动恢复停用的映射。原系统新增租户后，可点击“刷新租户”；可信业务后端首次使用有效的新租户和用户时，也会在校验成功后登记该租户。单次同步最多读取 2000 个租户，超出返回明确错误，避免静默截断。

一个原系统接口凭证可服务该身份目录下的所有租户。业务调用必须由可信后端同时传 `X-External-Tenant-Id`（原系统租户 ID）和 `X-External-User-Id`，服务端复核用户属于所声明租户，绝不回退到运维租户。相同用户、角色和组织编号在不同租户内独立解释。浏览器普通用户不能声明其他租户或获取租户列表；管理员的 `Tenant-Id` 仍为内部数据分区 ID。旧版固定范围接口保留兼容，多租户模式不接受手动绑定或重新固定为一个租户。

知识库与文档支持独立的组织范围，和角色权限取交集。文档继承知识库的组织范围，或选择组织进一步收窄；文档不能扩大知识库的范围。指定组织默认只匹配本组织，可勾选“包含下级组织”，不会反向给上级或兄弟组织授权。文档列表、检索候选、引用、下载及历史引用均复核组织权限，超级管理员不受角色和组织阅读限制，普通业务账号仍严格复核授权。

在「身份与权限」的「编辑配置」中，从已有数据源选择组织表，映射 `id`、`tenant_id`、`name` 及可选 `parent_id`，并选择用户表的 `organization_id`。组织层级支持包含下级时必须配置 `parent_id`；组织编号重复、层级循环或身份目录异常会阻断查询。组织来自当前业务租户的外部目录，不接收浏览器声明的所属组织。未配置组织映射时不能保存指定组织授权。

组织策略的 API 字段为 `organization_policy`，例如 `{"mode":"restricted","organization_ids":["head-office"],"include_descendants":false}`。知识库支持 `all` / `restricted`，文档支持 `inherit` / `restricted`。已有数据默认维持原访问范围，需显式设置组织限制。已有租户映射可补充首次组织映射。更换已有身份表、组织映射、连接目标或身份范围时，界面显示受影响数量；确认后撤销旧外部身份和显式角色授权，清空指定组织范围，避免旧编号匹配新目录。仅改名称或连接密码保留授权。

发布前执行 `python manage.py migrate --noinput`，应用 `ai/migrations/0003_knowledge_organization_policy.py` 及 `ai/migrations/0004_knowledgebase_is_shared.py` 后再发布对应前端。本地验证使用受控目录响应，不替代真实客户数据库联调。

身份来源支持编辑、停用及删除。删除保留知识库、文档、历史账号和业务记录，撤销旧身份，停用关联接口凭证，并清除连接密文；可重新添加身份来源。管理页面展示文档配置元数据，普通管理账号未获阅读权限时只能调整授权，不能查看正文；超级管理员可直接阅读和管理。部署本次变更需执行 `python manage.py migrate --noinput`，新增 `accounts/0004_identity_source_lifecycle` 及 `accounts/0005_identitysource_multi_tenant`。

身份来源的连接密码统一在关联数据源中维护，每次查询使用该数据源的最新密码；身份页面不再提供独立密码入口。连接目标发生变化需重新验证身份配置，数据源删除或停用后身份查询停止，不回退到旧连接快照。旧版未关联数据源的配置需通过编辑选择数据源后保存。

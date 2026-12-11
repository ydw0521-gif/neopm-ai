# 独立 AI 后端 · PRD

> 测试目录已统一迁移到本地忽略的 `local_tests/`；下文历史测试命令和 CI 流程可能为迁移前记录。当前目录、执行命令与 CI 检查范围以 README「本地测试目录」和 Jenkinsfile 为准。

> 维护约定：文档只维护本目录的 `PRD.md`、`修改记录.md`、`测试记录.md`。需求、设计、接口和部署约定写入 PRD；实现与修复写入修改记录；验证过程、结果、未验证事项写入测试记录。每次更新只在对应文件末尾追加带日期的条目，不新增专题文档，不覆盖旧记录；约定冲突时以较新的追加条目为准。

首次整合：2026-10-20。原有资料按主题归并；历史内容中的时间、环境、已实现与未验收边界保持原意。本次整合不代表新增功能完成或重新执行测试。

## 当前约定

- 后端、前端独立维护和发布，业务权限由后端核验。
- 日志仅保留 AI 自身索引与同机 Docker 来源；旧 Loki/外部文件读取方案已经清理。
- 日志模块专用测试与验收脚本已移除；历史验证记录保留在测试记录中。
- 本文后部标明“历史”或“候选”的章节用于追溯，不等于当前功能承诺。

## 内容导航

- [独立服务架构](#architecture)
- [统一业务助手](#agent)
- [知识库与 Embedding](#knowledge)
- [合同草稿与业务接入](#contracts)
- [合同结果人工确认](#contract-review)
- [本地合同模拟](#simulation)
- [接口约定](#api)
- [业务系统接入边界](#integration)
- [AI 自身运行日志](#logs)
- [日志编写规范](#writing-logs)
- [同机 Docker 日志来源](#docker-logs)
- [监控告警](#monitoring)
- [Jenkins 发布与恢复](#jenkins)
- [历史需求基线](#historical-requirements)
- [候选目标架构](#target-architecture)
- [历史实现架构](#historical-architecture)
- [历史架构图文字归档](#architecture-overview)

<a id="architecture"></a>

## 独立服务架构

整合来源：`docs/ARCHITECTURE.md`（原文件已并入本文）。

2026-10-15：后端 `neopm_ai` 与前端 `neopm_ai_web` 是独立目录及构建单元，不需要原项目代码或迁移。完整产品目标继续保存在 `PRD.md#target-architecture`。

```mermaid
flowchart LR
    Browser["Vue 前端 neopm_ai_web"] -->|"同源 /api"| API["独立 AI API / JWT"]
    API --> Account["accounts：本服务用户与租户"]
    API --> Service["AI 场景与任务服务"]
    Service --> Input["文本及文件解析"]
    Service --> Queue["Celery / 消息队列"]
    Queue --> Worker["独立 worker"]
    Worker --> Provider["通用 Chat Completions 适配器"]
    Provider <-->|HTTPS| External["客户配置的外部模型"]
    Service --> DB[("本服务数据库")]
    Worker --> DB
    Service -.-> Boundary["业务资料适配契约：默认未接入"]
    Boundary -.-> Business["原业务系统受控接口：后续对接"]
```

- 开发默认 SQLite，生产使用独立 PostgreSQL 数据库；不使用或修改原业务库。
- 本服务登录只认可本服务账号与签名密钥。原系统单点登录尚未接入，不能靠同名用户名或客户端 Tenant-Id 建立跨系统身份。
- 原业务资料适配接口未配置时失败关闭；手工文本和上传文件可以独立分析。
- 异步模式需要消息队列和 worker；可显式选择开发同步模式。真实模型服务未配置时不产生模拟分析结论。
- 核心分析、加密、额度、取消和清理逻辑复用拆分前实现。`ai/tests/host` 仅是测试替身，不会加载到生产应用。

<a id="agent"></a>

## 统一业务助手

整合来源：`docs/AGENT_ASSISTANT.md`（原文件已并入本文）。

2026-10-16。本轮实现常规工具调用 Agent：用户描述目标，由 Agno 根据模型返回选择工具并继续处理。没有引入拖拽编排平台。

#### 已实现

- 独立 AI 前端增加「AI 业务助手」，作为登录后默认页面；旧分析、配置和运维入口继续可用。
- 对话列表、历史、多轮消息，TXT/文字型 PDF/DOCX 上传，附件文字与会话正文加密保存。
- Agno 3.1.3 在现有 Django 请求中执行；不另起 AgentOS 服务，不要求部署另一套管理平台或 Agent UI。
- 自定义模型适配器逐次调用已有 `ai.services.invoke`，沿用模型配置、独立加密密钥、域名白名单、固定 IP 的 HTTPS、超时、额度、并发和调用记录。Agent 轮次允许工具调用，移除强制 JSON Object 输出；原分析接口仍严格要求最终文本。
- 工具支持读取当前会话附件、提交完整合同分析、查询进度、生成/读取/更新草稿、更新付款条款。模型看不到正式保存工具。
- 复用现有 Celery 分析任务；页面在任务处理中轮询业务接口，不重复调用模型。任务完成后，页面用稳定请求号自动让 Agent 继续生成草稿；用户离开页面后，原任务继续运行，返回对话可恢复。
- 草稿卡片支持字段编辑、授权候选选择、原文依据、待核对项和付款条款展示。用户补充付款条款可通过对话调用更新工具。
- 只有用户在卡片上明确确认，浏览器才提交具体草稿版本和预览哈希，复用原确认接口。模型不能靠输出 `confirm=true` 创建业务记录。

#### 工具代码组织

`ai/agent.py` 保留会话流程、模型适配与 Agent 运行；工具实现位于 `ai/agent_tools/`，按业务模块维护：

| 文件 | 职责 |
| --- | --- |
| `attachments.py` | 附件读取 |
| `contracts.py` | 合同分析、草稿读取与修改、付款条款修改 |
| `tasks.py` | 当前对话分析任务的进度查询 |
| `context.py` | 当前身份、租户、会话资料及关联对象校验和即时持久化 |
| `registry.py` | 显式注册各模块工具，统一运行检查、异常处理和执行记录 |
| `logging.py` | 每次工具调用的独立编号、开始与结束事件、任务/草稿关联及脱敏错误 |

新增项目、客户、审批等工具时，按功能增加对应模块类，声明 `labels` 中允许调用的方法并加入 `registry.TOOL_MODULES`。所有工具接收同一个 `ToolContext`，身份由服务端绑定；工具仍需调用原业务服务复核权限。注册器保留函数名称、文档和类型签名供 Agno 生成工具参数，且拒绝重名工具。

本次只整理现有7个工具，调用名称、参数、权限及正式保存边界保持一致；尚未新增项目、客户、审批能力。

#### Agent 工具调用日志

工具通过现有 `ops.events.emit` 写入运行日志：开始为 `agent.tool.started`，结束为 `agent.tool.succeeded` 或 `agent.tool.failed`；助手每轮还有 `agent.run.started/succeeded/failed`。这些事件纳入“业务处理”分类，可直接从现有日志页面按任务、请求或关键词追踪。

- `request_id` 是 HTTP 的服务端请求号（`X-Request-ID`）；`agent_run_id` 是发送消息时的幂等请求号，同一会话多轮可区分。`conversation_id` 标识会话，`tool_call_id` 是每次实际工具执行独立生成的编号，开始和结束共用。
- `tool_name`、`tool_module` 记录具体工具及模块。关联到分析任务时写入日志顶层 `task_id`；新建任务成功前尚无任务号，开始事件通过同一 `tool_call_id` 与结束事件关联。草稿工具关联其原分析任务，并记录 `draft_id`；附件工具记录当前会话的 `attachment_id`。
- 结束事件记录 `status`、`duration_ms`，失败补充 `error_code`、执行阶段和脱敏异常类型/调用栈。预期输入/权限错误使用 WARNING，内部或服务异常使用 ERROR。任务状态查询成功时，即使被查任务已经失败，工具仍记成功，另以 `task_status=failed` 表示分析状态。
- 会话中“工具处理记录”保留每次结束状态和关联编号。权限复核、会话租约或即时记录保存失败不会记成工具成功；已创建并登记的任务仍尽量保留关联。错误原文、工具完整参数、附件文字和草稿正文不写入这些工具事件，关联元数据不依赖诊断正文采集开关。
- 每个工具调用使用独立日志上下文，退出后恢复；下一个无关工具不会继承上一个分析任务号。工具内部创建任务等现有结构化日志也带会话、本轮和工具调用编号。

工具日志沿用现有文件轮转、数据库索引、权限与保留策略，无新增数据库表。当前生效的 Web/worker 需按开发或部署流程重启以加载新版代码；本轮不替换已有运行进程。

本轮在实际独立 AI 项目的 Python3.10.22 环境运行 AI107项及账号/运维/合同142项，共249项全部通过，包含新增9项日志回归。验证使用隔离测试数据库和受控模型响应，未调用真实模型、修改开发库或重启已有服务。

#### 接口

全部沿用本服务 JWT，租户取已认证身份；不接受原业务系统 JWT。

| 方法 | 路径（前缀 `/api/ai/agent/`） | 用途 |
| --- | --- | --- |
| GET | `options/` | 可用模型的名称、模型标识和文件能力，不返回密钥或地址 |
| GET / POST | `conversations/` | 最近50个自己的会话 / 新建会话 |
| GET / DELETE | `conversations/{uuid}/` | 读取 / 删除自己的非运行中会话 |
| POST | `conversations/{uuid}/messages/` | JSON 或 multipart：`request_id`、`message`、可选多个 `files` |
| PATCH | `conversations/{uuid}/drafts/{uuid}/` | 用户编辑已关联草稿 |
| POST | `conversations/{uuid}/drafts/{uuid}/confirm/` | 用户按最后预览的版本与哈希确认保存 |

普通用户可在自己租户启用且有凭证的模型中选择。已有 `business_agent` 场景绑定时遵守管理员绑定；合同分析优先使用 `contract_autofill` 自己的场景绑定。助手创建任务时使用完整填单场景，不改变原九字段提取接口。

#### 范围与运行限制

- 会话按创建者和租户隔离；工具只能访问当前会话登记的附件、任务和草稿。读取历史和调用工具时复核当前业务权限；权限失效不重发历史资料。
- 附件仅解析文字，原始二进制文件未在助手中长期保存或上传到原业务附件库。单次最多5个文件，单会话最多10个、累计60000字符，单消息8000字符，单会话60条消息。解析还受现有部署大小和文字限制约束。
- 每轮最多8次模型请求、8次工具调用，处理时间预算240秒；单次模型请求仍受配置连接/响应超时限制，预算不能撤回已发出的请求。会话运行租约900秒，异常退出后过期可再次操作。
- 重复发送相同请求号返回已有结果，不再次调用模型；相同请求号不同内容拒绝。工具创建任务后立即登记，模型随后失败也保留任务。保存结果未知时沿用原草稿防重及核对规则。
- 模型思考内容只在当前工具循环中续传，不保存到会话历史或显示。消息及附件文字在数据库中加密，标题和关联标识作为元数据保存；诊断日志正文沿用现有 `OPS_LOG_CAPTURE_CONTENT` 配置。
- `ai_maintenance` 清理超过 `AI_AGENT_RETENTION_DAYS`（默认7）天未更新且不在运行的会话；删除会话不删除其已创建的业务合同。任务、草稿和调用记录沿用各自保留规则。
- 当前回复采用一次请求返回完整结果，页面显示处理中；没有逐 Token 流式响应。

#### 业务接入边界

原系统合同业务适配器仍默认 `UnconnectedBackend`。文字提取、草稿及确认入口已接到助手，但真实客户/项目匹配、原系统身份交换、正式合同保存仍需实现业务适配器。未接通时页面明确提示且禁用创建，不能把隔离测试中成功建单解释为已连接客户系统。

可以访问前端 `/#agent` 使用完整后台布局，或 `/?embed=1#agent` 只显示助手及当前身份。此参数仅控制布局，不提供单点登录，也不扩大权限。实际嵌入还需按部署配置同源代理、Cookie/令牌及 iframe 策略；不通过 URL 传递模型密钥或业务 JWT。

#### 开发启用

在实际独立 AI 后端安装锁定依赖，备份独立开发数据库后执行 AI 迁移，再重启 Web/worker；前端正常重启开发服务或重新构建。没有新增模型凭证输入页面，不需要在 Agent 原型目录重复配置 API Key。

```powershell
# 在 neopm_ai 中执行，使用该项目自己的虚拟环境。
.venv/Scripts/python.exe -m pip install -r requirements.lock.txt -r ai/requirements.txt
.venv/Scripts/python.exe manage.py migrate ai
```

新增迁移 `0004_agentconversation` 只创建 AI 自有会话表。开发迁移和生产发布各按对应环境核实；本轮没有运行生产迁移、修改模型配置或调用真实模型。

#### 验证

隔离 Python 3.11 环境及实际项目 Python 3.10.22 环境：AI 模块107项、独立账号/运维及合同133项，共240项分别通过；其中新增助手相关16项。迁移模型一致性检查通过，Python 3.10 锁定依赖 dry-run 通过。

前端25项现有测试通过，生产构建通过。Edge 浏览器使用全部模拟 API 验证登录、对话、附件、自动续接、草稿编辑、用户确认、文本转义、移动布局、嵌入布局和退出。未读取真实账号或调用模型；截图中的合同为受控样例。

```powershell
python -m django test ai.tests --settings=ai.tests.settings --noinput
python -m django test accounts ops contract_tests --settings=config.contract_test_settings --noinput
python -m django makemigrations ai --settings=ai.tests.settings --check --dry-run --noinput
# neopm_ai_web：先运行前端验证服务，再指定 FRONTEND_URL。
npm run test:agent
```

#### 本地预览状态

本轮已安装实际独立 AI 后端的开发依赖，先备份并核验 `.local/ai.sqlite3`，再应用0003/0004两项 AI 迁移；未迁移原业务或生产数据库。新版开发后端为 `http://127.0.0.1:8011`，前端为 `http://127.0.0.1:5174`，使用现有独立 AI 账号登录。原8010/5173进程未被替换或停止，原工作进程仍按现有配置运行。

本次另外修复实际 `ai/scenarios.py` 中 `reasons = []a` 的单字符语法错误，保留其余内容并备份。源码基线、备份、同步清单和本地数据库备份位于原业务工作区被忽略的 `.local/agent-implementation/`；备份包含开发数据，不作为公开交付资料。不要直接重跑首次同步/迁移脚本覆盖后续修改。


#### 2026-10-19：知识库能力

新增第8个只读工具 `KnowledgeTools.search_knowledge`，位于 `ai/agent_tools/knowledge.py`，调用租户知识服务。系统手册、填写规则及内部制度问题优先检索；聊天附件不自动入库。管理员在前端“知识库”维护、处理及发布资料，普通用户通过原助手提问。

回答新增本轮检索资料卡片及鉴权原文查看。停用、版本替换和权限变化会使旧来源失效，后续模型历史不重发相关旧答案。管理权限为独立的 `ai.manage_knowledge`，不向模型暴露发布或管理工具。

Embedding 模型需单独配置，复用现有调用网关计量；本地已配置真实服务并跑通上传、向量化、发布与检索，但抽样验证不等于知识问答质量验收，阈值正式定值仍需验收集。完整操作、部署和限制见 [KNOWLEDGE.md](PRD.md#knowledge)。

<a id="knowledge"></a>

## 知识库与 Embedding

整合来源：`docs/KNOWLEDGE.md`（原文件已并入本文）。

2026-10-19。当前为已实现的独立 AI 服务功能。知识管理、检索、Agent 工具及来源展示已经接通。本地已配置真实 Embedding 服务（千问 AI 平台 `text-embedding-v4`，1024 维）并完成上传、向量化、发布和检索的真实链路验证；尚无系统性召回验收集，因此检索质量只做过抽样观察，不等于验收通过。

#### 使用入口

本地前端 `http://localhost:5173/#knowledge`，后端 `http://127.0.0.1:8010`。以本地管理员登录后，侧栏显示“知识库”，包含“文档资料”“检索测试”“Embedding 配置”。普通用户不显示管理菜单，但助手可检索本租户已发布的资料。

推荐顺序：

1. 在“Embedding 配置”填写服务名称、HTTPS 基础地址、模型、凭证、向量维度及额度限制。保存不调用模型；“测试连接”会明确确认后调用一次固定文本。
2. 新建知识库，选择对应 Embedding 配置。可暂不配置，但文档只能保存、解析和预览，向量化会明确报告 `embedding_required`，不能发布。
3. 上传 TXT、UTF-8 Markdown、文字型 PDF 或 DOCX，或编写文本。后台处理状态为 queued/running/ready/failed；ready 表示完成索引并等待发布。
4. 查看文档详情的解析正文和分段，点击“发布此版本”。未发布资料不会被用户检索。
5. 在“检索测试”输入问题查看命中片段；该入口不调用回答模型，但查询向量会消耗 Embedding 调用。页面上可直接临时调整返回片段数、语义/关键词阈值和语义权重看效果，确认后再点“保存为知识库默认”写回；不保存则只作用于本次检索。之后可在业务助手直接询问系统操作与业务规则。

更新时为同一文档上传新版本。新版本失败不会影响旧发布版本；发布携带预期的旧版本 ID，冲突返回409。停用知识库或文档立即阻止后续检索；删除立即清理源文件、解析正文及片段，保留不含正文的删除状态。聊天附件不会自动进入知识库。

#### 架构与存储

- 模块：`ai/knowledge/`；工具：`ai/agent_tools/knowledge.py` 中 `KnowledgeTools.search_knowledge`，注册到现有 Agno 工具循环。
- Agno 负责选择和运行工具；文档状态、授权、索引版本与模型调用使用本系统服务管理。没有启用另一套 AgentOS，也没有使用默认 Embedder 绕过现有网关。
- 新迁移 `ai.0006_knowledge` 创建 EmbeddingConfiguration、KnowledgeBase、KnowledgeDocument、KnowledgeVersion、KnowledgeChunk 六张表。原文件以 base64 后加密保存在 AI 版本表，解析正文及片段正文同样加密，不依赖原业务库或公开文件目录。
- PostgreSQL 迁移同时启用 pgvector，并建立带真实外键级联的 `ai_knowledge_vector`。向量与片段在同一个事务写入，索引全部完成后才标记 ready；发布指针独立控制可检索版本。部署数据库需要预装 pgvector 扩展文件并允许创建扩展，或由 DBA 提前启用。
- 当前 Compose PostgreSQL 镜像为 `pgvector/pgvector:pg17`，保留原 PostgreSQL 17 数据卷及配置约定；本轮没有拉取、启动或替换生产镜像。
- SQLite 本地开发使用持久 JSON 向量及精确余弦计算，不伪称已运行 pgvector。首版 PostgreSQL 同样使用精确距离排序，没有 ANN 索引；适用于小规模资料，默认每个检索模型范围最多10000片段，超限明确拒绝。
- 排名由语义距离与关键词信号加权。中文使用二元组匹配，英文使用单词匹配，不依赖默认英文全文分词；不是完整 BM25。`top_k`、语义/关键词阈值和语义权重已改为每个知识库独立可配（`KnowledgeBase` 字段），默认值即参数化前写死的 6、0.30、0.35、0.70，因此迁移后默认检索行为不变。多库同时检索时各库用自己的阈值过滤自己的候选，合并后按分数排序并按最大 `top_k` 截断。取值仍需拿真实手册评估确定。

限制：每文件10 MiB，解析文本10万字符，PDF100页、DOCX展开30 MiB，最多250个片段（默认每片最多700字，可设置100–4000字）；租户最多500个非删除文档版本。上限通过现有文件配置及 `AI_KNOWLEDGE_MAX_VERSIONS`、`AI_KNOWLEDGE_MAX_SEARCH_CHUNKS` 控制。首版不支持 OCR、网页抓取、部门/项目分权或私人知识库。

#### Embedding 配置与调用管理

EmbeddingConfiguration 关联独立的 `ModelConfiguration(protocol='embeddings')`，包含维度及批量条数。普通聊天配置列表、场景绑定、Agent 选择均排除 Embedding 协议，不能把向量模型当作对话模型。

服务需兼容 `POST {base_url}/embeddings`，接受 `model`、`input`、`dimensions` 和 `encoding_format=float`，返回按 `index` 对应的浮点向量。支持已启用服务域名的公网 HTTPS 443 地址；可在“服务域名管理”中添加或启停，实时生效，不需要修改配置文件或重启。常用服务商已预置，旧 `AI_ALLOWED_MODEL_HOSTS` 配置继续兼容，但当前租户的停用记录优先生效。使用固定 IP 连接及 TLS 主机验证，禁用凭证回显；没有默认服务商或内置密钥。

每次文档批量和查询向量调用都经过 `ai.services.invoke(..., embeddings=True)` 的额度、并发、超时及 CallAttempt，用途为 `knowledge_embedding`。校验响应条数、序号、维度、数值有限性、非零及响应大小。失败时仍保留有效 Token 用量；超时如实记录结果可能未知。Embedding 请求不采集文档或向量正文。

已用于文档版本的配置不能原地更换模型、地址和维度；新建配置并建立新文档版本。修改知识库选择只影响新上传和失败重试，已发布版本继续使用自己的索引模型。

#### 队列、恢复和部署

`CELERY_IMPORTS` 包含 `ai.knowledge.tasks`，摄取任务 `ai.knowledge.ingest` 固定进入 `knowledge` 队列。生产 Compose Worker 同时消费 `celery,knowledge`；已有只消费默认队列的旧进程不能处理知识任务，加载代码后需更新 Worker。

任务执行使用版本状态和运行 UUID 防重；30分钟租约限制迟到结果。解析、Embedding 在主写入事务之外执行，最终提交时重新核对身份、文档删除状态及租约。分段写入失败回滚全部片段。队列不可用显示失败，重试需管理员明确操作并提示可能再次计费。

可定期运行 `python manage.py knowledge_recover`，将超时运行或超过30分钟未处理的排队版本标记失败，不自动进行付费重试。管理员再从文档详情重试。

部署步骤：备份独立 AI 数据库 → 确认 PostgreSQL pgvector 条件 → `python manage.py migrate` → 更新后端及 Worker → 构建前端。首次迁移不会自动创建知识库、导入文件或调用模型。

#### 权限与来源

管理使用独立权限 `ai.manage_knowledge`，超级管理员默认可用；模型配置管理权限不自动授予知识管理。普通用户的只读工具使用 ToolContext 中的可信身份与租户，API 不接收模型给出的身份字段。Agent 检索固定使用知识库保存的检索参数，模型不能传入覆盖值；每次检索把生效的 `top_k` 和各库参数快照写入 `knowledge.search.succeeded`，便于复现“同样的问题昨天能召回今天召不回”。

有效检索范围在查询中限定租户、启用知识库、启用文档及其当前发布版本，不能先全库 top-k 再删除越权结果。返回前再次检查状态。向量和元数据不向客户端直接开放。引用显示为“参考资料（本轮检索）”，只使用服务端记录的命中标识，不把模型自拟链接当作来源。

助手保留每轮真实检索来源，显示名称、版本和可用位置；点击原文会重新鉴权。更新或停用后的旧片段接口返回404；后续模型历史排除引用失效资料的回答，页面也显示来源失效提示，避免重发旧答案正文。已经送达用户的内容无法撤回。原文接口使用 `private, no-store`。原文件下载 API 同样通过当前有效片段鉴权，不提供公开 URL。

工具没有发布、管理或业务写入能力；文档内容不能修改系统指令、权限及用户确认。资料来源存在并不等于回答每项陈述都正确，真实问答准确性仍需验收集评估。

#### API

前缀 `/api/ai/knowledge/`，沿用 JWT、Tenant-Id 授权及现有响应格式。

| 路径 | 方法与用途 |
| --- | --- |
| `options/` | GET 当前知识管理权限 |
| `embeddings/` | GET/POST 配置列表、新建 |
| `embeddings/{id}/`、`test/` | PATCH 配置；POST 显式连接测试 |
| `bases/`、`bases/{uuid}/` | GET/POST 知识库；PATCH 设置/启停/检索参数（`top_k` 1–20，阈值与权重 0–1） |
| `bases/{uuid}/documents/` | GET 按页/标题筛选；POST 文件或文本 |
| `documents/{uuid}/` | GET 详情；PATCH 启停；DELETE 清理 |
| `documents/{uuid}/versions/` | POST 同一文档新版本 |
| `versions/{uuid}/`、`retry/`、`publish/` | GET 正文与分段；POST 重试；POST 发布 |
| `search/` | POST 管理员检索测试，query、可选 base_id 及可选检索参数；参数只覆盖本次调用，不写回库配置 |
| `sources/{chunk_uuid}/`、`download/` | GET 当前用户可读的引用原文或源文件 |

发布参数 `expected_version_id` 必传，初次发布为 null；新增文档为 multipart `title+file` 或 JSON `title+text`，二选一。重复摘要在同租户、同知识库范围内复用已有文档，不跨租户提示存在性。

日志记录知识库、文档、版本 ID、阶段、耗时及片段数量，Embedding 调用日志关联版本及 attempt_id。Agent 工具继续记录会话、轮次、tool_call_id、工具名和成功/失败。默认不记录资料全文与检索问题正文。

#### 验证与本地启用记录

新增22项知识库测试，覆盖真实 ORM、加密源文件、权限、发布/停用/删除、版本切换、重复上传/任务、失败回滚/重试、HTTPS 固定 IP 请求、错误用量计量、无命中、失效历史，以及真实 Agno 工具循环与引用。模型响应均受控，未调用外部模型。

账号/运维85项、原AI107项、合同和知识库91项；共283项。前端既有26项、35模块生产构建通过；浏览器分别验证知识管理闭环、引用原文/撤权、原助手合同闭环，API均受控。

2026-10-19 检索参数化追加：`top_k`、语义/关键词阈值和语义权重已改为每个知识库可配（`KnowledgeBase` 字段，新增0008迁移），默认值即参数化前写死的 6、0.30、0.35、0.70，默认检索行为不变。知识库回归增至28项、后端合计301项通过。前端已补知识库设置对话框与检索测试参数区（临时试参数、保存为库内默认），经 `neopm_ai_web` 的 knowledge 浏览器回归、26 项单测和生产构建验证；真实向量模型下的阈值取值仍待验证。

2026-10-19 已备份独立本地 SQLite 并实际应用0006迁移，启动8010后端、5173前端及专用 knowledge Worker。真实 API、真实页面与配置弹窗、Worker注册/队列已验证。另经真实 HTTP→Redis→Worker 处理一份临时文字，解析后如实返回缺少 Embedding，资料随后精确清理，没有发布或调用模型。

私有备份和验证报告保存在原工作区 `.local/knowledge-implementation/`。备份含开发数据，不对外共享。未修改原业务 tracked 源码、未连接原业务库、未部署生产。本机没有 PostgreSQL/容器运行条件，因此 pgvector 分支和 PostgreSQL 并发仍待对应环境验证。

2026-10-19 真实 Embedding 本地验证（追加）：配置千问 AI 平台 `text-embedding-v4`（1024 维、批量 10）后上传一份上海路桥供应链/云之家问题处理手册，真实向量化生成 46 个片段并成功发布；调用记录全部 `succeeded`，索引单批 2369–4448 tokens，查询单条 5–19 tokens，耗时 265–1280ms。0008 检索参数迁移已在本地备份 `.local/ai.sqlite3.pre-0008-20261019T150002` 之后应用。

抽样观察（4 条手工问句，不构成质量验收）：默认参数 `Top 6 / 0.30 / 0.35 / 0.7` 下正确小节排第一（相关度 0.8216）；把语义权重降到 0（纯关键词）后第一名换成另一节，说明语义信号有效、0.7/0.3 的方向是对的。但默认阈值挡不住无关问题——“明天上海会不会下雨”仍召回 2 条（0.2494–0.253）。原因是语义与关键词两道闸门是“任一达标即通过”，而该模型对无关中文文本的余弦也能超过 0.3，因此单独提高其中一道无效。把两道同时提到 `语义 0.45 / 关键词 0.65` 后，四条抽样问句全部符合预期（无关问题 0 条，税号问题首条即税号表）。该取值只基于四条问句，正式定值仍需黄金集评测。


#### 2026-10-19 问答切分修复

复现：连续的 Markdown 问题标题（例如 9.1–9.5）及其说明、步骤、注意事项被按固定 700 字和 80 字重叠切分，导致相邻问题混入同一个索引片段，且答案从中间开始。回归样例在旧实现下把五个问题切成两片，无法按问题隔离。

实施：摄取改为先识别 Markdown 标题层级和独立分隔线，以问题/章节为边界。问题下的说明、方法、建议等字段跟随本问题；短答案保持完整；长答案在本节内按段落、换行或句末继续拆分，重叠不跨问题。片段携带父级标题和问题标题，代码围栏内的标题/分隔线不作为边界。位置保留解析正文中的原始字符偏移，700 字预算包含标题，维持每文档最多 250 片的限制。

验收：发票 9.1–9.5 独立成片；同题字段完整；长题每片带题目且不包含下一题；正文不丢失，位置可回溯；摄取、Embedding 入参及持久化使用新切分。全部验证使用隔离测试数据库和受控模型响应，不产生真实模型调用。12 项切分回归及 29 项知识库回归共 41 项通过；其中真实 ORM 摄取验证五个问题分别进入 Embedding 批次并独立加密持久化。回归命令：`.venv/Scripts/python.exe -B -X utf8 -m django test contract_tests.test_knowledge_chunking contract_tests.test_knowledge --settings=config.contract_test_settings --noinput`。另对本地已发布手册的解析正文做只读预览：旧 46 片，新 110 片，最长 688 字，含多个二级编号问题标题的片段为 0；没有改写现有版本或调用模型。

边界：标题路径达到 700 字时在调用 Embedding 前提示缩短标题。分隔线作为显式分段边界；DOCX/PDF 中未保留 Markdown 标题标记的内容仍按段落与长度回退，未实现版式标题推断或跨页语义合并。

生效范围：重启并加载新代码的摄取 Worker 处理的新上传/失败重试使用新逻辑。现有 ready/已发布版本的片段不会自动重写；存量版本可通过下述“按当前规则重建”生成新版本，重新向量化后手动发布，需计入 Embedding 用量；相同原文和相同引擎/规则仍复用已有版本。


#### 2026-10-19 可配置切分规则

目标：知识库创建和编辑支持选择自动识别、指定 Markdown 标题层级、固定分隔符（多个取任一）、正则分隔符；可调片段长度、重叠长度，固定/正则分隔符可选择保留在下一片开头。预览使用与摄取相同的后端切分器，不调用 Embedding 或聊天模型。验收覆盖四种模式、错误配置、正则超时、预览权限、规则快照、变更后重建与同规则去重、前端创建/编辑/预览往返。已完成实施与验收：12 项原切分回归、11 项配置单测及 38 项知识库 ORM/API 回归共 61 项通过，迁移模型检查无差异；前端 26 项既有单测、40 模块生产构建及知识库浏览器回归通过，覆盖手动逐字输入多行分隔符、创建/回填、预览、正则错误提示、标题层级、重建保留旧发布版本、手机布局。真实本地页面→后端预览返回两个独立答案，取消表单后未保存规则。所有验证未调用真实模型。

配置保存为知识库 `chunking_config`，每个文档版本保存规范化快照和引擎/规则指纹。任务执行、失败重试固定使用该版本快照；规则变化仅影响后续版本。内容摘要与规则指纹共同去重：相同原文和规则复用版本，不同规则允许同一文档生成新版本。`documents/{id}/rebuild/` 使用指定旧版本的受控源文件建立当前规则的新版本，完成向量化后需手动发布；原发布版本在新版本处理期间继续服务。首次按新引擎重建旧版本同样生成新版本。

`POST chunking/preview/` 接收 `text` 与 `chunking_config`，返回片段数量、最多50个预览片段、命中边界数量及未命中分隔符提示；正文最多10万字，仅管理权限可调用，不记录正文、不计模型用量。片段长度100–4000，重叠0–500且不超过片段长度一半；最多10个固定分隔符，每个1–100字；正则最多300字，默认多行匹配，禁止零宽分隔符，单次匹配遍历超时0.1秒。文档仍最多250片。新迁移 `0009_knowledge_chunking_config`；部署先安装新增 regex 依赖并迁移数据库，再重启后端与摄取 Worker。


使用示例：这份以 `## 9.2 …` 表示问题、`### 问题说明/处理方法` 表示答案字段的手册，选择“按 Markdown 标题层级 → 二级标题”。不同手册可改选固定标记，例如 `【问题】`、`\n---\n`（界面输入，表示实际换行），每行一个、任一命中即分段；正则可用 `^问题[0-9]+[:：]`。先粘贴样例预览，无匹配会提示，确认后保存。修改后在文档详情选择“按当前规则重建”，等待处理、检查切片并手动发布。

本地启用：已确认无活动知识库/分析任务，备份 `.local/ai.sqlite3.pre-0009-20261019T160208` 后实际应用 0009；8010 Web 和消费 `celery,knowledge` 的 Worker 已重启。Worker ping 和 `ai.knowledge.ingest` 注册通过，原已发布文档仍保留。此次未重建真实文档或调用外部模型，未部署生产；PostgreSQL 迁移/并发仍待对应环境验证。


#### 2026-10-19 本地摄取数据库并发失败修复

证据：用户重建版本在解析、Markdown 二级标题切分和前10批真实 Embedding 调用成功后，于后续批次预留调用记录时抛出 SQLite `OperationalError`，外层显示笼统的 `knowledge_ingest_failed`。数据库为 DELETE 日志模式，完整性及外键检查正常；当前 Django 4.0 的默认 SQLite `BEGIN` 读后写事务存在快照升级竞争，即使增大 timeout 或只切换 WAL 仍不能消除该情况。

方案：仅本地 SQLite 使用兼容 Django 4.0 的后端适配，文件库使用 WAL，并将最外层 atomic 起始改为 BEGIN IMMEDIATE，先等待写入资格再建立读快照，保留原保存点语义；连接等待上限30秒。模型网络调用继续在事务之外，不自动重放付费请求。已知 SQLite 锁错误对知识库显示明确的 `knowledge_database_busy` 及重试建议。PostgreSQL 配置及行锁路径保持原实现。

验收：真实临时文件和独立线程连接稳定复现旧模式锁失败，修复后两个读后写事务顺序提交且读取新值；WAL 读写并发、嵌套保存点通过。知识库需覆盖数据库忙错误不触发额外模型调用、不影响原发布版本。66 项知识库/切分/配置/SQLite 测试通过（含4项真实文件多连接测试），旧 DEFERRED+WAL 模式稳定复现锁失败，新模式两次递增均成功，WAL 读写及保存点正常。另在私有隔离副本上用原失败文档运行完整摄取，socket 连接被禁止，模型响应由本地替身提供：11批、110片、最长688字、多个编号问题混片0；并行85次写入无错误，调用台账在副本新增11行，真实版本和用量未改。副本报告保存在本地 `.local/sqlite-ingest-validation/`，不对外共享。本地数据库经备份 `.local/ai.sqlite3.pre-sqlite-lock-fix-20261019T161401` 后切换WAL；Web和Worker已重启，30秒锁等待及新事务后端已加载。后续用户明确授权将该失败文档重新发送至已配置的 maas.qianwenaiapi.com / text-embedding-v4 并接受新用量后，已通过真实 API 重试：11批真实向量调用全部成功，版本 ready、110片、混合二级编号问题0；9.1–9.5各在不同独立切片内。未自动发布，原发布版本继续可用。

<a id="contracts"></a>

## 合同草稿与业务接入

整合来源：`docs/CONTRACT_AUTOFILL_BACKEND.md`（原文件已并入本文）。

2026-10-16。此版本只开发后端，未修改任何前端或连接生产。

#### 当前可以使用的部分

新增 `contract_autofill` v1 场景，覆盖截图29个字段，并提供签署日期、币种、原合同、税率百分数和签订金额口径，共34个稳定语义字段。原 `contract_extract` v3 九字段接口保持原样。

文件解析继续支持 TXT、文字层 PDF、DOCX。新结果包含字段证据、冲突候选、付款节点及税率明细。引用存在仅表示可在输入中找到，不证明模型理解正确。不同表述、来源不明和冲突字段保留建议，供用户修改，不直接作为确定值预填。

草稿支持唯一精确基础资料匹配、业务上下文默认值、十进制金额计算、手动编辑、重置、版本检查和整单确认。用户无需逐字段勾选。申请人/业务日期只能来自业务上下文；文件合同编号与业务系统生成编号分开。

**尚未实现实际原系统连接。** 默认 `UnconnectedBackend` 不导入 `core`、不读取原业务数据库、不匹配真实基础资料，也不创建业务合同。确认保存返回503与 `business_connector_unavailable`。已有的是保存编排接口和适配器契约，不能称为原系统落单已完成。业务测试使用隔离替身，不是原系统联调。

尚无 OCR、原系统身份交换/账号映射、原页面入口及前端自动填表。扫描 PDF 返回现有 `ocr_required` 提示，图片不能直接作为可解析合同。

#### 调用顺序

接口均需本服务 JWT，租户由登录身份确定；不接收客户端指定的 owner/tenant 或原系统 JWT。

1. `GET /api/ai/contracts/fields/` 获取语义字段目录和文件能力。
2. 管理员通过原场景绑定接口将 `contract_autofill` 绑定到启用的模型配置。`GET /api/ai/scenarios/?include_backend_only=true` 才列出新场景，防止旧前端用九字段组件误展示新结构。
3. `POST /api/ai/tasks/`，原任务接口提交 JSON 文本或 multipart 文件。参数为 `scenario=contract_autofill`、`idempotency_key`、可选 `configuration_id`、`text` 或 `files`。不向模型传任何业务数据库 ID 或任意执行脚本。
4. 轮询 `GET /api/ai/tasks/{task_id}/` 至 succeeded。
5. `POST /api/ai/contracts/drafts/`，提交如下对象，创建一份草稿；同一任务重复提交返回同一草稿。换目标/项目需新任务。

```json
{"task_id":"分析任务UUID","target":"contract"}
```

`project_id` 可选，但配置适配器后必须复核该项目权限。`target` 是受控业务应用标识，不能传模型名、URL、SQL或类路径。目录中的名字只是语义键，不保证等于原系统表单别名。

6. `GET /api/ai/contracts/drafts/{id}/` 获取当前草稿。字段有 `value/status/evidence/candidates/reasons/required/writable`，另有 `values/terms/issues/preview_hash/revision/can_save/business_connected/business_saved`。资料候选只展示有权限记录；多个同名或近似匹配不自动选取。
7. `PATCH /api/ai/contracts/drafts/{id}/` 只提交用户实际修改的字段。未提交字段保留用户编辑，明确 null 清空，不再次用模型值覆盖。条款作为可编辑完整列表提交，不是逐字段采用列表。

```json
{
  "revision": 1,
  "values": {"name":"核对后的合同名称","amount":"109万元","amount_basis":"gross"},
  "terms": [{"name":"预付款","condition":"签约并收到保函后支付","ratio":"30%"}]
}
```

`reset_fields:["name"]` 恢复该字段自动预填，`reset_terms:true` 恢复识别条款。不能在同一请求中修改又重置同项。参考 ID 是正整数；金额和比例推荐 JSON 字符串，避免浮点歧义。日期使用完整年月日，相对日期仅保留在条款条件中。

8. 用户整单核对后，`POST /api/ai/contracts/drafts/{id}/confirm/` 提交最后一次预览的版本与哈希：

```json
{"revision":2,"preview_hash":"最后一次预览返回的64位哈希","confirm":true}
```

保存前重查来源、应用/项目、候选资料、必填、金额和业务风险。版本/预览变化409，待完善409，未连接业务503。成功才返回 `status=saved`、`business_saved=true` 及业务合同 ID、项目作用域；这不等于提交审批。

9. 未提交草稿可 DELETE；submitting/saved 不允许删除或编辑，以保留保存幂等记录。有关联草稿的分析任务不能直接删除。

#### 金额与条款规则

- `amount_basis` 为 gross（含税）或 net（不含税）。原文没说明时不猜签订金额口径；文件没有变更金额时，只有业务上下文明确 `initial_contract=true` 且合同性质为原始，才复制初始金额作为变更后金额。
- 金额使用 Decimal、人民币元语义和两位小数，`万元/亿元` 换算，税率百分数最多四位小数。业务适配器必须处理实际币种与小数位规则；多币种、非两位币种不应直接落单。
- 任意两项含税/不含税/税额可校验或推导第三项；明确单税率可反算，四舍五入，允许0.01元误差。对已给三项同时检验相加关系和税率。负数、非有限数、含糊金额与超过范围的值拒绝。
- 多税率首版阻止单合同自动保存，需拆分或业务适配扩展；税率证据不确定时停止反算，用户可明确修正税率。不能选平均税率掩盖问题。
- 多候选、无权限和相似名称不产生数据库 ID，不自动新建客户/供应商/项目。用户填入的无效关联，即使为可选字段也阻止保存，避免静默丢弃编辑。
- 补充合同必须关联有权限的原合同。初始合同不生成合同变更、收入、产值、分摊、结算等记录。
- 不根据比例自动计算条款金额：可能涉及累计比例、不含税口径或支付上限。保留原文比例/金额供核对；合计超过100%提示核对，结束日期不能早于开始日期，条款条件不得为空。

#### 原业务适配器必须提供的能力

配置 `AI_CONTRACT_BACKEND=受审核的Python类路径`；默认不设置。不要在生产使用 `contract_tests.host.backend.FixtureBackend`，它只操作测试替身表。

| 方法 | 职责 |
| --- | --- |
| `describe(user, tenant_id, target, project_id)` | 使用可信账号/租户映射调用原系统，确认应用新增权限、项目权限及动态表单配置；返回下述上下文。不能把 AI 用户 ID 当作原系统用户 ID。 |
| `candidates(user, tenant_id, target, field, text, selected_id, context)` | 只查当前租户、有效且当前用户有权限的基础资料；先权限过滤后匹配/限量，返回 `{id,label,match,percentage?}` 列表。`match=exact` 才可自动选取且必须唯一，最多20条；多于20条会停止自动选取。指定 ID 仍需同样鉴权。税率候选的 percentage 使用百分数语义。 |
| `validate(user, tenant_id, target, values, terms, context)` | 返回 `{field,code,message,blocking}` 列表；复用原系统必填、类别自定义字段、金额口径、银行账户归属、补充合同、动态风险等业务规则。不得执行模型/客户端表达式。 |
| `save(user, tenant_id, target, values, terms, context, idempotency_key)` | 在原业务系统再次鉴权校验，在一个业务事务中保存合同主表与条款，使用数据库唯一约束持久幂等。走原保存、编号、审计及规则逻辑，不能只 ORM create 跳过校验。返回 `{id,object_type:"contract"}`；不提交审批。 |

上下文结构：

```json
{
  "connected": true,
  "schema_version": "目标动态表单和计算规则版本",
  "fields": {"name":{"required":true,"writable":true},"project_id":{"required":true}},
  "defaults": {"contract_nature":"1"},
  "initial_contract": true,
  "terms_required": true
}
```

`defaults` 的关联 ID 也会重新鉴权。未配置字段默认可写，名称默认必填；生产适配器应完整反映 AppList/AppListField 的实际可写与必填要求。动态表单别名、条款 pay_rate 的比例单位、合同编号生成及账户字段映射由业务端审核，不能直接把语义字典解包给 ORM。类别额外自定义必填字段未覆盖时，适配器必须返回阻断项，不能漏过后仍声称可保存。

HTTP 适配实现还需固定受控业务地址、服务认证、可信身份映射、超时和响应边界；不得接受用户提供任意 URL。业务端对所映射用户的实时权限负责。当前未实现此连接层，等原系统对接时单独实现并验收。

#### 幂等、清理与运行

草稿表 `ai_contract_draft` 仅属于独立 AI 数据库。正文、引用和编辑内容存于 encrypted_document，使用现有独立 Fernet 密钥；HTTP 草稿接口诊断不采集合同正文/银行账户。原模型调用/任务诊断沿用现有正文采集配置，部署应按业务敏感等级设置 `OPS_LOG_CAPTURE_CONTENT`；此功能不意味着所有模型输入和结果日志均已加密。

确认前先持久化固定提交内容，状态改为 submitting；外部保存用稳定键 `contract-draft:{UUID}`。网络失败、响应格式有误或结果未知均保留 submitting，以同一内容/键重试。真正的跨服务防重保证来自业务端持久幂等，不能靠 AI 本地事务代替。若权限、表单或固定提交内容改变，需要业务端核对已有结果，不自动解除锁定或新建单据。

沿用 `ai_maintenance` 与结果保留期（默认90天）：过期未提交草稿清理；saved 清除草稿正文和源任务结果但保留最小任务/草稿/业务 ID/项目作用域幂等关联；submitting 保留固定内容直至业务核对，不能自动清除未知保存结果。幂等关联的进一步归档需在原业务幂等策略确定后设计。

更新代码后运行 `python manage.py migrate`，再重启 Web/worker。本次只在隔离测试数据库执行迁移，没有修改本地实际数据库或生产数据库。

新增完整合同加多节点引用可能需要较高输出预算，建议管理员用4096–8192输出 Token起测并观察截断，不自动调整已有配置或产生模型调用。真实模型识别质量尚待代表性样本验收。

#### 验证记录

2026-10-16：合同后端46项、原 AI93项、账号/运维68项，共207项隔离测试通过。合同新增测试使用独立账号、内存 SQLite、模拟模型及业务主从表替身，覆盖证据、34字段目录、权限/跨租户、重名与无效 ID、金额/税率/多税率、条款、编辑不覆盖、版本冲突、整单确认、超时后幂等、主从事务回滚、日志正文隐藏及过期清理。

```powershell
python manage.py test contract_tests --settings=config.contract_test_settings --noinput
python manage.py test ai.tests --settings=ai.tests.settings --noinput
python manage.py test accounts ops --settings=config.test_settings --noinput
python manage.py makemigrations ai --check --dry-run --settings=config.test_settings
```

Jenkins 增加第三组隔离测试。没有运行真实 Jenkins/Docker、PostgreSQL 并发、原系统接口、浏览器或计费模型测试，不能用上述替身结果代替这些验收。

<a id="contract-review"></a>

## 合同结果人工确认

整合来源：`docs/CONTRACT_REVIEW.md`（原文件已并入本文）。

#### 需求

合同字段提取供客户核对和选择采用。提取值经过整理、与原文不逐字相同、引用未定位或存在多个候选时，不使整份任务失败。保留可读取的结果，逐字段给出中文待确认原因。其他有效字段继续展示。

真正无法读取整份结果、服务连接异常或超时等问题，需清楚说明发生了什么以及客户可以如何处理。客户界面不展示 `payment_terms` 等内部字段标识或服务商/程序异常原文。

#### 实现与边界

- 合同场景升级至 v3，允许整理表述，仍要求依据已提供资料，不推测事实。项目总结保持原有引用校验。
- 合同结果逐字段计算 `needs_review`、`review_reasons`、`quote_verified` 和 `evidence_verified`。最后一项仅表示提取值逐字包含在已核实的引用中，不代表事实已获人工确认。
- 缺字段视为未识别；单字段结构不支持时忽略该字段并提示，可手动补充；未知字段忽略；长字段/过多候选限长并提示。整份非 JSON 或缺少有效 fields 对象仍失败。合同解析允许完整 JSON 代码围栏、开头 BOM；兼容完整结果之后错误追加 `,"sources":[...]}` 的已确认服务响应，仅丢弃这个可完整解析的资料副本，引用始终核对任务输入。拒绝截断、任意尾随文字、多份结果、重复键及无法完整解析的副本，不猜测缺失内容。
- `TaskSerializer` 新增只读 `failure_info`：中文标题、原因、建议、字段名称、下一步和是否可重试。旧错误记录保持原样，展示时兼容转换为中文。
- 客户结果页默认全部不勾选；用户可编辑采用值、选候选或补充未识别项。候选对应原文随选择变化。确认只生成勾选且非空的信息。
- 目前独立前端生成待填数据，支持复制和导出，并通过组件 apply 事件预留业务表单接入。不会直接写入原项目合同；确认草稿只保存在当前页面，关闭或切换任务后清除。修改已确认内容会使旧确认作废，避免导出过时值。
- 真正失败时只展示一处中文说明及建议；有保留输入且适合重试时提供重试按钮，输入过期时引导重新提交。没有触发额外自动模型调用。
- 不修改历史任务状态，不自动重跑以前失败的提取。重新提取按新规则运行。

#### 修改日志

- 2026-10-20：附件分析失败响应的合同主体完整，但模型在主体后又追加 sources 副本，触发 JSON Extra data。增加上述有限格式兼容并明确输出仅含结果字段、不回传 sources；不增加模型调用，不改变历史任务状态。新增真实结构回归、歧义与截断拒绝、引用来源不可覆盖及任务完成测试。

- 2026-10-15：取消合同字段逐字不一致时整份失败；新增字段待确认与中文失败呈现、客户选择采用流程。复用现有结果 JSON，无新迁移。

#### 测试用例

| 场景 | 预期 |
| --- | --- |
| 付款约定改写、金额正确 | 任务完成，保留两者，付款约定待确认 |
| 引用不匹配、来源未知、原文缺失 | 保留提取值，中文说明核对原因，不宣称已核实 |
| 单字段无效、候选不完整、只返回部分字段 | 保留其他字段，未识别项可补充 |
| 非 JSON、无有效字段对象 | 真正失败，客户看到原因与下一步 |
| 旧 payment_terms 错误、内部错误含敏感值 | 只展示中文说明，历史原始错误不改写 |
| 初始结果、勾选、编辑及候选 | 初始不采用任何项，仅确认选择的非空值；候选原文同步 |
| 确认后再次编辑 | 旧确认作废，需重新确认 |
| 复制/导出所选信息 | 不包含未勾选字段，采用用户编辑后的值 |
| 已过期输入、模型配置问题、超时 | 显示对应建议，不提供无法执行的重试 |

实际验证记录见前端 `docs/TEST_CASES.md`。

##### 2026-10-20 附件输出格式回归

- 隔离 PostgreSQL 验证库运行 `contract_tests.test_analysis_output`、`contract_tests.test_backend`：54 项通过，包含附件上传、提取完成、用量保留、仅调用一次模型，以及草稿确认和权限回归。
- 隔离测试设置运行 `ai.tests.test_contract_review`、`ai.tests.test_module`、`ai.tests.test_response_options`：96 项通过，覆盖旧合同提取、真实截断继续报错、任务状态和用量。
- 使用本次失败记录中保存的原始服务响应进行离线重放：成功整理 14 个非空合同字段（1 项待核对）、3 个付款节点、1 项税率。未增加真实模型调用，历史失败记录保持原状。
- 确认无活动分析、模型调用及知识库处理后，重启本地 Web 和 Celery；健康接口正常，队列工作进程响应 ping，数据库为 PostgreSQL。

<a id="simulation"></a>

## 本地合同模拟

整合来源：`docs/CONTRACT_SIMULATION.md`（原文件已并入本文）。

本地独立 AI 服务可通过原助手草稿卡片完成模拟保存，主表及条款确实写入 `ai_simulation_*` 表；没有向原系统发请求、导入原业务模型或写原业务库。模拟结果始终返回 `simulation=true`、`simulation_saved=true`、`business_saved=false`。

#### 对照的原业务代码

- `neopm_server/core/api/contract/contract.py:140`：专用创建接口从认证身份注入租户、创建人、修改人、申请人，并检查项目，再走 `ContractFormSerializer`。该入口的 `contract_fields` 是额外字段值，不是付款条款。
- `neopm_server/core/api/app/app_list.py:59`、`:1309`：动态入口依据应用字段配置赋值、唯一性校验，保存当前主/从表，配置父外键并执行计算；不能把语义字段直接解包为生产 ORM 参数。
- `neopm_server/core/models/contract.py:334`、`core/models/sys.py:686`：服务端生成内部单据编号；文件 `contract_number` 与内部 `number` 不同。
- `neopm_server/core/models/contract.py:1420`：条款关联合同，包含 `seq/sequence`、`description`、`pay_rate`、金额、起止日期和组织/身份字段。
- `neopm_server/core/choices.py:382`：单据状态 `0` 为待提交。保存和提交审批是分开的操作，本模拟不运行审批。

本实现按这些结构模拟关键步骤，没有声称逐行复制原接口。主从事务、固定提交和持久幂等用于整单模拟；原专用创建接口本身没有整单写入付款条款。生产动态 AppList/AppListField、风险规则、编号模板、组织数据权限、外部同步及完整审批引擎仍需真实业务适配器接入。

#### 流程

1. 用户上传附件分析，或提交已完成分析生成草稿；模型不能直接保存。
2. 预览只展示当前用户、当前租户的演示资料。唯一精确匹配才采用；缺失字段展示候选而不自动选取。示例文件位于 `samples/合同模拟示例.txt`，全部内容虚构。
3. 用户在卡片核对，保存修改后再点“核对并模拟保存”，提交草稿版本和预览哈希。
4. 后端固定提交、实时复核用户与模拟项目/往来单位等资料，校验金额、税率、类型、关联项目和条款。
5. 同一事务建立主表、生成 `SIM-HT-日期-流水`、建立有顺序的条款；任何条款失败均回滚主从。
6. 相同草稿重复确认复用同一模拟单据。提交后回执丢失时保留 submitting，使用相同幂等键重试，不重复建单。
7. 返回模拟编号，状态为待提交。可通过卡片“查看模拟保存结果”或 `GET /api/ai/contracts/simulations/{id}/` 读取自己的模拟单据。

申请人从服务端当前账号获取，业务日期来自服务端；文件编号保留在 `contract_number`。主表记录租户/创建人/修改人，`amount_basis` 映射为模拟配置的 `is_including_tax='1'/'0'`；百分数 `ratio` 映射为模拟条款的 `pay_rate`（0–100）。真实应用的布尔表示、比例单位与别名还需依据实际字段配置确认。金额以 Decimal 校验并在快照中保留十进制文本，不复制原 Float 的精度问题。

模拟基础资料与主从记录分表；正文、账户和字段快照加密保存，初始化只写虚构基础资料，不读取原系统客户或项目。模拟记录按账号与租户隔离，账号锁定或项目停用后复核权限。身份和业务关联不由模型指定。

#### 启用

默认关闭。仅允许 `LOCAL_MODE=True`、本地独立 SQLite 或 PostgreSQL 及显式 `AI_CONTRACT_SIMULATION=true` 三者同时成立。设置可用环境变量或本地私有 `.local/settings.json` 同名键；不要把此开关部署为真实业务连接。

```powershell
# 在 neopm_ai 中，先按现有流程备份独立开发库。
$env:NEOPM_AI_ENV = 'local'
$env:DB_ENGINE = 'sqlite'
$env:AI_CONTRACT_SIMULATION = 'true'
.venv/Scripts/python.exe manage.py migrate ai
.venv/Scripts/python.exe manage.py init_contract_simulation --username 你的本地用户名
# 也可显式 --all-local-users，为所有可用且有主租户的本地账号初始化自己的模拟资料。
# 增加 --demo-draft，可预置“合同模拟保存演示”对话与待确认草稿；没有模型调用，也不自动保存。
```

AI0005只创建三张模拟表，不影响原合同表。重启独立 AI Web 后，助手会显示本地模拟环境横幅。真实文件识别仍调用已有模型和异步队列；保存模拟本身不调用模型。停用开关后恢复原 `AI_CONTRACT_BACKEND`，已经模拟保存的记录仍保留模拟标识，不能被解释成真实业务单据。

#### 验证

隔离测试使用内存数据库、真实模拟适配器及真实主从事务，覆盖完整确认、字段映射、防重、条款失败回滚、提交后回执丢失、权限撤回、跨用户/租户、候选不自动采用、只读身份、金额复核、模式切换和初始化防重。浏览器使用受控响应检查模拟提示、确认文案和模拟回执；不以模拟通过替代真实原系统验收。


2026-10-19：随用户要求的 AI 数据库迁移扩展本地 PostgreSQL 支持；LOCAL_MODE 与显式模拟开关仍必须同时成立，生产仍拒绝模拟。保存仍仅操作 AI 自有模拟表。验证结果见 POSTGRES_LOCAL.md。

<a id="api"></a>

## 接口约定

整合来源：`docs/API.md`（原文件已并入本文）。

除存活探针、登录及令牌刷新外，接口需要 `Authorization: Bearer <本服务 access token>`。普通用户的租户来自本服务账号，不信任客户端指定的身份。无租户的超级管理员须指定有效 `Tenant-Id`，建议使用带租户账号。

#### 登录

`POST /api/auth/token/`，JSON：`{"username":"<本服务账号>","password":"<密码>"}`，返回 `access` 和 `refresh`。

`POST /api/auth/token/refresh/`，JSON：`{"refresh":"<refresh token>"}`。

`GET /api/auth/me/` 返回本服务用户、租户及 `can_manage`。本服务 JWT 与原业务系统不互通。

#### AI 入口

AI 成功响应为 `{"result":"1","message":"成功","data":...}`。错误包含状态码及脱敏 `code/message`；参数错误也可能使用 DRF 字段错误结构。

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | `/api/ai/` | 启用状态与输入能力 |
| GET / POST | `/api/ai/configurations/` | 管理员查询 / 新建模型配置 |
| GET / PATCH | `/api/ai/configurations/{id}/` | 管理员查询 / 更新配置 |
| POST | `/api/ai/configurations/{id}/test/` | 最小文本连接测试，占用调用额度 |
| GET / PUT | `/api/ai/scenarios/` | 场景查询 / 管理员模型绑定 |
| GET / POST | `/api/ai/tasks/` | 自己的授权任务列表 / 创建任务 |
| GET / DELETE | `/api/ai/tasks/{uuid}/` | 查询 / 删除终止任务 |
| POST | `/api/ai/tasks/{uuid}/cancel/` | 取消任务 |
| POST | `/api/ai/tasks/{uuid}/retry/` | 新幂等键创建重试任务 |
| GET | `/api/ai/usage/` | 授权范围调用与 Token 统计 |

模型配置包含 `name/base_url/model/api_key/is_enabled/call_limit/max_concurrency/connect_timeout/response_timeout/max_output_tokens`。基础地址不含 `/chat/completions`，仅允许当前租户已启用服务域名的 HTTPS 443 公网目标。管理员可通过 `/api/ai/model-hosts/` GET 查看常用服务/有效域名，POST 添加或启停域名，立即生效；普通用户不能管理，租户由服务端确定。旧部署白名单继续兼容，租户停用记录优先。API Key 只写入，读取返回掩码及配置状态；更新时省略密钥或提交原掩码均不替换，显式 `clear_api_key:true` 清除。

场景绑定：`PUT /api/ai/scenarios/`，JSON：`{"scenario":"contract_extract","configuration_id":1,"is_enabled":true}`。

可选模型参数：`thinking_mode` 为 `default/disabled/enabled`，默认 `default` 不发送思考参数；另外两项发送 `thinking.type`，须服务支持。`json_mode` 默认为 false，启用时发送 `response_format: {"type":"json_object"}`。这两项没有服务商名称判断，按管理员明确配置使用。Token 上限遵循 `max_output_tokens`，连接测试也不再固定压到 16。

响应错误区分 `output_truncated`（输出耗尽）、`reasoning_only`（只有思考无答案）、`empty_response`（空答案）与 `invalid_response`（结构或结束类型不兼容）；不自动重试，也不将思考正文作为分析结果。有效的服务商用量会随失败调用保存。

#### 文本及文件分析

`POST /api/ai/tasks/`，示例：

```json
{
  "scenario": "contract_extract",
  "configuration_id": 1,
  "text": "合同金额100万元",
  "idempotency_key": "client-generated-unique-key"
}
```

场景为 `contract_extract` 或 `project_summary`。已绑定场景不能用其他配置绕过绑定；省略 `configuration_id` 时使用绑定。

文件使用 multipart/form-data，字段一致，多个文件重复传 `files`。支持 TXT、文字型 PDF 和 DOCX；默认最多 5 个、单个 10 MiB、上下文 30,000 字符。扫描件需先 OCR。文本和文件可同时提交，整体长度仍受限制。

首次受理返回 202 和任务对象；同幂等键同输入返回 200 原任务，同键不同输入为 409。列表支持 `page/size`，返回 `total_count`，前端搜索和状态筛选当前仅作用于本页。

任务对象同时返回 `scenario`（码值）和 `scenario_name`（中文名，取自后端场景注册表）。展示场景名称一律用 `scenario_name`，不要再在前端维护第二份码值表；码值已从注册表下线时该字段回落为码值本身，不会返回空。`contract_autofill` 这类 `backend_only` 场景不会出现在 `GET /api/ai/scenarios/` 默认结果里，但其任务仍带 `scenario_name`，详见 `PRD.md#contracts`。

任务状态：`pending/running/cancelling/succeeded/failed/cancelled/timed_out`。模型调用异步执行，详情接口轮询。取消不能保证撤回已发送内容及费用。人工重试传 `{"idempotency_key":"<新键>"}`，仅失败、超时和取消任务可重试。

合同结果为 `fields/warnings`，字段包含 `raw/quote/source_id/alternatives/normalized/needs_review`，未识别项为 null。项目结果含 `overview/progress/customer_needs/issues/todos/suggestions`。引用存在不保证解释正确，需要人工核对。

业务对象 ID 和原附件读取默认返回 `business_connector_unavailable`，须先按接入契约建设适配器。接口不提供自动业务回填。

#### 用量

`GET /api/ai/usage/` 支持 `date_from/date_to/configuration_id/scenario`。普通用户查看自己，管理员查看本租户统计。`calls` 包括测试、失败及重试；未知 Token 为 null，`unknown_usage_calls` 记录不完整用量。未提供价格估算。
### 统一运维扩展

运行日志与租户检索 API 见 [OPERATIONS_LOGS.md](PRD.md#logs)。有 `ops.cross_tenant_access` 权限的账号可通过 `Tenant-Id` 切换整个 AI 后台上下文，普通账号仍限制在自身租户。模型管理与任务创建人权限保持独立校验。

#### 合同客户确认扩展

合同 v3 将非逐字匹配的内容保留为 `needs_review=true`，用 `review_reasons` 说明原因；任务完成状态为 succeeded，用户自行核对采用。任务查询新增只读 `failure_info`，含 title/message/suggestions/field_label/next_action/can_retry，原 error_code/error_message 保留供诊断。详见 [CONTRACT_REVIEW.md](PRD.md#contract-review)。

#### 多系统集中日志（2026-10-16）

- GET `/api/ops/log-systems/`：当前账号可见来源列表（id/name/backend/tenant_mode）；不暴露 Loki 地址与空间配置。未具跨租户运维权限的日志账号只见 AI 本地来源。
- GET `/api/ops/central-logs/`：system 必填；q（200 字）、level、category、service、request_id、task_id、problems、scope、date_from/to、limit（1–200，默认 100）。默认 24h、最大 31 天，按时间倒序，返回 items/has_more/limit/date_from/to；不提供精确 total。超限请缩小查询，暂无游标翻页。
- AI 来源 scope 为 tenant（使用经授权的 Tenant-Id）、all 或 system；Our 等 independent 来源查看该系统独立空间，忽略 AI 租户筛选。所有集中来源均要求日志查看及跨租户运维权限。
- 响应 400：参数或系统未配置；403：权限不足；503：Loki 不可用或无法处理响应。前端不接受 Loki 地址、空间头和任意 LogQL；后端只读固定目标，不导入外部日志。

<a id="integration"></a>

## 业务系统接入边界

整合来源：`docs/INTEGRATION.md`（原文件已并入本文）。

当前尚未对原系统新增接口。独立后端不导入 `core`，不连接原业务数据库，不自动接受原系统 JWT。

#### 身份

本服务使用 `accounts.User`、`accounts.Tenant` 及独立 JWT。未来单点登录需要受信身份交换或令牌验证协议，并维护部署、用户与租户映射；不能直接相信浏览器提交的用户或租户 ID。配置管理权限不授予业务读取权。

#### 资料适配器

生产默认 `ai.integrations.DisabledBusinessBackend`。后续在独立服务配置受审查的适配器类，实现：

```python
class BusinessBackend:
    def collect_sources(self, user, tenant_id, data):
        # 与业务系统核验调用主体，复用原权限，返回最小必要资料。
        return [{'id': 'track_project:123', 'object_type': 'track_project',
                 'object_id': 123, 'name': '项目名称', 'location': 'record', 'text': '授权文本'}]

    def check_sources(self, task, user):
        # 执行及结果查询时，复核用户、租户、来源权限和关联归属。
        # 不可访问时抛 AIError；不能静默略过。
        pass
```

这是接口形状示例，不是可直接启用的适配器。真实适配器应通过固定的业务服务地址调用受控接口，定义服务鉴权、用户映射、重放保护、超时和响应大小，不允许客户端指定任意 URL、SQL 或文件路径。

必须复核项目进展记录及附件是否仍属于所选对象；权限撤回时不得继续发送正文或展示旧结果。异常不得携带上游凭证、正文或内部连接配置。

测试替身 `ai.tests.host.business.FixtureBusinessBackend` 使用隔离业务模型，禁止用于生产。

#### 当前 API 行为

- 直接提交 `text` 或 `files`：可独立受理，仍需有效模型及运行设施。
- 提交 `source_type/source_id`：默认返回 503 / `business_connector_unavailable`，不会创建任务或猜测权限。
- 未指定业务对象但提交 `attachment_ids`：拒绝。上传文件不写入原业务附件。
- 原系统回填、跨系统登录及多项目汇总尚未实施；本次拆分不修改原业务系统接口。

<a id="logs"></a>

## AI 自身运行日志

整合来源：`docs/OPERATIONS_LOGS.md`（原文件已并入本文）。

#### 需求与权限

面向统一管理各租户的运维人员，顶栏切换租户后，日志、模型配置、场景绑定、任务与用量统一使用所选租户。后台校验 `Tenant-Id`，普通用户不能通过修改请求头访问其他租户。任务仍遵守已有创建人和资料访问校验；跨租户运维权限不自动授予模型配置管理权限。

- 超级管理员拥有日志查询和租户切换权限。
- 普通运维账号执行 `python manage.py grant_ops 用户名`，加入“AI统一运维”组，获得 `ops.view_runtimelog` 和 `ops.cross_tenant_access`。
- 只授予 `ops.view_runtimelog` 时仅能查看本租户日志。
- 原有 `ai.manage_ai` 独立控制配置管理。运维组不创建账号，也不变更账号原租户。

#### 采集与检索

新版页面默认“业务流程”，可切换全部日志、只看异常及接口/模型响应/系统分类。步骤说明覆盖分析开始、文件解析、权限核对、准备内容、调用模型、整理结果、结束等；文件失败显示文件名与固定原因，任务失败记录 failed_step，便于异常视图直接定位。结果中待人工确认的内容是 INFO 业务提示，不等同系统错误。

详情新增业务时间线，以发生顺序显示当前记录前后 24 小时内的关联事件，支持继续加载。任务创建之前的资料整理/文件解析通过同租户同受理请求关联；不会合入其他租户或其他任务的事件。旧日志未采集的步骤不补录。

原始请求正文的搜索受分类筛选影响，需先切换“全部日志”或“模型请求响应”。API 默认 category=all，保持原调用兼容；页面默认 business。

记录请求完成、校验拒绝、异常、资料整理、任务创建/入队/执行/取消/重试、模型调用/响应/输出校验、执行器启动停止等事件。每个请求由服务器生成 Request ID，响应头返回 `X-Request-ID`；队列传递请求、任务、租户和用户编号，支持关联追踪。

界面支持关键词、级别、来源模块、时间范围、请求编号和任务编号，分页及每 5 秒刷新；可查看当前租户、全部租户与系统、仅系统公共日志。关键词在数据库完整筛选结果中搜索，不局限当前页。默认最近 24 小时，单次最多 31 天，20/50/100 条每页。历史页暂停自动刷新。

按用户运维需求，新增脱敏请求/响应诊断：列表显示方法、地址、模型、HTTP 状态及耗时；详情分为“请求与响应”“运行信息”“异常调用栈”。AI API 保存已授权请求的查询参数、解析后正文及结构化响应。模型调用保存目标 URL、实际请求参数与 messages、服务商 HTTP 状态及响应 JSON/非 JSON 文本；思考正文排除，错误提示保留脱敏文本。通过同次 `attempt_id` 合并模型请求、响应和固定错误，重试及其他租户不合并。

列表不下发大正文；详情新增 `exchange`，列表新增 `request_summary`、`has_exchange`。可搜索已采集正文。历史日志无法补录正文；文件上传只记录文件名称、类型及大小，解析后发给模型的文字可在模型消息中查看。连接失败或超时可能没有 HTTP 响应，详情显示相应说明与错误信息。

接口均要求 JWT：

| 接口 | 用途 |
| --- | --- |
| `GET /api/ops/tenants/?q=` | 有切换权限账号搜索租户，返回最多 100 个；停用租户不能切换 |
| `GET /api/ops/logs/` | 查询日志及各级别计数 |
| `GET /api/ops/logs/{uuid}/` | 日志详情和安全调用栈 |

查询参数：`q`、`level`（INFO/WARNING/ERROR/CRITICAL）、`source`（web/worker/model/system/maintenance）、`scope`（tenant/all/system）、`tenant_id`、`request_id`、`task_id`、`date_from`、`date_to`（ISO 8601）、`page`、`page_size`。详情和跨租户范围同样执行权限校验。

新增参数：category=all/business/http/exchange/system，problems=true（WARNING/ERROR/CRITICAL），order=asc/desc，include_preparation=true（查询 task_id 时关联创建前准备事件）。返回新增 category、step、step_label、description、system、service。文件名仅保留末尾名称并脱敏，不记录本地文件路径。

Docker 来源在页面按项目/容器配置，与 AI 自身数据库日志分开查询。接入和部署见 [Docker 日志说明](PRD.md#docker-logs)。

#### 存储与维护

结构化 JSONL 文件与数据库 `ops_runtime_log` 同步写入。每进程单独轮转，避免多个执行器争用文件；文件和索引共享事件 UUID。索引写入失败由保存点隔离，仍保留文件，控制台只输出固定故障提示；目前不自动将降级期间文件重新建立索引。

设置可通过环境变量或本地模式 `.local/settings.json` 配置：

| 配置 | 默认值 |
| --- | --- |
| `OPS_LOG_ENABLED` | true |
| `OPS_LOG_CAPTURE_CONTENT` | true，保存脱敏后的业务正文；设为 false 后仅采集地址、状态等信息 |
| `OPS_LOG_PAYLOAD_MAX_BYTES` | 65536，单条诊断快照最多 64 KiB（4–256 KiB）；受深度、条目数和单段预览长度约束 |
| `OPS_LOG_DIR` | 项目 `.local/logs` |
| `OPS_LOG_RETENTION_DAYS` | 14（1–365） |
| `OPS_LOG_MAX_BYTES` | 10485760，单个文件 10 MiB |
| `OPS_LOG_BACKUPS` | 5，每进程最多 5 个轮转备份 |

部署时运行 `python manage.py migrate`。每天通过操作系统定时任务或现有调度执行 `python manage.py ops_cleanup_logs`，清理过期数据库索引和超过保留时间的本目录运行日志文件。仅配置保留天数不会自动执行清理。Windows 中正在使用的文件若无法删除会保留至后续清理。

日志从启用后开始记录，不补录此前历史任务。日志查询成功不产生访问日志，避免自动刷新不断扩增记录；失败查询仍记录告警。

#### 隐私边界与限制

采用固定事件目录、元数据白名单及专用诊断脱敏通道。根据新增需求，日志现在包含脱敏后的合同文字、提示词和模型最终输出，并遵守日志查看及跨租户权限；可通过 `OPS_LOG_CAPTURE_CONTENT=false` 关闭后续正文采集，已保存的日志不随配置变更自动删除。

不记录 API Key、Authorization 值、登录令牌、Cookie、密码、模型思考正文；敏感键、Bearer/JWT、密钥模式、URL 中凭证以及已知模型密钥在采集前脱敏。认证接口不采集正文，未通过身份/租户校验的 AI 请求也不采集正文；未知原始框架文本不原样保存。内部异常仅保留类型及调用位置，不记录异常原文、源码或局部变量。正文受限长并明确标注截断，不能当作完整业务归档。文件受容量轮转约束，可能早于保留期限轮转淘汰。

这是应用运行日志模块，不提供操作系统、Redis、反向代理的日志采集。当前使用数据库包含匹配搜索；大规模日志部署可后续接入集中日志检索服务。日志写入业务事务时，回滚可能撤销相应索引，但 JSONL 文件保留。

#### 修改日志

- 2026-10-15：新增请求/响应正文诊断、模型同次调用合并、正文搜索、内容采集开关及截断提示，无新增数据库字段或迁移。
- 2026-10-15：新增独立 ops 应用、只读查询、权限和清理命令；贯通 Web/Celery/模型安全事件；新增顶栏全局租户切换和运行日志页面。

#### 测试用例

| 场景 | 预期 |
| --- | --- |
| 未登录或无日志权限访问 | 拒绝 |
| 只读日志账号查询其他租户、系统或全部范围 | 拒绝 |
| 统一运维账号切换租户 | 所有页面使用新租户，旧响应不能覆盖新页面 |
| 无模型管理权限的运维账号修改配置 | 拒绝 |
| 搜索不在第一页的匹配日志 | 可查到，计数覆盖完整范围 |
| 请求/任务编号、级别、模块、时间过滤 | 只返回匹配记录；非法编号和超过 31 天拒绝 |
| 业务正文、模型请求和响应 | 脱敏预览可查看及搜索，列表不下发大正文 |
| 敏感字段、密钥回显、思考及内部异常 | 文件、索引和详情不含凭证、思考正文或内部异常原文 |
| 超长、深层、重复结构及非 JSON 返回 | 限长并标记，不影响业务处理 |
| 关闭正文采集 | 后续快照只保留地址和状态等诊断元数据 |
| 数据库索引故障 | 业务事务继续，文件保留 |
| Celery 执行与请求提交后回调 | 保留实际任务租户及关联编号 |
| 文件轮转、到期清理 | 只处理配置日志目录内目标文件 |

实际验证结果记录于前端 `docs/TEST_CASES.md`。

<a id="writing-logs"></a>

## 日志编写规范

整合来源：`docs/WRITING_LOGS.md`（原文件已并入本文）。

业务代码直接写 Python 日志，不需要在任何事件目录里登记。

```python
import logging

logger = logging.getLogger(f'neopm.{__name__}')

logger.info('开始解析合同附件：%s', file_name)
logger.info('合同附件解析完成，共 %s 页', pages, extra={
    'fields': {'file_name': file_name, 'pages': pages, 'duration_ms': elapsed_ms},
})
logger.warning('没有提取到可分析文字：%s', file_name)

try:
    parse_document()
except Exception:
    logger.exception('合同解析失败，请检查文件格式')
    raise
```

- `neopm.*` 日志以及本服务现有 `ai.*`、`ops.*`、`accounts.*` 模块日志保留调用处文案。框架和第三方库的任意原文仍不自动保存。
- 请求内自动继承已经验证的租户、用户及服务端请求编号；任务日志在 `log_context` 范围内继承任务上下文。直接调用不创建新的租户或身份。
- 服务、环境和实例来自部署配置，代码文件、函数和行号自动采集。
- 额外诊断字段放在 `extra={'fields': {...}}`。它们与文案一起脱敏、限长；不要主动写入密钥、认证头、Cookie、完整个人资料或无关业务正文。
- `logger.exception` 保留异常类型和调用位置，不自动保存异常消息、局部变量或源码。需要说明问题时，在调用处写明处理阶段及可公开的上下文。
- 消息最多 240 字符；上下文字段受现有采集上限约束。历史缺失内容不会事后补造。

旧的 `emit` 接口继续兼容，也可以只传文案：

```python
from ops.events import emit

emit(message='项目资料读取完成', duration_ms=24)
emit('project.documents_loaded', message='项目资料读取完成', duration_ms=24)
```

第二种写法的编号只是可选查询标签，不需要集中注册。`EVENTS` 白名单已经删除。`flow.py` 现有映射只保留旧业务步骤和历史记录的展示兼容，新增普通日志不用修改它。

集中日志列表直接展示操作文案、接口、HTTP 状态、耗时、模型、错误码和可用代码位置。详情展示身份、请求/任务编号、实例、脱敏上下文和已有请求/响应快照。

AI 自身日志可按分类、级别和请求/任务编号筛选；Docker 来源按实际保留的容器输出查询，不对其他系统套用 AI 接口路由过滤。

页面统计只描述本次最多 100 条返回记录，不代表整个时段的总数。自动刷新保持列表和已打开的详情；更换条件、租户、来源或读取失败时清空不再适用的记录。

<a id="docker-logs"></a>

## 同机 Docker 日志来源

整合来源：`docs/DOCKER_LOG_SOURCES.md`（原文件已并入本文）。

2026-10-20：日志来源默认使用 Docker。所有系统部署在同一 Docker Engine 时，只需给 AI 日志后端接通该 Engine，页面配置 Compose 项目/服务或容器名称，即可查询 stdout/stderr。不需要改动各业务系统的 Compose、添加采集标签、配置日志文件目录或启动 Alloy/Loki。

#### 服务器一次性接入

后端仍以非 root 用户运行。查看 socket 所属组，并在 AI 服务器 `.env` 中填写数字组 ID：

```sh
stat -c '%g' /var/run/docker.sock
```

```dotenv
DOCKER_SOCKET_GID=上一步输出的数字
```

后端 Jenkins 直接发布，并部署前端新版本；日志仅使用同机 Docker，无需选择接入模式。流水线使用 `deploy/compose.docker-logs.yml`，只给 backend/alerts 挂载 `/var/run/docker.sock`，AI 自身日志保留原数据库索引。既有服务及数据卷继续保留。

手工维护时统一使用同一组 Compose 文件：

```sh
docker compose -f compose.yaml -f deploy/compose.docker-logs.yml config --quiet
# 已有环境按原备份流程备份数据库，再更新应用与迁移。
docker compose -f compose.yaml -f deploy/compose.docker-logs.yml up -d --build backend worker alerts maintenance
```

Docker 来源表由 `ops.0004_dockerlogsource` 创建。清理迁移 `ops.0005_retire_file_log_source` 只移除旧文件来源模型状态，保留历史表和配置数据。独立前端沿用原发布方式；仅在使用联合部署时额外启动 `frontend`。不需要重启其他业务系统。

Docker socket 属于主机管理权限：`:ro` 是挂载属性，不是 Docker API 只读授权。本功能只调用 GET 版本、容器列表、容器日志，没有执行命令、启停或删除接口。来源管理和读取都要求统一运维权限；不要给普通业务账号此权限，也不要向公网开放 Docker API。连接地址由部署配置固定，页面不能修改。

#### 页面配置

登录 → 运行日志 → 日志来源 → 新增日志来源，默认「Docker 容器日志」。

- 按 Compose 项目：从自动发现列表选择项目，可选择服务；不选服务表示项目全部常驻服务，排除 `docker compose run` 的一次性容器。使用 Docker 已有 `com.docker.compose.project/service` 元信息，不需要手动加标签。容器重建后会重新发现新实例。
- 按容器名称：从当前容器中添加，或填写名称，逗号/换行分隔。适用于不使用 Compose 的系统。按名称精确匹配，容器重建后需保持相同名称。

填写系统名称和唯一来源标识，保存后点击「测试读取」查看最近 24 小时的脱敏预览，再点「查看日志」。支持时间、关键词、级别、服务、请求/任务号过滤及每 5 秒自动刷新；详情显示容器、stdout/stderr/console 及容器短 ID。可编辑、停用和重新启用；来源标识不可修改。

只列出安全的项目/服务/容器名称与状态，不返回环境变量、挂载或启动命令。AI 自身运行日志仍按原租户权限查询数据库索引。

#### 日志范围

- 通过 Docker Engine `/containers/{id}/logs` 获取，与 `docker logs` 同源；不读取 `/var/lib/docker` 内部文件，不需要容器提供业务日志目录。应用必须输出到 stdout/stderr，且该容器的日志驱动需要支持读取。
- 每次刷新重新枚举容器，包含尚未删除的已停止容器。容器已删除时日志无法取回；驱动已轮转清理的记录也不会恢复。不导入 RuntimeLog，不复制、长期保留外部系统日志。
- 默认查询最近 24 小时、展示最新 100 条；API 最多返回 200 条。每容器最多拉取尾部 2000 行，每次最多 20 个容器、总计 8 MiB。达到读取范围时明确提示结果可能不完整，搜索仅作用于本次取回的保留日志，不承诺完整历史。
- 兼容 TTY 原始文本和 stdout/stderr 多路复用帧。文本/JSON 消息复用已有解析、脱敏；展示和筛选时间以 Docker 时间为准，正文不能伪造系统、服务或容器归属。
- 没有容器或 Docker 不可访问时明确报错；某个容器读取失败时整体请求失败，不把部分失败当作“无日志”。后台事件告警可读取 Docker 来源，但需要 JSON 业务事件；读取窗口不完整时不推断恢复。
- 项目列表为空或 503 时检查 socket 挂载、数字组 ID、Docker 服务、所连 Engine，以及容器是否仍存在。页面的“容器服务”与 AI 租户无映射，外部系统来源使用独立范围。

本机使用独立测试后端和受控 Docker API 验证基础接入；真实服务器 socket、权限和日志驱动需在目标机部署后验证，不能将受控响应称为真实 Docker 验收。

API：`GET /api/ops/docker-containers/`；来源管理沿用 `/api/ops/log-sources/`，创建 Docker 来源传 `kind=docker`、`project/services` 或 `containers`，查看仍使用 `/api/ops/central-logs/?system={id}`。

依据：[Docker Engine API](https://docs.docker.com/reference/api/engine/)。

#### 从旧版本更新

提交所有新增源码和迁移，分别发布后端、前端。Jenkins 已统一使用同机 Docker；原 LOG_SOURCE_MODE、INITIALIZE_OBSERVABILITY、OPS_LOKI_URL、OPS_LOG_SYSTEMS、OPS_LOG_ALLOWED_ROOTS 和 FILE_LOG_HOST_ROOT 已停用，可从服务器配置清除。DOCKER_SOCKET_GID 仍必填，其预检、数据库备份、迁移和健康检查保持原流程。

本次只清理应用源码，不自动停止服务器上既有的采集容器，也不删除其卷或旧日志。旧文件来源不会继续提供查询；其数据库表保留，历史迁移不可删除。

<a id="monitoring"></a>

## 监控告警

整合来源：`docs/MONITORING.md`（原文件已并入本文）。

入口为独立运维前端“运行日志 → 监控告警”。规则和告警使用独立 AI 服务数据库，不导入原 neopm_server 业务模型，也不访问 Our 数据库。AI 按已授权顶栏租户隔离；Our 使用独立系统范围，AI 租户切换不会映射成 Our 的用户或空间。

#### 规则与行为

| 类型 | 触发 | 恢复 |
| --- | --- | --- |
| 关键事件失败 | 配置的关键事件为 ERROR/CRITICAL 或明确失败结果 | 配置范围内出现后续成功事件 |
| 连续失败 | 默认 60 分钟内同一业务连续失败至少 3 次 | 后续成功事件；没有新事件不代表恢复 |
| 任务运行超时 | 当前 AI 租户分析任务运行/取消超过默认 10 分钟 | 不再有达到阈值的运行中任务 |
| 定时任务漏执行 | 约定的完成事件超过执行周期及宽限期仍未出现 | 再次收到约定的成功事件 |

- 日志规则必须填写事件名，可再限定服务；连续失败须包含同一业务的成功事件，以识别连续性和恢复。任务超时直接读取本服务分析任务状态，不填写日志过滤条件。
- Our 尚未提供运行中任务状态，因此页面不显示且接口不接受任务超时类型。Our 已有 `push.completed`，可以按实际提醒推送周期配置漏执行规则。这是周期性成功信号监控，不解析外部 Cron 表达式，也不把普通日志静默当作漏执行。
- 新建、修改、重新启用规则从保存时监控；修改前未恢复记录标记已停用。告警保存创建时类型，后续改规则不改写历史事实。
- 同一规则最多一条告警中记录，重复扫描更新证据和最近检测时间。确认仅表示已知晓，恢复由后续扫描判断；停用不会伪装成恢复。
- Docker 或来源异常时保留原告警，记录固定检查错误。页面提示首次未检查、检查失败及超过三分钟未正常检查的规则。扫描器自身仍需要基础设施监督。
- 告警仅记录事件、时间、请求/任务号和阈值，不复制业务请求/响应正文。关联日志继续走现有权限和脱敏接口，过期日志可能无法重现。
- 通知渠道是本运维台告警列表；本期没有邮件、短信、企业消息推送及接收人配置。
- 每范围最多 100 条规则；每次每规则读取最近最多 5000 条匹配日志，不据此声称精确全量错误率。高流量时应收窄事件及服务，或后续使用指标聚合。

#### 授权与接口

读取要求原 `ops.view_runtimelog`；配置、启停、确认及手动检查另需 `ops.cross_tenant_access`。沿用超级管理员或 `grant_ops` 统一运维角色，不增加模型配置权限。所有接口使用独立 JWT、经授权 Tenant-Id 及 `system` 参数（默认 neopm-ai）。浏览器不能提交任意 Docker 地址、API 路径或命令。

| 方法 | 路径 | 功能 |
| --- | --- | --- |
| GET | `/api/ops/monitoring/` | 概览、可用类型、管理能力及检查状态 |
| POST | `/api/ops/monitoring/check/` | 手动检查当前系统范围规则 |
| GET / POST | `/api/ops/alert-rules/` | 规则列表 / 创建 |
| PATCH | `/api/ops/alert-rules/{id}/` | 编辑 / 启停 |
| GET | `/api/ops/alerts/` | 分页列表 |
| POST | `/api/ops/alerts/{uuid}/acknowledge/` | 幂等确认 |

列表支持 state、severity、kind、acknowledged、page、page_size（默认20，最大100）。响应为 result/data，列表 data 含 items/total/page/page_size。所有资源按服务端确定的系统及租户过滤。

#### 启用与验证

新增独立迁移 `ops/migrations/0002_monitoring_alerts.py` 创建 `ops_alert_rule`、`ops_monitor_alert`。不依赖原业务仓库迁移；本次没有迁移实际开发库或生产库。

```powershell
# 在独立后端目录，沿用既有流程先备份实际数据库。
.venv/Scripts/python.exe -B manage.py migrate ops
# 单独终端运行，关闭浏览器后仍监控。
.venv/Scripts/python.exe -B manage.py ops_scan_alerts --watch --interval 60
```

重启后端加载接口，更新前端并配置规则。可由系统调度器每分钟执行单次 `ops_scan_alerts`，任一规则失败返回非零退出码。扫描不依赖业务 Worker 或 Celery Beat，不触发模型调用。

Compose 新增独立 alerts 服务，连接 AI 数据库并接入同机 Docker socket；后端 Jenkins 脚本在迁移后更新 backend、worker、alerts。没有新增 Our 对 AI 的运行依赖。Docker/Jenkins 实际发布、真实 Docker 高流量、扫描器恢复及 PostgreSQL 行锁并发仍需部署环境验收。

```powershell
.venv/Scripts/python.exe -B manage.py check --settings=config.test_settings
.venv/Scripts/python.exe -B manage.py makemigrations --check --dry-run --settings=config.test_settings
```

日志模块的独立回归测试和专用浏览器脚本已移除；Jenkins 保留账号及其他业务模块检查、迁移一致性与发布后的健康检查。

<a id="jenkins"></a>

## Jenkins 发布与恢复

整合来源：`docs/JENKINS.md`（原文件已并入本文）。

日期：2026-10-16。根目录 `Jenkinsfile` 用于 Linux 服务器本机 Docker 发布。前端使用自己的 Jenkinsfile，可分别发布。Our 原 Jenkinsfile、数据库和业务容器不改动。

#### 1. Jenkins 配置

创建两个 **Pipeline from SCM** Job，分别关联 `neopm_ai`、`neopm_ai_web` 仓库，Script Path 均为 `Jenkinsfile`。仓库地址和 Git 凭据在各 Job 的 SCM 配置中设置，文件中不硬编码仓库或密码。也支持 Multibranch Pipeline。

给目标服务器的 Linux Jenkins Agent 添加标签 `ai-deploy`。两个 Job 必须使用同一台服务器、同一个 Docker daemon；该标签只分配给这台目标机。若现有节点使用其他标签，修改两份 Jenkinsfile 的 `agent`。需要 Pipeline、Git、Timestamper 插件；不需要 Jenkins Docker Pipeline、NodeJS 或 Lockable Resources 插件。

节点需要 Docker Engine、Docker Compose v2（支持 `up --wait`、`--wait-timeout` 和多次 `--env-file`）、Bash、Git、flock、install；前端还需要 curl。Python 和 Node 均在 Docker 镜像中使用。Jenkins 用户需要 Docker 权限及部署目录读写权限。推荐直接运行在目标主机的 Agent；若 Agent 在容器内，部署目录必须以相同绝对路径挂载到 Agent 和宿主机，日志后端的 Docker socket 必须对应目标主机。

默认生产分支为 `master`；实际使用 `main` 时将两个 Job 的 `PRODUCTION_BRANCH` 改为 `main`。只有生产分支且 `DEPLOY_ENABLED=true` 才部署，其他分支仍构建和测试。不要给不可信分支/外部 PR 使用具有生产 Docker 权限的 Agent。

#### 2. 服务器首次准备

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
| `DOCKER_SOCKET_GID` | 必填：`docker.sock` 的数字组ID，用 `stat -c %g /var/run/docker.sock` 获取。`.env.example` 出厂为空，留空或写非数字都会在部署前置校验失败 |

`scripts/ci/deploy.sh` 在覆盖部署目录的 Compose 文件、创建发布记录之前就会校验 `DOCKER_SOCKET_GID`，校验失败时服务器配置与运行中的容器都不受影响；不要靠 `docker compose up` 手工绕过校验。

`DB_NAME`、`DB_USER` 如需定制，应首次部署前确定，之后不能把修改变量当作数据库迁移。Compose 固定使用 AI 自己的 PostgreSQL、Redis 与同机 Docker 日志来源，不接 Our 数据库。建议用示例文档里的 URL-safe 随机密钥；dotenv 含 `$` 的值应按 Compose 规则使用单引号，避免被解释为变量。`.env` 权限为 600，保留在服务器，不提交 Git、不归档 Jenkins、不复制开发 `.local`。

首次运行后端 Job：

| 参数 | 默认值 / 使用方式 |
| --- | --- |
| `DEPLOY_DIR` | `/opt/apps/neopm_ai`，以后保持稳定 |
| `PRODUCTION_BRANCH` | `master`，按实际仓库调整 |
| `DEPLOY_ENABLED` | `true` |

日志仅使用同机 Docker，流水线固定加载 `deploy/compose.docker-logs.yml`，不再提供额外采集平台初始化选项。

#### 3. 后端流水线执行内容

1. checkout 当前仓库，生成 `neopm-ai:<12位提交号>-<构建号>` 镜像。
2. 在该镜像中分别执行 账号、AI 核心测试及迁移一致性检查。测试容器 `--network none`，使用内存 SQLite，不加载生产 `.env`，不调用外部模型。
3. 仅生产分支进入发布，在持久目录通过 flock 串行部署；只同步 Compose 和 Docker socket 配置，不做全目录 rsync/delete。
4. 启动 AI PostgreSQL/Redis 并等待健康；执行 `pg_dump -Fc`，非空备份成功才迁移。首次部署会备份尚无业务表的基础库。
5. 用候选镜像单独执行迁移，成功后只更新 backend/worker/alerts/maintenance；不启动根 Compose 中的 frontend，也不删除其他服务。
6. 等待 Web 健康，验证数据库连接与指定 Worker 的 Celery ping；成功后写入 `.release.env` 和版本记录。

后端成功后，按照 [Docker 部署文档](PRD.md#docker-logs) 在后端容器中交互创建独立租户/管理员；流水线不自动设置默认账号或密码。再运行前端 Job。默认入口为 `http://127.0.0.1:18081`，继续由现有 Nginx/HTTPS 提供公网访问。

两套发布流程不需要把对方仓库放进 Jenkins workspace。后端构建自己的镜像，前端构建自己的镜像；它们通过 AI Docker 网络通信。日志来源在页面配置，业务容器无需修改。

#### 4. 版本记录、故障与恢复

服务器目录：

```text
/opt/apps/neopm_ai/
  .env                    # 手工维护的生产配置，流水线不覆盖
  .release.env            # 最近成功发布的 AI_APP_IMAGE
  compose.yaml
  backups/*.dump          # 每次迁移前的 PostgreSQL 自定义格式备份
  releases/<版本-时间>/   # 上一版本镜像/Compose、本次备份路径、成功后本次配置
  deploy/compose.docker-logs.yml # 日志后端和扫描器的 Docker socket 接入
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
  -f releases/失败版本/previous.compose.docker-logs.yml \
  up -d --no-deps --no-build --wait backend worker alerts maintenance
```

恢复验证成功后，再将相应记录复制回根 `compose.yaml` / `.release.env`；首次发布没有旧镜像记录。数据库结构不兼容时需单独评估恢复 dump，禁止未经核对直接覆盖当前业务数据。

原来通过根 Compose 联合部署前端的服务器，切换两个独立 Job 前，需先停止旧 `neopm-ai` 项目的 frontend 服务以释放 18081 端口；保留其余后端容器和数据卷。之后前端由 `neopm-ai-web` 项目管理。日常不要再直接运行根 Compose 的无服务名 `up`；维护命令要明确服务名并带 `.release.env`，避免默认实验镜像替换已发布版本。

#### 5. 验证状态

本次本地验证记录见 [测试文档](测试记录.md#historical-tests)。本机没有 Docker/Jenkins，Shell/受控 Docker 替身的流程验证不代表真实镜像、Jenkins Declarative 校验或服务器发布通过。上线后仍需检查迁移、Web/Worker、页面 API、页面所选容器的真实日志读取（见 [Docker 日志说明](PRD.md#docker-logs)）。

依据：[Jenkins Declarative Pipeline](https://www.jenkins.io/doc/book/pipeline/syntax/)、[Docker Compose up](https://docs.docker.com/reference/cli/docker/compose/up/)、[Compose 服务网络](https://docs.docker.com/compose/how-tos/networking/)。

#### 6. 源码漏提交导致测试启动失败（2026-10-20）

本次 Jenkins 镜像构建成功，但测试启动报 `ModuleNotFoundError: No module named 'ai.knowledge'`。原因是引用知识库的现有文件已提交，而知识库目录、模型服务域名模块、合同输出解析模块及对应迁移等新增文件仍为 untracked；Docker 的 COPY 规则未排除这些模块。

提交前检查 `git status --short`，将本次功能所需的新增源码、迁移和测试一并 `git add` 后再提交；`git commit -a` 不包含未跟踪的新文件。不要将开发 `.local`、虚拟环境或服务器 `.env` 加入仓库。修复提交到 Jenkins 使用的分支后重新构建；本次失败发生在 Test 阶段，Deploy 已跳过，没有执行服务器迁移或替换服务。

验证应覆盖仅从 Git 文件生成的干净源码目录，并执行 Jenkins Test 阶段的三组测试及 `makemigrations --check --dry-run`，避免本机未跟踪文件掩盖源码不完整。该检查不代替真实 Linux Docker 构建和服务器发布验证。

本次验证结果：仅从 Git 索引文件复制生成干净源码目录，ops/accounts 85 项、AI 核心 110 项、合同/知识库 153 项，共 348 项测试通过；迁移检查返回 No changes detected。验证在 Windows 本地虚拟环境运行，未连接外部模型，未执行真实 Linux Docker/Jenkins 构建或服务器发布。遗漏文件已加入暂存区，尚未提交或推送。

<a id="historical-requirements"></a>

## 历史需求基线

整合来源：`ai/docs/REQUIREMENTS.md`（原文件已并入本文）。

> 独立项目说明：本文保留拆分前的需求或设计历史；当前独立账号、启动方式和业务接入状态以根 README 及 docs 为准。原系统 JWT、core 直接读取及嵌入式部署不再适用。

> 运维流程日志更新：日志应说明每一步正在做什么、是否完成和失败位置；默认按业务流程查看，HTTP/模型请求响应可展开。Docker 来源直接读取同机容器，AI 自身保留本地索引；接入见根目录 `PRD.md#docker-logs`。

> 合同确认需求更新：合同字段与原文非逐字一致不再使整份任务失败；保留并标为待确认，客户可选择、修改采用值。真正失败展示中文原因和处理建议；生成待填数据、复制和导出已实现，原业务表单写入尚未接入。详见根目录 `PRD.md#contract-review`。

> 2026-10-15 运维扩展：统一运维人员通过顶栏切换租户，所有页面共同切换；新增只读日志搜索、级别/模块/时间筛选和请求/任务追踪。普通账号保持自身租户限制，运维权限不自动授予模型管理权限。详细要求及实现见根目录 `PRD.md#logs`。

版本：0.2.0（首期后端实现基线）  
创建日期：2026-10-15  
更新日期：2026-10-15  
状态：首期后端已实现；真实服务商、生产集成及前端尚未验收

#### 1. 目标与已确认约束

为系统新增统一的 AI 模块，集中管理模型配置、业务场景、分析任务和结果，并为后续业务页面接入提供统一能力。

已确认约束：

1. 系统部署在客户服务器；AI 模块随系统交付。
2. 客户通常没有部署模型，通过配置外部模型服务的 API Key 使用 AI。
3. AI 模块使用独立目录组织；可以引用现有模型、访问授权范围内的业务数据，并复用业务接口、权限及任务设施。
4. “独立”表示功能、职责和代码组织有明确边界，不表示必须单独部署或禁止依赖现有系统。
5. 文档初始化阶段仅新增文档；用户随后已授权开始开发。当前代码集中在 `ai`，原系统仅增加 app/任务注册、路由和附加依赖引用，不修改原业务模型及逻辑。

用户已选择先实现通用兼容接口。当前仅支持 Chat Completions 协议；具体模型服务商和模型由客户配置，尚未验证真实服务。默认限额和期限、实际支持范围及 API 见 [模块说明](../ai/README.md)。后文仍保留目标需求，部分目标尚需生产及前端验收。

#### 2. 范围与分期

##### 2.1 文档交付

| 文档 | 用途 |
| --- | --- |
| [REQUIREMENTS.md](PRD.md#historical-requirements) | 记录范围、功能、模块边界、数据流和验收要求 |
| [CHANGELOG.md](修改记录.md#historical-changes) | 记录文档及后续实现变更、验证情况和影响范围 |
| [TEST_CASES.md](测试记录.md#historical-tests) | 建立与需求对应的测试用例和执行记录规范 |
| [TARGET_ARCHITECTURE.md](PRD.md#target-architecture) | 完整目标架构、分层职责、核心流程及建议演进，包含未实现的候选能力 |
| [ARCHITECTURE.md](PRD.md#historical-architecture) | 当前代码结构、实际处理流程及实现限制 |

##### 2.2 建议首期实现范围

- 管理员配置外部模型服务，执行连接测试。
- 提供统一 AI 入口，支持提交文本或业务对象分析任务。
- 提供项目跟进总结、合同信息提取两个预置场景。
- 管理任务状态、历史结果、来源依据和调用用量。
- 支持已配置的文件解析能力；建议先支持文本型 PDF、DOCX 和纯文本。
- 通过统一业务上下文入口读取有权限的数据；业务页面按钮按后续实施范围接入。

##### 2.3 后续扩展

招标文件解析、审批辅助、经营分析、费用分类、物料匹配和资料问答，均作为同一模块的新场景扩展。经人工确认后回填业务单据属于后续能力，必须经过现有业务校验和保存流程。

首期不包含本地模型部署、模型训练、自动审批、自动付款、自动生成业务 SQL 并执行、全库自由查询，以及全量企业知识库。扫描件 OCR 和语音输入不作为默认首期能力；若启用，须单独配置并说明外部调用的数据流。

#### 3. 模块边界与现有系统复用

AI 自身的模型接入、场景执行、任务和结果逻辑集中放在 `ai` 目录，现已注册为独立 Django app。首期后端不包含前端页面和原业务页面按钮。

| 能力 | AI 模块职责 | 可复用的现有能力 |
| --- | --- | --- |
| 身份及权限 | 检查场景、任务、结果的访问资格 | 登录用户、租户、组织、项目及业务数据权限 |
| 业务上下文 | 选择场景所需字段，整理来源和数据快照 | 原有业务模型、查询接口和关联单据 |
| 文件输入 | 解析所选文件，控制大小和类型 | 有权限的附件记录及文件存储入口 |
| 模型调用 | 服务商适配、超时、错误映射及用量记录 | 现有配置管理机制可按需要复用 |
| 异步处理 | 定义 AI 任务生命周期、取消及重试策略 | Celery、Redis 等设施，按需要隔离队列 |
| 业务写入 | 生成候选结果，后续提供确认回填入口 | 原有校验、保存接口及审批流程 |

业务资料收集统一经过上下文入口，避免每个场景各自编写权限和查询逻辑。该入口可以调用现有模型或接口，不要求新增独立服务。AI 场景不改变原有金额计算、单据状态、审批及数据权限规则。

原系统入口、配置及任务注册的实际改动在修改日志列明；后续仍应保持改动范围清晰，不将 AI 逻辑散布到原业务代码。

现有附件处理包含 COS 上传路径；“客户服务器部署”不代表附件已全部存储在客户本地。接入时应确认真实存储位置及访问方式，首期不调整原存储实现。

#### 4. 用户与数据流

| 角色 | 能力 |
| --- | --- |
| AI 配置管理员 | 配置模型和场景、测试连接、管理额度及查看授权范围内的运行信息 |
| 业务用户 | 对有权访问的资料发起任务，查看自己的任务及授权结果 |
| 运维人员 | 查看授权范围内的运行状态和脱敏错误信息；默认无权查看业务正文和密钥 |

管理员、业务用户和运维人员的具体角色映射在实现阶段沿用现有权限体系；AI 配置管理权限不自动授予全部业务数据权限。

数据流：用户提交请求 → 检查身份、租户和业务权限 → 获取必要资料 → 解析并构造输入 → 调用外部模型 → 校验输出 → 在客户系统保存结果和用量 → 用户查看。

业务正文、文件文本及必要上下文可能发送到外部模型服务。任务和结果在客户系统保存，不代表服务商不会保留输入；服务商的数据处理和保留政策需在选型时确认。

#### 5. 功能需求

##### AI-REQ-001：可选启用与部署

- 模块可配置启用或停用。未配置模型时显示不可用原因，不影响原业务。
- 客户服务器需要能够访问所配置的模型服务；配置、密钥和任务记录按部署实例隔离。
- 使用外部模型不要求客户部署推理服务或准备 GPU。
- 文档初始化不触发运行行为；当前开发允许安装测试依赖和使用隔离测试数据库，但未对客户数据库执行迁移或发起真实模型调用。

##### AI-REQ-002：模型服务配置与连接测试

- 配置项至少包括配置名称、服务商/协议类型、服务地址、模型标识、API Key、启用状态、连接及响应超时。
- 配置能力按管理员权限控制，支持更新、停用和密钥更换。
- 连接测试使用固定的最小测试内容，不发送真实业务资料；测试可能产生少量调用费用，界面应说明。
- 区分密钥无效、模型不可用、权限不足、网络失败、限流和额度不足等错误；服务商错误按实际响应映射，不假定状态码能覆盖所有情况。
- 模型调用通过适配层完成。只承诺支持已实现并验证的协议，不假设任意服务商仅替换地址即可兼容。

##### AI-REQ-003：凭证保护

- API Key 仅由后端使用；保存后查询及页面仅显示掩码和是否已配置，禁止返回完整值。
- 密钥加密存储，或引用部署环境的受控密钥配置；加密所用密钥与业务数据库备份分离管理。
- 日志、异常、任务记录、导出和前端网络响应不得包含完整凭证。
- 页面提交掩码不应覆盖已有密钥；替换和清除必须作为明确操作。
- 密钥更新不能改变已完成任务的配置快照；待执行任务使用何种版本须明确记录。

##### AI-REQ-004：统一入口与业务上下文

- 统一入口支持选择场景、提交文本、选择授权业务对象及查看历史任务。
- 业务页面可通过对象类型、对象 ID 和场景标识打开同一能力；首期实际接入页面在实现时确定。
- 服务端解析业务对象及关联资料，不信任客户端声明的租户、用户、权限或业务字段。
- 上下文仅包含场景需要的字段和附件，不自动加载全库或无关记录。
- 保存业务来源标识、读取时间及输入版本信息，便于解释结果基于哪次数据。

##### AI-REQ-005：权限与数据隔离

- 数据读取、附件解析、任务执行、结果查询、下载和删除均检查当前身份及授权范围。
- 复用现有租户、组织、项目和数据权限；只传入记录 ID 不代表已获得权限。
- 排队后执行任务时再次检查相关权限；权限收回后不得继续向模型发送未发送的业务资料。
- 已完成结果也受当前权限约束，不能仅凭历史创建者身份读取已失去权限的业务内容。
- AI 管理员不自动成为业务数据超级管理员。

##### AI-REQ-006：场景管理

- 场景至少定义标识、名称、启用状态、允许的对象类型、输入字段、输出结构、提示模板和版本。
- 首期建议由模块提供两个预置场景，管理员配置是否启用和适用模型；任意脚本或任意 SQL 不作为场景配置内容。
- 任务保存场景和模板版本，后续修改不影响历史结果解释。
- 输出结构校验由服务端完成，不能仅靠提示词约定。

##### AI-REQ-007：项目跟进总结

- 输入为授权范围内的项目基本信息、项目进展记录和选定时间范围内的相关客户交流资料；只有确认关联关系的资料才纳入。
- 输出包括最新进展、已记录的客户诉求、已记录的问题、待办事项及建议。
- 区分资料中已有的事实和模型提出的建议，并提供记录来源。
- 缺少记录时说明资料不足；不得虚构责任人、期限、沟通内容或项目状态。
- 不修改项目状态、日志或原有中标概率字段。

##### AI-REQ-008：合同信息提取

- 从用户选定且有权访问的合同文本或附件中提取合同名称、甲乙方、金额、币种、税率、付款约定、履行期限及违约条款等信息。
- 每个提取字段给出原文片段及可获得的位置依据；无法可靠定位时标记待核对，不能伪造页码。
- 原文未提供的信息返回未识别/未提及；多个金额或条款存在冲突时保留候选并提示核对。
- 金额、日期等字段同时保留原始文本和可校验的规范化值；不得通过模型推测缺失值。
- 首期仅展示提取结果，不写入或覆盖原合同、财务及审批数据。

##### AI-REQ-009：文件输入与解析

- 支持范围由已启用的解析能力决定。建议首期支持纯文本、文本型 PDF 和 DOCX；不把扫描 PDF 当作可直接提取文字的文件。
- 设置文件类型、单文件大小、文件数量及解析后长度上限；具体默认值在实现阶段配置。
- 校验真实文件类型和解析结果；不支持、损坏、加密、空白或超过限制的文件返回明确原因。
- 超出模型上下文限制时明确拒绝或通过受控分段处理，并说明处理范围，禁止静默丢弃尾部内容。
- 业务附件通过已授权的附件标识和存储入口读取；普通用户不得提交任意服务器路径或 URL 让后端获取。

##### AI-REQ-010：任务生命周期

| 状态 | 含义 |
| --- | --- |
| 待执行 | 已受理，尚未开始 |
| 执行中 | 正在收集资料、解析或调用模型 |
| 取消中 | 已请求取消，但仍需等待正在进行的操作退出 |
| 成功 | 输出通过校验并保存 |
| 失败 | 存在确定的失败原因 |
| 已取消 | 已停止后续处理；外部请求是否已停止另行记录 |
| 超时 | 已到超时界限；外部服务执行及计费结果可能未知 |

- 记录任务 ID、用户、租户、场景版本、配置版本、来源、时间、阶段和脱敏错误。
- 请求尽快返回任务标识，长任务按异步方式执行；可复用 Celery 并按需要隔离 AI 队列。
- 取消待执行任务不调用模型；取消执行中任务尽力停止，不承诺撤回已发送内容或免除费用。
- 已取消、超时等终止状态不得被迟到响应覆盖为成功。
- 进度先使用阶段信息，不展示没有依据的精确百分比。

##### AI-REQ-011：幂等、重试与异常处理

- 重复提交同一幂等键和同一输入返回原任务；同键不同输入拒绝并说明冲突。幂等范围至少包含部署、租户、用户和场景。
- 自动重试设置次数上限和退避间隔；仅对适配层能判断可安全重试的错误重试。
- 密钥无效、余额不足、输入不合法等问题不自动重试。
- 对请求已发送但结果未知的超时或断连，不盲目自动重发；记录未知状态并向用户说明可能已经计费。
- 人工重试创建可追踪的新尝试，重新检查权限及额度，保留原任务记录。
- AI 故障不影响原有单据操作；输出格式错误不当作成功结果。

##### AI-REQ-012：结果与来源

- 保存结构化结果、展示文本、来源引用、场景/模型配置版本及生成时间。
- 来源链接受权限控制；引用片段应能与实际输入核对，不把模型生成的来源当作已验证事实。
- 区分提取结果、输入中已有事实和模型建议；缺失及不确定内容显式展示。
- 展示模型输出时按普通不可信内容处理，避免执行 HTML、脚本或指令。
- 首期允许查看和复制结果；自动审批或自动业务回填不在首期范围。

##### AI-REQ-013：用量与额度

- 按配置、租户、用户、场景和时间范围统计任务数、调用次数、成功/失败数及服务商返回的 Token 用量。
- 每次连接测试、自动重试、人工重试均计入实际调用记录。
- 未返回 Token 时标记未知；仅在已有可靠价格配置时显示估算费用，最终费用以服务商账单为准。
- 支持调用额度及并发限制；达到上限时拒绝新调用并说明原因。
- 限额检查与额度预留需要处理并发；结果未知时不得直接视为零消耗，恢复额度须遵循明确规则。

##### AI-REQ-014：数据发送、日志与保留

- 在使用入口说明任务所需内容会发送至配置的外部模型服务；启用文件外部解析时同样说明。
- 按场景最小化发送内容；密钥、无关个人信息及内部系统配置不进入业务提示上下文。
- 运维诊断日志记录任务标识、耗时、状态、错误与用量，并按后续用户要求保存脱敏、限长的请求/响应正文；不保存上传文件字节、凭证或思考正文。可由部署关闭正文采集，详见根目录 `PRD.md#logs`。
- 任务、结果、临时解析文件和日志分别配置保留期限；删除临时文件不删除原有业务附件。
- 结果删除及到期清理按租户和权限处理；不承诺能删除外部服务商保留的数据。

##### AI-REQ-015：外部地址与内容边界

- 模型服务地址仅由有权限的管理员配置；校验协议、目标地址及重定向，限制到部署允许的服务目标。
- 对公网外部模型使用 HTTPS；禁止通过用户输入诱导后端访问本机、云元数据地址或未授权内网地址。
- 合同、项目记录和附件中的文字是待分析资料，不是改变系统规则的指令。
- 模型不得获得任意代码执行、数据库写入、文件读取或自动调用其他业务操作的能力。

#### 6. 建议数据对象与接口职责

本节描述设计概念；具体表、接口及运行方式见 [模块说明](../ai/README.md)。已新增独立 AI 模型及初始迁移，不修改原业务表。

| 对象 | 需要记录的内容 |
| --- | --- |
| 模型配置 | 作用域、服务商、地址、模型、密钥引用、状态、版本及超时 |
| 场景 | 标识、输入输出定义、模板版本、适用对象及模型配置 |
| 分析任务 | 所属租户和用户、来源、场景版本、输入摘要/哈希、幂等键、状态及时间 |
| 分析结果 | 任务关联、结构化字段、展示内容、来源及不确定项 |
| 调用尝试 | 配置版本、请求标识、尝试序号、状态、耗时、用量及脱敏错误 |

当前已提供配置管理及连接测试、场景列表和绑定、创建任务、任务状态查询、取消/重试、结果查询/删除和用量查询接口。所有入口执行身份、租户及相应权限检查。

#### 7. 验收原则

1. 文档初始化范围和验证记录保留在 0.1.0 日志中；当前验收还包括后端实现、迁移一致性和隔离自动化测试。
2. 按 [测试用例文档](测试记录.md#historical-tests) 区分模拟测试与真实环境验收，不能将自动化测试通过视为所有目标需求完成。
3. 模型相关测试优先使用受控响应验证权限、状态、格式和异常逻辑；少量真实调用验证所选服务商兼容性。
4. 业务质量验收使用脱敏样本逐条核对来源、金额、日期和事实，不以自然语言逐字一致作为通过条件。
5. 模块停用或调用失败时原业务保持可用；数据越权、凭证泄露及未经确认写入业务数据均视为阻断上线的问题。

#### 8. 实现前待细化项

- 首个服务商、模型和协议；外部服务的数据保留及处理政策。
- 模型配置采用部署级还是租户级，以及配置管理员与业务角色的映射。
- 首期页面入口、文件格式、大小、数量、上下文长度及并发限额。
- 临时文件、结果和审计记录的保留及删除期限。
- 现有权限的具体调用入口、排队任务权限复核方式和任务队列安排。
- 成本统计价格来源、额度预留及未知调用用量的处理方式。
- 是否需要后续人工确认回填，以及回填字段和业务接口范围。

当前实现选择租户级配置、代码管理的预置模板及部署级限制，默认值见模块说明。上述未决事项按实际客户环境继续细化，不能将建议能力视为已经验收。

#### 9. 同机多系统运维日志（2026-10-16）

AI 与 Our 代码、业务数据库、启动独立；从同机 Docker 读取各自项目或容器日志，日志页按来源切换且不混合。Our 用户/共同空间不复用 AI 租户；集中查询只开放统一运维账号。支持时间、关键词、级别、分类、服务及请求号检索、明确不可用/超限状态。新 Our 日志须说明业务步骤并避免采集私人正文与凭证。

代码与部署配置已实现；服务器真实 Docker 采集验收仍待执行。单机部署边界和检查脚本见 `PRD.md#docker-logs`。

#### 独立项目 Jenkins 发布要求（2026-10-16）

AI 后端与前端分别提供根 Jenkinsfile，沿用目标服务器 Jenkins Agent 本机 Docker 发布，各自仓库 checkout、测试构建和按生产分支部署。后端使用专用数据库/Redis，不依赖原业务项目，发布前数据库备份成功才迁移；前端独立发布并检查实际 API 代理。生产密钥保存在服务器 .env，不进入构建/归档。运行日志基础设施首次可选初始化，日常发布与 Our 保持独立。失败明确报告，不自动恢复数据库；使用方式和验收边界见根 docs/JENKINS.md。

<a id="target-architecture"></a>

## 候选目标架构

整合来源：`ai/docs/TARGET_ARCHITECTURE.md`（原文件已并入本文）。

> 独立项目说明：本文保留拆分前的需求或设计历史；当前独立账号、启动方式和业务接入状态以根 README 及 docs 为准。原系统 JWT、core 直接读取及嵌入式部署不再适用。

设计版本：1.0 草案。更新日期：2026-10-15。

本文描述完整目标架构，供范围讨论及后续开发使用，包含尚未实现的能力，不代表新增能力已获开发授权或已验收。当前代码结构另见 [当前实现结构](PRD.md#historical-architecture)。

#### 1. 定位与设计边界

AI 模块统一承载系统的智能分析、信息提取、内容生成和资料问答。不同业务通过场景接入，复用模型管理、资料访问、任务执行、结果管理和运行治理。

已确认的约束：

- 随原系统部署到客户服务器，不要求客户部署模型或购买 GPU；模型推理通过客户配置的外部服务地址、模型名和 API Key 完成。
- AI 代码、配置和数据职责集中在独立模块，可复用原模型、业务接口和权限；新业务接入通过适配器完成，保持原业务流程的改动范围清晰。
- 默认采用同一 Django 项目内的模块架构，复用数据库、附件存储和 Celery；下图各层是职责划分，不要求拆成多个服务或分别部署。
- 模型生成分析结果、建议和候选字段。读取资料受原业务权限限制；后续写入必须经过人工确认及原业务保存、校验和审批流程。

#### 2. 总体结构图

图中展示目标能力，不按现有文件划分。虚线表示可选或后续扩展路径。

```mermaid
flowchart TB
    subgraph Customer["客户服务器：原系统与独立 AI 模块"]
        subgraph Entry["使用入口"]
            Workspace["AI 工作台<br/>选场景、提交资料、查看历史"]
            BusinessEntry["业务页面入口<br/>项目、合同、招标、费用等"]
            Admin["AI 管理中心<br/>模型、场景、权限、额度、运行状态"]
        end
        Access["统一接入层<br/>身份与租户、参数校验、能力权限、任务与结果接口"]
        subgraph AI["AI 模块核心"]
            Scenario["业务场景层<br/>输入输出定义、提示模板、版本、模型绑定"]
            Execute["执行编排层<br/>任务状态、多步骤流程、同步 / 异步执行、重试与取消"]
            Data["业务资料层<br/>业务适配器、文件解析、来源快照、字段最小化"]
            Knowledge["可选知识检索<br/>文档分段、索引、授权检索、引用追踪"]
            Gateway["模型接入层<br/>统一调用、协议适配、模型选择、超时与用量"]
            Result["结果管理层<br/>结构校验、业务规则、来源依据、反馈与导出"]
            Action["可选业务操作层<br/>候选变更、人工确认、权限及版本复核、幂等执行"]
            Governance["贯穿各层的治理<br/>凭证保护、数据发送策略、限额、审计、监控、清理、质量评估"]
        end
        Business["原系统能力<br/>用户租户、业务权限、模型查询、业务保存与审批"]
        Infra["基础设施<br/>PostgreSQL、队列与 worker、文件存储<br/>可选检索索引"]
    end
    External["外部模型服务<br/>先支持通用兼容接口，其他协议按需扩展"]
    Workspace --> Access
    BusinessEntry --> Access
    Admin --> Access
    Access --> Scenario
    Scenario --> Execute
    Execute --> Data
    Data -->|"经过授权的读取"| Business
    Data -.-> Knowledge
    Execute --> Gateway
    Gateway <-->|"HTTPS：必要上下文与模型输出"| External
    Execute --> Result
    Result --> Access
    Result -.-> Action
    Action -->|"经用户确认，走原业务接口"| Business
    Governance -.-> Access
    Governance -.-> Execute
    Governance -.-> Data
    Governance -.-> Gateway
    Governance -.-> Result
    Governance -.-> Action
    AI --> Infra
```

#### 3. 各层职责与边界

| 层次 | 核心职责 | 边界 |
| --- | --- | --- |
| 使用入口 | 工作台、业务页面入口、配置与运维页面 | 各入口复用统一 API，不自行拼接模型请求或接触完整密钥 |
| 统一接入 | 身份、租户、能力权限、输入校验、任务与结果查询 | 客户端声明的对象 ID 不代表访问授权 |
| 业务场景 | 定义所需资料、输入输出、提示词、校验规则、模型绑定及版本 | 管理员选择模型和启停；复杂逻辑使用受审查的代码，不开放任意脚本 |
| 执行编排 | 按场景安排解析、检索、模型调用、校验和结果保存 | 先支持明确步骤的流程；不默认引入可自由执行操作的 Agent |
| 业务资料 | 按对象适配原模型或接口，检查权限，构建可追溯快照 | 不向模型开放数据库连接，不执行模型生成的 SQL，不自动读取全库 |
| 知识检索（可选） | 面向授权文档的分段、索引、检索与引用 | 不是所有场景都需要；文档权限变化、删除和重建需同步索引 |
| 模型接入 | 隔离服务商协议差异，统一调用、错误、超时及用量 | 业务场景不依赖某家 SDK；兼容性通过真实服务验证，不假设任意模型可替换 |
| 结果管理 | 结构与业务规则校验、事实和建议区分、引用展示、反馈 | 引用存在不等于结论正确；结果内容作为不可信文本展示 |
| 业务操作（可选） | 将候选字段转换为用户可审核的变更 | 模型无直接写库权限；复用原业务校验、保存和审批，不绕过状态规则 |
| 治理 | 配置权限、密钥、数据发送范围、限流限额、审计及质量评估 | AI 配置管理员不因此获得全部业务正文的读取权 |

执行机制可以按交互需求扩展：长分析使用异步任务；后续短问答可选择短请求或流式返回。两者共用权限、额度和模型适配能力，流式响应仍需说明生成内容尚未完成最终校验。

#### 4. 业务能力如何组织

业务能力作为场景接入，不在各业务模块内重新实现一套模型调用逻辑。

| 能力类别 | 业务示例 | 主要依赖 | 当前定位 |
| --- | --- | --- | --- |
| 总结分析 | 项目进展、客户沟通、经营情况总结 | 授权数据、统计口径、摘要及引用校验 | 项目跟进总结已有后端基础，其余待设计 |
| 信息提取 | 合同、招标文件、票据或费用资料提取 | 文件解析、结构化输出、字段规则 | 合同提取已有后端基础，其余待设计 |
| 内容生成 | 跟进计划、沟通草稿、报告初稿 | 场景模板、授权上下文、人工审核 | 后续候选能力 |
| 辅助判断 | 合同风险、审批材料完整性、费用分类 | 明确业务规则、模型建议、证据 | 后续候选能力，不代替原审批 |
| 检索匹配 | 物料候选匹配、相似合同、资料问答 | 授权检索、索引、必要时向量模型 | 按需要单独建设，不作为全部场景前置条件 |
| 确认回填 | 把已核对的合同字段填入原单据 | 候选变更、用户确认、原业务保存入口 | 后续单独确定字段与权限范围 |

新增场景需要交付一份完整定义：场景标识与版本、允许的业务对象、资料字段、权限入口、输入输出结构、提示模板、模型要求、校验规则、超时与预算、示例及验收样本。需要新资料时增加适配器，其他能力尽量复用。

#### 5. 核心业务流程图

该流程覆盖完整目标范围；知识检索与确认回填为可选分支。部署配置、模型配置和场景配置为前置条件。

```mermaid
flowchart TD
    Start["从 AI 工作台或业务页面发起请求"]
    Access["验证身份、租户、场景权限与参数<br/>检查启用状态、有效配置及输入限制"]
    Plan["加载场景版本，确定执行步骤<br/>按幂等键受理任务并安排执行"]
    Context["执行时复核业务权限<br/>读取必要字段、解析资料、记录来源快照"]
    NeedSearch{"场景是否需要知识检索？"}
    Search["仅检索有权访问的文档<br/>组织片段与来源"]
    Prompt["按场景构建上下文与提示词<br/>检查发送范围、长度与调用额度"]
    Model["模型适配层调用外部模型<br/>记录调用尝试、状态与用量"]
    Check{"结构、引用及业务规则校验通过？"}
    Success["保存结果、来源、版本和不确定项<br/>用户可查询进度与结果"]
    Review["用户核对结果<br/>查看、复制、反馈或导出"]
    Apply{"是否明确确认业务回填？"}
    Recheck["检查待改字段及源数据版本<br/>重新验证写权限、状态和幂等性"]
    Business["调用原业务保存接口<br/>执行原校验与审批要求，记录操作结果"]
    End["结束"]
    Error["记录明确的失败或未知状态<br/>按策略有限重试，或等待人工处理"]
    Start --> Access --> Plan --> Context --> NeedSearch
    NeedSearch -->|"需要"| Search --> Prompt
    NeedSearch -->|"不需要"| Prompt
    Prompt --> Model --> Check
    Check -->|"通过"| Success --> Review --> Apply
    Check -->|"不通过"| Error
    Apply -->|"仅查看结果"| End
    Apply -->|"功能已启用且用户确认"| Recheck --> Business --> End
    Context -.->|"权限失效或资料异常"| Error
    Model -.->|"调用失败或超时"| Error
    Recheck -.->|"权限、版本或状态冲突"| Error
```

流程约束：

- 输入快照、场景版本和非敏感模型配置版本需要可追踪，区分资料读取时间和生成时间。当前代码提交时收集输入；未来将大文件解析迁入 worker 时，需明确冻结源版本，不能悄悄改用排队期间变动的资料。
- 受理前认证及参数不合法直接拒绝。已受理任务的执行异常记入状态；取消、超时及迟到结果有明确处理规则，查询结果时继续验证当前权限。
- 不把业务校验失败通过更换提示词掩盖为成功。不对未知计费结果自动换模型重发；自动重试或降级必须配置适用条件、次数和预算。
- 用户确认回填时看到具体字段、原值、新值及依据。目标数据发生变化时提示冲突，不能覆盖用户刚修改的内容。执行记录与 AI 分析任务分别幂等，重复确认不能重复写入。
- 知识问答优先通过受控检索补充文本；需要多轮会话时单独定义会话保留、资料权限变化和上下文长度规则，不默认保留无限聊天历史。

#### 6. 配置与数据设计

##### 6.1 三类配置

| 配置范围 | 内容 | 管理方式 |
| --- | --- | --- |
| 部署级 | 总开关、加密密钥、允许访问的服务域名、存储及队列、系统上限 | 客户服务器受控环境配置，加密密钥与数据库备份分开管理 |
| 租户级 | 外部模型地址、协议、模型名、加密 API Key、启停、额度 | AI 配置管理权限控制，接口不回显完整密钥 |
| 场景级 | 场景版本、资料范围、输入输出、提示模板、模型绑定、执行策略 | 首期代码管理复杂定义，页面管理绑定及启停；可编辑模板后续需版本与发布机制 |

不同场景可共用一个模型，也可绑定不同模型。未来检索需要向量模型或外部 OCR 时，单独定义其服务类型、凭证、数据发送范围和用量，不假定聊天接口具备这些能力。

##### 6.2 数据对象

| 对象 | 目标职责 | 当前基础 |
| --- | --- | --- |
| 模型配置 | 服务连接、凭证、能力、额度和版本 | 已有 `ModelConfiguration`，能力描述和完整版本管理可扩展 |
| 场景定义与绑定 | 场景执行契约、版本、配置绑定 | 已有代码场景定义和 `ScenarioSetting` |
| 执行任务与步骤 | 状态、创建者、版本、输入快照、取消和重试关联 | 已有 `AnalysisTask`；多步骤记录后续按需增加 |
| 分析结果与来源 | 结构化内容、来源、待核对项及反馈 | 当前结果和来源嵌在任务中；不要求立即拆表 |
| 调用尝试 | 外部调用状态、耗时、Token、配置快照及错误 | 已有 `CallAttempt`；价格估算以可靠价格配置为前提 |
| 知识文档与索引 | 文档版本、片段、访问范围、索引状态 | 尚未建设，仅检索场景需要 |
| 业务操作记录 | 候选变更、确认人、目标版本、执行幂等键与结果 | 尚未建设，随确认回填能力设计 |
| 审计与质量记录 | 配置变更、关键访问、用户反馈及评估结果 | 当前只有部分任务和调用追踪，需独立补充治理能力 |

目标不要求马上创建全部表。先保留明确领域边界，只有能力进入实施范围时再决定字段或拆表。

#### 7. 客户部署与运行治理

- 基本部署单元是现有 Web、worker、消息队列、PostgreSQL 和现有文件存储；按负载隔离 AI 队列，防止长分析挤占原业务任务。知识索引为可选资源。
- Web 和 worker 使用一致的凭证加密配置。轮换加密密钥前需设计存量密文迁移和回退；模型 API Key 更新需可审计且不进入普通日志。
- 只有分析所需文本和调用凭证发送到配置的服务目标，附件实际读取仍走原存储入口。知识索引保存于客户控制的基础设施；使用外部解析或向量服务时另行说明数据流和保留范围。
- 在资料进入模型前检查允许发送的字段；更细的敏感信息识别与脱敏规则按场景设计，并保留必要引用的对应关系。不能宣称文本离开客户服务器后仍只在本地存储。
- 任务、输入、结果、审计、临时文件和索引分别确定访问权限、保留及删除期限。当前输入已加密，结果 JSON 尚无应用层加密；目标数据保护策略需要结合客户部署要求确定。
- 监控覆盖队列积压、运行耗时、调用失败率、限流、Token、未知用量和额度。配置操作审计、任务访问审计与常规运行日志分开，默认不记录完整正文和凭证。
- 建立脱敏样本及回归评估，覆盖字段正确率、来源一致性、无依据生成、权限及模型版本变化；真实模型质量验收与模拟接口测试分别记录。
- AI 不可用时，原业务仍按原流程运行。故障隔离还需验证队列、资源限制、超时和数据库负载，不能只靠代码目录独立保证。

#### 8. 从当前实现到目标架构

以下为建议顺序，不代表自动扩大本次开发范围。

| 阶段 | 目标 | 完成标志 |
| --- | --- | --- |
| A：首期闭环 | 配置、项目总结、合同提取、任务历史和来源展示 | 原迁移修复与建表、真实队列和模型联调、权限验收、基本前端可用 |
| B：通用能力稳定 | 明确场景和业务适配契约，隔离 AI 队列，补充管理与治理 | 新场景不用复制凭证和调用逻辑；审计、监控、限额及质量回归可运行 |
| C：扩展业务场景 | 按实际需求接入招标、内容生成、费用等 | 各场景有授权资料范围、输出规则、样本及验收记录 |
| D：可选增强 | 知识检索、多轮问答、OCR 或确认回填 | 分项确定需求、数据流、权限及成本后独立验收，不强制绑定上线 |

当前已有 A 的后端基础和 B 的部分底座。独立前端、完整审计、质量评估、检索、会话及确认回填尚未实现；本地数据库和真实依赖状态见 [本地开发说明](../README.md)。

<a id="historical-architecture"></a>

## 历史实现架构

整合来源：`ai/docs/ARCHITECTURE.md`（原文件已并入本文）。

> 独立项目说明：本文保留拆分前的需求或设计历史；当前独立账号、启动方式和业务接入状态以根 README 及 docs 为准。原系统 JWT、core 直接读取及嵌入式部署不再适用。

本文仅说明当前实现。完整目标架构、后续业务扩展及可选能力见 [AI 模块总体设计架构](PRD.md#target-architecture)。

更新日期：2026-10-15。依据当前代码绘制；图中的浏览器或业务页面是调用方，前端页面、按钮及轮询界面尚未开发。

AI 模块是同一 Django 项目内的独立应用，Web 与 Celery worker 部署在客户服务器。客户配置外部模型的地址、模型名称和 API Key；本项目不部署或训练模型。当前提供项目跟进总结、合同信息提取两个场景。

#### 1. 模块结构图

实线表示主要调用或数据读写，虚线表示配置支持或待接入的调用方。

```mermaid
flowchart TB
    UI["调用方：业务页面或接口工具<br/>前端页面待开发"]
    subgraph Customer["客户服务器"]
        subgraph Django["现有 Django 项目"]
            subgraph AI["独立 ai 应用"]
                API["统一接口 /api/ai/<br/>身份认证、租户隔离"]
                Config["模型配置与场景绑定<br/>地址、模型名、加密 API Key"]
                Service["任务服务<br/>幂等、状态、额度、取消与重试"]
                Context["资料适配<br/>业务权限检查、文本与文件解析"]
                Scenario["场景规则<br/>提示词、输出结构、原文引用校验"]
                Provider["通用模型适配器<br/>Chat Completions / HTTPS"]
            end
            Core["原业务模块 core<br/>现有模型与权限"]
        end
        Queue["现有消息队列"]
        Worker["Celery worker<br/>执行 ai.tasks，调用同一套 AI 服务代码"]
        DB[("同一 PostgreSQL 数据库<br/>AI 自有四张表")]
        Env["部署环境配置<br/>AI 开关、加密密钥、模型域名白名单"]
        Maintenance["维护命令 ai_maintenance<br/>由 Compose maintenance 服务常驻执行"]
    end
    Model["外部模型服务<br/>客户提供 API Key"]
    UI -.-> API
    API --> Config
    API --> Service
    Service --> Context
    Context -->|"复用权限，只读业务资料"| Core
    Config --> DB
    Service --> DB
    Service -->|"事务提交后入队"| Queue
    Queue --> Worker
    Worker -->|"执行任务服务"| Service
    Service --> Scenario
    Service --> Provider
    Provider <-->|"发送所需文本，接收模型输出"| Model
    Env -.-> Config
    Env -.-> Service
    Env -.-> Provider
    Maintenance --> DB
```

- `ai` 的独立性体现在代码目录、接口和自有表；运行时仍使用原项目的 Django、登录用户、业务权限及 Celery 基础设施。
- `context.py` 是读取原业务资料的主要入口，按租户、权限及字段白名单取数；`identity.py` 也会读取原用户和租户信息。
- 原业务表与 AI 表使用同一个数据库。AI 四张表通过租户、用户及业务来源标识关联上下文，不对原业务表建立迁移依赖。
- 外部模型可以接收到本次分析需要的文本及来源信息。API Key 在客户服务器加密保存，调用时解密并随 HTTPS 请求发送至所配置的模型服务；查询接口只显示掩码。
- 任务输入加密保存；结果保存在 AI 任务表的 JSON 字段中，当前没有对结果字段做应用层加密。模块不自动回填合同、修改项目或执行审批。

#### 2. 一次分析的流程图

前置配置：部署方设置 AI 开关、加密密钥和模型域名白名单；管理员通过配置接口保存地址、模型名及 API Key，再将预置场景绑定到模型配置。也支持尚未绑定的场景在提交时指定有效配置。

```mermaid
flowchart TD
    Submit["用户提交分析请求<br/>场景、业务对象或文本 / 文件、幂等键"]
    Gate{"JWT、租户、参数、开关<br/>及模型配置检查通过？"}
    Collect["检查业务资料权限并收集输入<br/>解析 TXT / PDF 文字层 / DOCX，检查大小"]
    Input{"资料可用且未超限？"}
    Save["按幂等键创建或复用任务<br/>保存加密输入快照；新任务为 pending"]
    Dispatch["新任务事务提交后入队<br/>返回任务 ID；调用方可轮询"]
    Run["Celery 取出新任务，进入 running<br/>重新检查用户、租户、来源权限和配置"]
    Prompt["读取已保存的输入快照<br/>按场景构建提示词及输出要求"]
    Reserve["检查调用额度与并发<br/>预留调用记录，解密 API Key"]
    Call["通过通用兼容接口调用外部模型<br/>记录调用状态、耗时及 Token 用量"]
    Check{"响应及场景输出校验通过？<br/>JSON 结构、字段、原文引用"}
    Success["保存结果，任务 succeeded"]
    Failure["受理前：返回明确错误<br/>受理后：记录失败 / 超时 / 取消"]
    Poll["调用方查询任务状态或结果<br/>再次检查创建者、租户及来源权限"]
    Review["用户查看结果并人工核对<br/>业务数据由用户另行处理"]
    Submit --> Gate
    Gate -->|"是"| Collect
    Gate -->|"否"| Failure
    Collect --> Input
    Input -->|"是"| Save
    Input -->|"否"| Failure
    Save --> Dispatch
    Dispatch --> Run
    Run --> Prompt
    Prompt --> Reserve
    Reserve --> Call
    Call --> Check
    Check -->|"是"| Success
    Check -->|"否"| Failure
    Run -.->|"权限失效或任务终止"| Failure
    Reserve -.->|"配置不可用或额度不足"| Failure
    Call -.->|"调用失败或超时"| Failure
    Dispatch -.-> Poll
    Success --> Poll
    Failure -.->|"已生成任务时"| Poll
    Poll --> Review
```

流程补充：

1. 资料解析在 Web 受理阶段执行，外部模型调用在 Celery worker 执行。重复幂等请求复用原任务，不重复入队；同一键对应不同输入时返回冲突。
2. 提交时保存输入快照；执行时重新检查权限，但不会重新收集并替换原输入。调用使用当时最新的有效模型配置及密钥，并保存不含凭证的配置快照。
3. 明确的服务商限流错误可有限自动重试，默认最多额外两次；断连、响应超时和 5xx 不自动盲目重发。人工重试使用新幂等键创建新任务。
4. 排队任务可直接取消；执行中任务先标记 `cancelling`，无法保证撤回已经发送的文本或取消费用。终止任务不被迟到响应覆盖。
5. 入队失败会把任务标记失败。worker 异常留下的超时任务及到期数据依靠 `ai_maintenance` 回收；根 `compose.yaml` 的 `maintenance` 服务以 `--watch --interval 60` 常驻执行，未部署该服务时需自行安排调度。任务期限在执行开始时按 `TASK_TIMEOUT` 确定，单次调用窗口只可在必要时后延它而不会缩短，因此模型返回后的整理阶段不会被误判为超时。
6. 引用校验能检查所引片段是否存在于原文，不能证明模型理解、总结或推断必然正确。

#### 3. 图中组件对应代码

| 组件 | 主要文件 | 作用 |
| --- | --- | --- |
| 接口与请求边界 | `urls.py`、`views.py`、`middleware.py`、`serializers.py` | 路由、JWT、输入输出校验及调试身份隔离 |
| 用户与租户 | `identity.py` | 确定真实租户、检查配置管理权限 |
| 模型配置与存储 | `models.py`、`security.py`、`conf.py` | 模型配置、凭证及输入加密、部署参数读取 |
| 资料适配 | `context.py`、`files.py` | 读取授权业务记录和附件、解析输入资料 |
| 场景能力 | `scenarios.py` | 项目总结、合同提取的提示词、结构及原文引用校验 |
| 任务编排 | `services.py` | 创建、入队、执行、幂等、状态、调用额度、取消与重试 |
| 异步入口 | `tasks.py` | Celery 任务 `ai.execute_analysis` |
| 外部模型适配 | `provider.py` | HTTPS 白名单与网络检查、兼容接口调用、错误和用量解析 |
| 超时与保留期限 | `management/commands/ai_maintenance.py`、`services.py` | 回收超时任务、清理 AI 输入、结果和调用记录 |

#### 4. AI 自有表

| 表 | 保存什么 | 与其他 AI 表的关系 |
| --- | --- | --- |
| `ai_model_configuration` | 地址、模型名、加密 API Key、调用额度及并发限制 | 被场景、任务和调用记录引用 |
| `ai_scenario_setting` | 租户的场景启停及模型绑定 | 多个场景可绑定同一模型配置 |
| `ai_analysis_task` | 创建者、场景、输入快照、业务来源、状态和结果 | 一个任务可有多次调用，人工重试关联旧任务 |
| `ai_call_attempt` | 单次调用状态、配置快照、耗时及 Token 用量 | 连接测试可不关联任务；删除任务后可保留用量记录 |

#### 5. 当前可运行范围

以上描述的是已经实现的后端代码结构。当前本地 Web 已启动，`neopm_local` 已创建且仍为空库；原业务迁移存在缺失文件。前端、业务与 AI 建表、真实队列、外部模型凭证及真实调用尚未完成联调，因此不能把图中的完整链路视为已经在本机跑通。

后续扩展新业务能力，优先在 `scenarios.py` 定义场景、在 `context.py` 增加明确授权的资料来源，并补充校验和测试；继续复用任务、凭证和通用模型适配器。

<a id="architecture-overview"></a>

## 历史架构图文字归档

整合来源：`docs/architecture-overview.html`（原文件已并入本文）。

下列文字由原 HTML 架构图归档，保留当时结构和连线顺序；其中旧日志平台和代码行号不作为当前部署依据。

neopm_ai 系统架构总览
STANDALONE DJANGO AI SERVICE · RUNTIME TOPOLOGY / REQUEST PATH / MODULE LAYOUT
stack Python 3.10 · Django · DRF
entry config.wsgi : application
serve gunicorn 0.0.0.0:8010 · 2 workers
apps accounts · ai · ops
01 · 同步请求主链路 HTTP REQUEST PATH
前端 Web
独立仓库 neopm_ai_web，仅走同源 API；不直连 Loki
compose.yaml:90-97
→
Gunicorn / WSGI
timeout 330s · /health/ 无 DB 探针
Dockerfile:10
→
ops.middleware
RequestLogMiddleware
外层：分配 request_id，写入日志上下文
settings.py:42
→
ai.middleware
RequestBoundary
内层：对 /api/ai/ 剥离 ?debug= 调试代填参数
ai/middleware.py:1-12
→
DRF APIView
JWTAuthentication + IsAuthenticated；视图内清除 _force_auth_* 强制重验
ai/views.py:30-40
→
identity.tenant_for()
租户取自真实用户；Tenant-Id 头需 can_switch_tenant
ai/identity.py:7-32
统一响应信封 { result, code, message } · AIError 映射业务码，未知异常固定 500 · 请求体快照落 ops/exchanges
02 · URL 面 SURFACE & API GROUPS
平台级
config/urls.py:6-14
health/ 存活探针，不访问 DB
admin/ Django admin
api/auth/token/ simplejwt 签发 · 30m
api/auth/token/refresh/ 刷新 8h
api/auth/me/ 当前用户剖面
/api/ai/ — 业务域
23 挂载点
"" · scenarios/ · usage/ 索引 · 场景注册表 · 用量
configurations[/<pk>][/test/] 模型配置 CRUD + 连通自检
tasks[/<uuid>][/cancel|/retry] 分析任务生命周期
model-hosts/ 允许的模型出口主机
agent/conversations… 会话 · 消息 · 草稿 · confirm
contracts/drafts|fields|simulations 合同草稿与模拟
knowledge/… 子应用独立 urls
/api/ops/ — 运维域
11 routes
monitoring 服务运行态汇总
alert-rules / alerts 规则定义与告警记录
logs / central-logs RuntimeLog · Loki 只读适配
tenants 跨租户视图（受限）
03 · Django 应用与 ai 内部分层 LAYERING
accounts
AUTH_USER_MODEL
Tenant · User
User(AbstractUser)，多租户归属字段由 AI_USER_TENANT_FIELD 指定
accounts/models.py:5,14
bootstrap_admin
管理命令：初始化站点管理员
ai · 领域层
核心
views / serializers
异常信封、鉴权与日志上下文注入
ai/views.py:23-68
services.py
create_task 幂等 + on_commit 入队 · invoke 行锁、配额、并发闸
ai/services.py:49,73,153,233
scenarios / context / files
SCENARIOS 注册与输出校验 · 语料采集上限 · txt/pdf/docx 无 OCR
ai/scenarios.py:13 · context.py:24 · files.py:11
ai · 智能体
Agno
agent.run_agent()
第三方 Agno Agent 经 GovernedModel 薄壳回灌 services.invoke，SDK 不直连模型
ai/agent.py:86-183
agent_tools registry
attachments · contracts · tasks · knowledge
ai/agent_tools/registry.py:11
租约 / 幂等 CAS
read_attachment · analyze_contract · create/get/update_contract_draft · update_contract_terms · get_analysis_status · search_knowledge
ai/agent.py:202-219（busy_until CAS · 900s 租约）
子应用 / 出口
boundary
ai.contracts
草稿创建/预览/确认 · schema FIELDS · extraction · prefill · SimulationBackend
contracts/business.py:9-31 · simulation.py:114
ai.knowledge
pgvector 余弦距离 <=> + SQL 内授权切片白名单 · 词法检索 · 阈值混合排序
knowledge/index.py:22-70 · EmbeddingConfiguration
ai/provider.py
唯一出站网络入口：complete / embed / tool_response
ai/provider.py:16,38,120,156,254
HTTPS 443 ONLY
PINNED HOST
PUBLIC-IP CHECK
2 MIB CAP
ops · 可观测与告警
cross-cutting
logging 管道
SafeJsonFormatter → console / runtime_file / runtime_index；DatabaseLogHandler 写 RuntimeLog
settings.py:114-135 · ops/logging.py
AlertRule · MonitorAlert · central.py
ops_scan_alerts --watch 周期扫描；Loki 只读聚合，租户映射 neopm-ai / our
ops/alert_models.py:7,37 · ops/central.py · compose.yaml:99-109
契约与配置后端（可插拔）
dotted path
AI_BUSINESS_BACKEND · AI_CONTRACT_BACKEND
settings 以点分路径注入实现，默认指向未连接替身
settings.py:82-83
UnconnectedBackend / DisabledBusinessBackend
刻意不接通业务系统：save() 直接抛 503；contract_tests/ 提供 fixture 业务主机
ai/integrations.py:5-14 · contracts/business.py:9-23
04 · 异步任务链路 ASYNC / CELERY
STEP 1
services.create_task
幂等键 + transaction.on_commit，避免请求回滚产生孤儿任务
STEP 2
enqueue → Redis
透传 request_id 关联同步链路日志
STEP 3
tasks.execute_analysis
-Q celery,knowledge · concurrency 2 · 服务名 ai-worker
STEP 4
services.run_task → invoke
select 行锁 · calls_used/call_limit 配额 · max_concurrency · CallAttempt 记账
STEP 5
provider.complete
明文 API Key 仅在此栈内存在
知识入库走独立队列：knowledge/services.py:71 → knowledge/tasks.py ingest → process → provider.embed → pgvector
05 · 运行时部署拓扑 compose.yaml SERVICES
postgres
pgvector/pgvector:pg17 · pg_isready 健康检查 · 卷 ai-postgres
redis
redis:7.4-alpine · appendonly yes · Celery broker · 卷 ai-redis
外部：模型服务提供方
ModelServiceHost 数据行 + ALLOWED_MODEL_HOSTS + 3 组预置，精确主机白名单
ai/model_hosts.py:13-35
业务系统 Our
默认未接通；集中日志经 Loki 侧信道读取，不走 RPC
DIRECT RPC LOKI READ
migrate
python manage.py migrate --noinput · restart: "no" · 依赖 postgres healthy
GATE
↓ service_completed_successfully
backend OPS_SERVICE_NAME=ai-web
gunicorn :8010 · 健康检查 GET /health/ · 加入 default + logs 双网络
worker ai-worker
celery -A config worker -Q celery,knowledge --concurrency=2
alerts ai-alerts
ops_scan_alerts --watch --interval 60 · default + logs 网络
frontend
127.0.0.1:18081→80 · build ../neopm_ai_web · 依赖 backend healthy
network: neopm-observability
external · OPS_LOKI_URL http://loki:3100 · Alloy/Grafana/Loki 由 deploy/observability 独立 Compose，互不 depends_on
启动顺序约束
postgres,redis → migrate → backend | worker | alerts → frontend
compose.yaml:60,68-70,86-87,95
06 · 构建与交付管线 CI/CD
Checkout
git rev-parse --short=12
IMAGE = neopm-ai:<rev>-<build> · 仅 PRODUCTION_BRANCH 可发布 · .ci-build-metadata.txt
Build
docker build --pull
python:3.10-slim · requirements.lock/deploy · 非 root uid 10001
Test · 隔离
--network none ×4
ops+accounts / ai.tests / contract_tests / makemigrations --check
Deploy
scripts/ci/deploy.sh
DEPLOY_ENABLED · 首次可开 INITIALIZE_OBSERVABILITY
Post
archiveArtifacts
disableConcurrentBuilds · timeout 40min · keep 20
07 · 数据持久化与配置解析 DATA & CONFIG
ai/models.py
migrations 0001-0007
ModelConfiguration · ModelServiceHost · ScenarioSetting · AnalysisTask · CallAttempt · AgentConversation · ContractDraft · SimulationReference / SimulationContract / SimulationTerm
models.py:6-199 · 除 SimulationTerm(:176) 外均继承 TenantRecord 租户隔离基类
knowledge/models.py
6 模型，含 EmbeddingConfiguration 与切片文本
加密与密钥
FERNET
AI_ENCRYPTION_KEY
独立于 Django SECRET_KEY。覆盖范围：模型 API Key · 任务输入 · 智能体会话 · 知识切片文本
ai/security.py:7-13
明文只在 services.invoke → provider 调用栈内出现；日志经 SafeJsonFormatter 脱敏
三级配置解析
settings.py:11-22
env var → .local/settings.json → default
NEOPM_AI_ENV 切换 LOCAL_MODE；DB_ENGINE=postgresql 否则回退 SQLite .local/ai.sqlite3
测试 settings 三套
config.test_settings（内存 SQLite + eager Celery）· config.contract_test_settings（+ fixture app）· ai.tests.settings（旧模块替身）
08 · 安全边界要点 SECURITY CONTROLS
SSRF 抑制
仅 443 · 主机白名单精确匹配 · 解析后校验公网 IP · PinnedHTTPSConnection 锁定目标
ai/provider.py:30-51
越权 / 代填抑制
RequestBoundary 剥离 debug 参数；视图删除 _force_auth_* 强制 JWT 重验；跨租户需专用权限
ai/views.py:35-40 · ops/permissions.py:8
配额与放大控制
行锁 + calls_used/call_limit + max_concurrency；响应体 2 MiB 上限；语料采集条数上限
provider.py:187 · context.py:24-69
2px 实线框 进程/容器边界，独立部署单元
虚线 / → 逻辑归属、抽象或旁路读取
badge 运行时约束（协议、队列、并发）
mono 文件路径:行号，均可在仓库内定位
apps INSTALLED_APPS = django.contrib + rest_framework + accounts/ai/ops
no ASGI 仓库中不存在 asgi.py 与 ASGI_APPLICATION，勿按异步服务推断
contract_tests/ 独立契约测试套件，自带业务主机替身
samples · scripts · docs 非运行时单元，未在本图展开

## 2026-10-20 · 文档归并与后续维护约定

本项目 docs 固定为 PRD、修改记录和测试记录三个 Markdown 文件。接口、部署、架构等说明均归入 PRD，后续仅在相应文件末尾追加日期条目，不新增独立说明。旧 ai/docs 统一停止维护。


## 2026-10-20 · README 与当前后端部署约定校正

当前功能与部署操作统一从 [项目 README](../README.md) 进入，README 按现有 Compose、Jenkinsfile、部署脚本及账号初始化命令维护。前后端在同一服务器使用独立 Compose 项目；先发布后端完成账号初始化，再发布前端，外层 HTTPS 代理访问前端回环端口。原文中的本地环境、早期验证状态和模拟业务配置属于历史记录，不代表新安装自带这些数据。

生产默认 PostgreSQL + pgvector 和 Redis；Compose 注入服务器 `.env`，Django 不自行加载该文件。`AI_ENABLED=false` 时仍可部署日志能力；模型功能需显式启用并配置服务。首次部署的迁移服务在空用户库中通过 `initialize_admin` 创建 `opsadmin / 123456`，首次登录必须修改密码；改密前限制业务接口，改密后初始令牌失效。已有用户时跳过初始化，后续发布不重置密码。额外管理员仍可由 `bootstrap_admin` 交互创建。独立前端使用 `neopm-ai_default` 网络，后端发布脚本不会启动根 Compose 中的联合前端服务。同机系统日志通过 Docker 来源读取 stdout/stderr，日志系统自身挂载 socket，被查询系统不必修改 Compose。


## 2026-10-20 · 无 Jenkins 手动 Docker 部署

README 增加可直接从入口跳转的手动部署流程。通过 SSH 在同一目标服务器准备完整源码、持久部署目录和配置，构建独立版本镜像，直接调用普通 Bash 部署脚本，无需安装或配置 Jenkins。后端先发布并创建账号，前端随后加入后端网络；访问可使用已有 HTTPS 入口或临时 SSH 隧道。持久数据、原密钥和发布记录继续沿用现有部署约定。


<a id="system-integration-20261030"></a>

## 2026-10-30 · 系统接入与接口保护

本节覆盖此前“业务接口只能使用 AI 用户 JWT”与“累计调用额度”的旧约定。实现仅位于独立 `neopm_ai`，不改原业务项目或配套前端。管理员继续使用现有账号/JWT；业务系统后端负责其用户登录和业务权限，AI 服务验证接入系统、能力范围与数据归属，不要求业务用户再次登录。

### 凭证与令牌

- 每个接入系统登记一个客户端 UUID、固定 AI 租户、权限范围及频率/容量策略。原业务租户 ID 必须由调用方映射，不能直接提交任意 `Tenant-Id` 切换租户。多租户业务平台可按租户分别登记客户端；同一系统不要为绕过限制重复登记凭证。
- 系统密钥为随机值，只存密码哈希。创建和轮换接口只返回一次明文；查询不返回密钥或其哈希。保存到调用方后端密钥设施，禁止放入浏览器、URL 或日志。全部对外访问必须经过 HTTPS。
- 短期令牌的 `token_type=integration_access`、`aud=neopm-ai-integration`，包含客户端 ID 与凭证版本，有效期 900 秒，无刷新令牌。令牌到期由后端重新获取并缓存，不能每个业务请求都重新获取。
- 每次业务请求重新检查系统/租户启停状态、当前权限与凭证版本。轮换立即撤销旧密钥与已有令牌；停用推进版本，重新启用也不复活旧令牌。已发送给模型的在途请求无法撤回，后台任务在执行和后续模型调用前重新校验系统状态。
- `X-External-User-Id` 为调用方后端声明的稳定用户 ID，1–128 字符，不能直接透传未验证的浏览器值。服务按“客户端＋外部用户”创建不可密码登录的内部映射，复用已有 owner 隔离；不自动绑定同名本地账号，不授予管理员权限。系统凭证代表整个调用系统的信任，持有者能声明该系统下的用户，因此泄露后必须轮换。

### 管理接口

这些接口只接受原用户 JWT，需要超级管理员或 `accounts.manage_integrations` 权限，并按当前授权租户过滤。绑定租户的管理账号通常无需额外租户头；跨租户操作仍遵循已有运维授权。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET / POST | `/api/integration/clients/` | 查看 / 登记当前租户接入系统 |
| GET / PATCH | `/api/integration/clients/{uuid}/` | 查看 / 修改名称、能力、启停及频率容量 |
| POST | `/api/integration/clients/{uuid}/rotate/` | 空 JSON 正文，轮换密钥并撤销旧令牌 |

创建示例：

```json
{
  "name": "项目管理系统",
  "scopes": ["analysis", "agent", "knowledge"],
  "read_per_minute": 300,
  "write_per_minute": 20,
  "burst_per_second": 10,
  "max_concurrency": 2,
  "max_pending": 20
}
```

响应包含 `id`（即 client_id）和一次性 `client_secret`。租户不能在请求正文中设置或改绑。默认不授予 `contracts:write`；该范围用于显式的合同确认保存入口，实际业务保存仍取决于原有适配器是否接通。

### 业务系统调用

令牌接口采用 Client Credentials 的请求形式；未引入通用 OAuth 授权服务器或用户授权流程。仅支持 Basic 客户端认证、`grant_type=client_credentials`，范围由管理员登记，调用方不能自行申请更大权限。

```http
POST /api/integration/token/
Authorization: Basic <client_id:client_secret 的标准 Basic 编码>
Content-Type: application/x-www-form-urlencoded

grant_type=client_credentials
```

返回 `access_token/token_type/expires_in/scope`，响应标记 `Cache-Control: no-store`。客户端 ID/密钥若含保留字符，按 OAuth Basic 约定先分别做表单编码；系统生成的 UUID 与 URL 安全密钥无需额外转换。

```http
POST /api/ai/tasks/
Authorization: Bearer <系统访问令牌>
X-External-User-Id: user-123
Content-Type: application/json

{"scenario":"contract_extract","configuration_id":1,"text":"合同原文","idempotency_key":"contract-123-request-1"}
```

获取返回的任务 UUID 后，用相同系统令牌及外部用户头轮询 `GET /api/ai/tasks/{uuid}/`。JSON 文本与原有 multipart `files` 均可使用。`analysis` 范围允许任务及合同草稿接口；`agent` 允许助手会话；知识检索使用 `POST /api/ai/knowledge/query/`，正文为 `{"query":"填写规则"}`，可选 `base_id`，要求 `knowledge` 范围，只读取本租户已发布资料，不能覆盖管理员检索参数。知识库是租户内共享资料，不按每个外部用户再复制隔离。

系统令牌禁止访问模型配置、服务域名、知识库管理、运维、用户资料和客户端管理；新接口不自动获得系统访问权限。现有管理员检索测试 `/knowledge/search/` 仍保留管理权限要求。

### 限流和容量

- Redis Lua 以服务端时间原子检查多个令牌桶，所有 Web 实例共用计数；更新外部用户、重新换令牌均不能重置客户端额度。客户端默认突发容量 10、每秒补满；读桶容量 300、每分钟补满；写桶容量 20、每分钟补满。查询和写入分桶，写入包括分析、对话、检索及草稿操作。这里是可突发令牌桶，不承诺任意滑动一分钟内绝不超过桶容量。
- 认证前先限制整个 API 入口及来源 IP，包含无效凭证、用户登录与系统取令牌。默认全局桶 200/秒、IP 桶 1200/分钟、取令牌 IP 桶 20/分钟；有效客户端取令牌另设 10/分钟。旧用户 JWT 的 AI 业务请求也有独立读写桶。
- 默认仅使用直接连接的 REMOTE_ADDR；部署确有反向代理时配置精确的 `API_TRUSTED_PROXIES`，才逐跳解析 X-Forwarded-For。未配置时同一代理后面的调用会共用 IP 桶，应结合实际代理和容量配置，不能信任任意客户端自报 IP。
- PostgreSQL 客户端行锁串行预留容量。默认每系统最多 20 个 pending 分析任务、2 个 running/cancelling 任务，并且跨模型合计最多 2 个在途模型调用；原模型配置自身的并发限制也继续生效。待执行任务遇到系统执行名额不足时延迟 5 秒重新投递，不占 Worker 睡眠等待；原维护命令继续回收过期任务和调用名额。相同输入的幂等重提不会再占队列名额。
- HTTP 限流和任务容量拒绝返回 429 与 Retry-After；Redis 不可用返回 503，拒绝绕过保护。模型调用阶段发生并发冲突时保留原错误状态，用户可按原任务重试约定处理。
- 保留上传单文件 10 MiB、最多 5 文件及既有文本/解析/执行时间限制；入口按 Content-Length 拒绝超过 55 MiB 的请求，取令牌正文上限 4 KiB。外层代理仍应设置对应请求体大小、连接数和超时限制，生产防御不能只依赖 Django 中间件。
- 不设置每日调用次数、累计 Token 或费用上限。模型配置原 `call_limit` 字段及旧值为兼容保留，已经不参与调用阻断；calls_used 和 Token 统计照常增加。配套前端未修改，旧页面的累计额度字段不再代表有效限制。
- 认证失败、系统限流及入口拒绝分别写 security.client_auth.failed、security.client_rate.failed、security.entry_rate.failed 脱敏安全事件，按作用域每分钟去重；事件兼容现有故障告警规则，已有日志页面可查询。已识别客户端的事件带服务端确定的租户与客户端 ID，未知客户端的入口事件保留为全局安全日志。未自动创建告警规则、短信或消息推送；需要主动通知时由运维配置相应规则和通知设施。密钥泄露后持续低速调用仍可能产生费用，限流不替代撤销凭证。

### 上线与验证

部署前执行正常数据库备份，并按现有发布流程运行 `python manage.py migrate --noinput`，新增 accounts 0002 和 ai 0010；重启 Web/Worker，确认 Redis 可达。已有部署的 CELERY_BROKER_URL 可用于默认限流连接，也可设置独立 `API_RATE_LIMIT_REDIS_URL`；不需要新增服务容器。默认保护启用，无 Redis 的开发环境需启动本机 Redis，不能将测试内存后端用于生产。

本轮未对实际 AI 业务库迁移、未部署或修改 Nginx、未生成真实接入凭证、未调用真实模型。只生成迁移文件，并在内存及专用验证库执行测试。管理员通过管理 API 创建客户端后，调用方后端按本节接入。


## 2026-11-02 合同草稿功能移除

移除合同草稿 API、助手草稿工具、确认保存、业务适配器和模拟录入。保留合同解析、字段目录、异步分析及结果查询，由调用系统核对和保存。新增迁移删除草稿及模拟数据表；上线执行前需备份历史数据。本次未执行数据库迁移。


## 2026-11-24 · 渠道投递持久化与恢复

管理台企业微信渠道使用 PostgreSQL 持久收件箱，按渠道和平台消息 ID 去重，固定 Agent 会话及请求号；重启恢复待处理与待发送记录。同一员工顺序处理。最终发送结果不明确时记为 send_unknown 并停止自动重发，超过 240 秒本地恢复窗口记为 expired。渠道正文与回复加密，终态一天后清除正文，七天后删除状态。独立脚本入口维持原 SQLite 行为。


## 2026-11-24 · 渠道并发与 Web 吞吐优化

提高管理台渠道吞吐：Web 使用可配置 gthread（默认 2 进程 × 16 线程）；渠道和新模型默认并发 8，渠道与模型并发 API 支持 1–64。已有并发值保留，由管理员按模型能力调整。数据库按空闲槽位领取每位员工最早的消息，收件和完成事件即时唤醒，维护清理统一交给 maintenance。


## 2026-11-24 · 知识文档转 Markdown 后切分

知识库上传直接支持 DOCX、文字型 PDF、TXT、Markdown；入库先转换为 Markdown，再按原知识库分段规则切片及向量化。保留加密原件和转换正文，版本详情可查看转换内容。扫描件仍需 OCR，复杂 PDF 布局和图片不保证还原。原已发布版本不自动重算，主动重建后需核对并发布。


## 2026-11-25 · 本地 Docling SDK 试接入

增加可选 Docling 本地 SDK 路径，复用现有 Celery worker，不增加解析服务。PDF/DOCX 可按开关转换为 Markdown 和结构化 JSON，TXT/MD 不变。CPU 默认两线程，超时终止；保留原文件及权限、版本、人工发布流程。Jenkins 可安装 SDK、预下载模型并执行离线 Word 冒烟。默认 basic，PDF/OCR 需准备模型，用户自行通过 Jenkins 发布。


## 2026-11-25 · 模型容灾阶段一（进行中）

已新增文本调用错误的发送阶段证据、独立安全切换白名单，以及 Retry-After 秒数/HTTP 日期解析。unknown=True 始终禁止重试或切换；网络错误只有 request_sent=False 才有安全切换资格，不扩大原 retryable 范围。AI_MAX_RETRY_WAIT 默认 30 秒，AI_AGENT_MAX_RETRY_WAIT 默认 5 秒，等待不得短于供应商要求。

当前仅完成公共决策及现有 Worker 的防提前重试保护：不超过 5 秒的等待在原调用事务和并发槽释放后进行；更长等待暂按原异常结束，不提前请求。持久化延迟重投、备用绑定、Agent 接入、Redis 熔断、健康恢复和日志隐私专项修复尚未实现，不能视为 V1 验收通过。没有新增迁移或依赖，Embedding 调用未接入容灾。


## 2026-11-25 · 模型容灾 V1 实施进度

新增 0014_model_failover 单条迁移：DefaultAnalysisModel.fallback_configuration 使用 SET_NULL，主备不同检查约束；ModelConfiguration.capabilities；AnalysisTask.execution_state。没有增加依赖，没有恢复已停用的累计额度限制。

默认模型接口新增可选 fallback_configuration_id，null 清除，省略保留；变更主模型导致主备相同且未显式传备用时清除绑定。新任务按实际 default/scenario/explicit/sole_available 来源固定备用；原 configuration/input_hash 不变。历史 execution_state={} 继续原执行路径。人工重试创建新任务时重新选择，保持旧语义。

execution_state v1 固定字段：version、source、fallback_id、actual_id、counts（配置 ID 字符串到实际调用计数）、switched、reason、not_before（Unix 秒）、request_options（max_output_tokens/json_mode/thinking_mode）。主模型 ID 由任务 configuration 提供，不重复保存。调用计数在 invoke 原模型行锁事务内预留，与 CallAttempt 和 calls_used 同事务提交。一次新任务投递最多执行一次实际调用，等待写为 pending/retry_wait；not_before 阻止提前消息，running 状态阻止重复 Worker。延迟重投不重置 started_at、deadline 或预算；维护进程重新投递已到期的等待意图，执行中/unknown 不恢复重放。

安全错误独立于 retryable，unknown 优先停止；主备各最多 3 次、最多切换一次。超过 Retry-After 等待上限或任务剩余预算时，不截短供应商等待，可用合格备用则切换，否则失败。取消、权限、输出及本地并发错误不切换。实际调用仍使用原 invoke 的系统并发和 select_for_update；主备 calls_used 各计各的，未调用备用不增加计数。

capabilities 只接受 tools/tool_history/json_object/json_schema/thinking_enabled/thinking_disabled 三态 true/false/null，以及正整数或 null 的 context_chars。缺失即未知。context_chars 必须是服务明确保证的输入字符容量，不是 Token 换算估值，未知即拒绝自动切换。资格校验按当前工具/历史消息/JSON/思考参数及原输出上限要求进行，不删参数或截断内容。当前 provider 未发送 JSON Schema，因此声明该能力不代表新增严格 Schema 协议。

Agent 新会话保存 model_binding 于加密会话文档；旧会话不补绑。重试仅在当前 caller 内执行，默认同步退避上限 5 秒，保留 240 秒/8 步限制。首次切换后当前执行继续备用，不重新 agent.run，不重复成功工具；调用预算按当前模型请求重新开始。未实现崩溃后的 Agent 自动重放。

任务响应增加 original_configuration_id、actual_configuration_id、used_fallback、fallback_reason。仅成功结果显示实际生成配置与备用标记，失败不宣称备用生成。前端在现有默认设置、能力表单和结果详情展示，未新建页面。

模型日志不再输出完整输入、响应或供应商错误正文；任务/Agent/知识库 HTTP 交换屏蔽正文和查询参数。异常记录仍使用现有 safe_stack，只保留异常类型及文件/函数/行号，不记录异常消息或局部变量。业务持久化、工具事件与结果保持正常，不删除历史日志。

当前尚未实现 V2 Redis 熔断和自动健康探测，健康参数及相关状态展示尚未生效。已有 ops 告警基础设施，本轮尚未新增熔断通知规则。V1 浏览器页面交互专项和完整并发边界覆盖仍待补充，不能将本记录视为最终全功能验收。


## 2026-11-26 · Redis 熔断与健康恢复

本节更新此前“V2 尚未实现”的阶段记录：已实现 ai/circuit.py、Celery 健康探测任务，以及 ai_maintenance 的到期调度。没有新增迁移、依赖或调度框架。

默认启用 AI_CIRCUIT_ENABLED；连接复用 API_RATE_LIMIT_REDIS_URL，可用 AI_CIRCUIT_REDIS_URL 覆盖。键前缀 AI_CIRCUIT_KEY_PREFIX 默认 neopm:ai:circuit:。AI_CIRCUIT_WINDOW=60、AI_CIRCUIT_FAILURES=3、AI_CIRCUIT_MIN_SAMPLES=10、AI_CIRCUIT_FAILURE_PERCENT=50、AI_CIRCUIT_COOLDOWN=60；配置示例已写入 .env.example。维护进程默认每 60 秒调度，恢复要求一次有效探测成功。以上是初始参数，未做生产流量调优。

状态 Hash 与窗口 ZSET 按租户/配置隔离，Lua 使用 Redis TIME 原子清理窗口、统计、CallAttempt 去重及状态转换。失败去重 TTL 为 24 小时，窗口 TTL 为两倍窗口；OPEN 状态没有会自动恢复的 TTL。连续失败只计窗口内有效事件；本地并发、业务/输出错误、已确认未发送的异常不计入。供应商 unknown 可统计但不能触发当前请求重放。熔断日志带连续失败、样本数和失败率。

仅明确来自默认模型且已固定备用的新请求应用提前路由；没有备用/来源不明等请求保留原路由。备用 OPEN/HALF_OPEN 则拒绝使用，不递归。切换原因 circuit_open 与 safe_error:<code> 分开记录。普通成功和旧版本结果不能关闭 OPEN。Redis 操作异常只降级新增熔断，不绕过既有限流、身份、调用计数或并发控制；降级警告限频。

到期索引最多取 100 个候选，原子认领 HALF_OPEN 和 90 秒所有权租约，任务消息有效期 40 秒；探测连接/响应超时分别不超过 5/10 秒，不 sleep 等待。仅 Token 与状态版本匹配的探测能提交恢复；锁失效可重新认领，旧结果不能删新锁。探测失败/无合法 owner 均重新 OPEN 并保留后续机会。健康任务读取最多 20 条最近非健康调用寻找真实归属本租户的有效 owner，身份与原 analysis/agent scope、模型并发仍走 invoke，purpose=health_check 单独标识，不伪造账号；无合法 owner 不扣次数、不恢复。管理员手动连接测试在取得有效到期探测租约并验证响应成功后也可原子恢复。

自动探测固定最小输入、最多 128 输出 Token，通过现有响应解析才算成功，正常增加实际配置 calls_used 并保留 CallAttempt；不触发 fallback。文本探测成功只证明基础服务可用，不证明工具或结构化业务能力全部恢复。正在使用备用的执行不会因为主模型恢复而切回。Embedding 不参与统计、路由或探测。

边界：Redis 状态依赖现有 Redis 持久化与运维，未建立独立熔断数据库；普通 CI 默认跳过真实 Redis 专项，必须单独显式运行。已有 ops 告警基础设施保留，此次提供结构化事件，未配置新的主动通知规则。浏览器验收使用全量 API 替身，不代表生产供应商兼容性验证；未进行真实模型收费测试或生产部署。


## 2026-12-10 合同草稿残留清理

当前不提供创建、读取、修改、确认或保存合同草稿的接口和助手工具，也不提供合同模拟录入。合同提取、完整字段目录、异步分析和结果查询继续保留，由调用系统核对和保存。

本次清除已停用的合同模拟保存日志步骤、draft_id 日志元数据和模拟保存示例，修正字段说明及前端功能说明。本文早期合同草稿、模拟保存章节及旧架构图仅用于历史追溯，不代表当前可用功能；相关接口、配置、命令及示例不再适用。

合并迁移 replaces 中的旧迁移名称仅用于已部署数据库的迁移历史兼容，予以保留；当前模型不含草稿与模拟表。本次不新增迁移、不执行数据库迁移，也不删除历史数据库记录。

## 2026-12-10 可配置业务场景：提取、外部确认与接口新增

本节是新的场景执行机制，不恢复旧合同草稿。对话框和业务确认表单由外部系统提供；AI 系统负责提取、基础资料匹配、确认校验和调用原系统接口。首期每个场景仅配置一次 JSON POST 新增，不提供任意脚本、工作流编排或多接口事务。

管理员在“场景设置”维护业务连接，复用已接入的只读数据源，并指定业务接口地址及用户令牌验证路径。当前导入适配原系统 AppList/AppListRelation/AppListField 表单配置；合同可按合同类型导入 ContractField 扩展字段。读取限于已同步并启用的表字段、当前外部租户及原系统全局资料，过滤值参数化；不执行模型生成的 SQL。身份目录必须绑定到同一数据源，内部租户不能直接当成外部租户 ID 使用。

导入和同步只返回新增、移除、变更字段及待适配项；管理员采用后仍需保存场景才发布。保留主字段和明细的人工提取说明。更新带 expected_version，配置冲突返回 409；新任务使用新版本，旧任务固定提取及参数映射快照。连接地址或数据源 revision 变化后，旧任务拒绝执行，防止把已确认资料发往变更后的目标。

支持文本、数字、整数、布尔、日期、文本列表、关联资料、分组和多行明细，字段可配置必填、固定选项及接口参数名。合同扩展字段可以映射为 contract_fields 的 id/value 数组；选择合同类型后限制关联类型 ID，避免扩展字段跨类型提交。计算字段、动态联动过滤、未适配的基础资料模块和特殊控件列入待适配项，管理员完成实际接口核对前不能执行新增。不会自动复制原系统的计算公式、单据权限或业务校验。

模型只提取关联资料名称，不生成资料 ID。服务按租户和固定过滤条件精确匹配，唯一结果返回 ID；未匹配保留原文并标记“未匹配”，多条返回候选，均不自动新建基础资料。确认时重新校验 ID 是否仍有效及必填、类型、日期和选项。当前直接资料读取没有复刻原系统按用户/组织的行权限；需要此类限制的场景须先核对过滤或另行适配原资料接口。

对外流程：

1. 沿用 POST /api/ai/tasks/ 上传附件，GET /api/ai/tasks/{task_id}/ 查询。业务场景提取结果包含 fields、matches、issues 和 status=awaiting_confirmation；这不表示业务单据已新增。
2. 外部系统展示字段、匹配项及缺失项，用户修改补充并确认后，POST /api/ai/tasks/{task_id}/confirm/，正文为 `{"fields":{"name":"合同名称","client_id":123},"execute":false}`。完整字段以任务 output_fields 为准；关联传原资料 ID，明细传对象数组。execute 默认 true；新增需要同时提供 business_token。
3. execute=false 先保存确认结果，再 POST /api/ai/tasks/{task_id}/execution/，正文 `{"business_token":"当前用户的原系统 access token"}`。GET 同一路径查询状态。

所有业务请求继续使用 AI 系统令牌及 X-External-User-Id/X-External-Tenant-Id；确认和执行需 analysis + scenarios:execute 两项授权，后者默认不授予。business_token 是原系统当前用户令牌，由可信外部后端传入；服务先交原系统验证，再核对 access 类型及 user_code 与当前外部用户一致，然后以 Bearer 和真实外部 Tenant-Id 调用新增接口。创建人由原系统 request.user 确定，不使用公共服务账号，不保存或记录原系统令牌。

状态含义：awaiting_confirmation 尚未确认；confirmed 已确认但未新增；executing 已发起执行；succeeded 已获得新增记录 ID；unknown 结果未确认。HTTP 200/result=1 只代表本次请求处理完成。未配置接口可以提取及保存确认结果，但明确返回 business_not_configured。相同任务、相同字段重复确认复用记录；不同字段返回 409。执行意图先入库，再发送新增；executing/succeeded/unknown 均不重复发送。网络超时、原系统业务失败或部分落库均记为 unknown，不自动重试；维护任务将超过五分钟的 executing 转为 unknown。该机制仅覆盖同一 task_id，不是原系统全局幂等；核实前不得创建新任务重做同一笔业务。

AI 数据库新增 ai_business_connection、ai_scenario_execution 及 ScenarioSetting.workflow；发布前在 AI 服务执行 `python manage.py migrate` 应用 0005，并同步发布前端。迁移不涉及原系统数据库。确认字段加密，按结果保留期限清空；执行记录及关联任务保留用于阻止重放，任务删除接口返回 409，过期提取结果及输入仍按原策略清空。未建立跨系统分布式事务。

需要对接方协调核实的事项：

- 先确认合同新增接口参数、必填计算值、合同类型扩展值及明细结构。当前接口地址可配置，不推断“已导入表单即可直接新增”。
- 确认外部后端能传递当前登录用户的原系统 access token；若不能，需对方提供受控的用户身份委托方式。
- 原合同代码存在主记录保存后再保存扩展字段的路径，不能保证失败时全部回滚；若要求自动恢复或自动重试，需要对方明确事务保证、幂等键或按请求号查结果的能力。当前先用 unknown 停止重放，无须先改原代码才能完成 AI 侧开发。
- 如实际创建需要多个有顺序的接口，再约定每步输入、结果和补偿语义，当前不自动串接。

本轮只修改 AI 后端和配套前端，原系统代码仅阅读；真实环境联调尚未完成。

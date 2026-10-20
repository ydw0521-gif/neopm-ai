# AI 模块结构与流程

> 独立项目说明：本文保留拆分前的需求或设计历史；当前独立账号、启动方式和业务接入状态以根 README 及 docs 为准。原系统 JWT、core 直接读取及嵌入式部署不再适用。

本文仅说明当前实现。完整目标架构、后续业务扩展及可选能力见 [AI 模块总体设计架构](TARGET_ARCHITECTURE.md)。

更新日期：2026-10-15。依据当前代码绘制；图中的浏览器或业务页面是调用方，前端页面、按钮及轮询界面尚未开发。

AI 模块是同一 Django 项目内的独立应用，Web 与 Celery worker 部署在客户服务器。客户配置外部模型的地址、模型名称和 API Key；本项目不部署或训练模型。当前提供项目跟进总结、合同信息提取两个场景。

## 1. 模块结构图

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

## 2. 一次分析的流程图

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

## 3. 图中组件对应代码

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

## 4. AI 自有表

| 表 | 保存什么 | 与其他 AI 表的关系 |
| --- | --- | --- |
| `ai_model_configuration` | 地址、模型名、加密 API Key、调用额度及并发限制 | 被场景、任务和调用记录引用 |
| `ai_scenario_setting` | 租户的场景启停及模型绑定 | 多个场景可绑定同一模型配置 |
| `ai_analysis_task` | 创建者、场景、输入快照、业务来源、状态和结果 | 一个任务可有多次调用，人工重试关联旧任务 |
| `ai_call_attempt` | 单次调用状态、配置快照、耗时及 Token 用量 | 连接测试可不关联任务；删除任务后可保留用量记录 |

## 5. 当前可运行范围

以上描述的是已经实现的后端代码结构。当前本地 Web 已启动，`neopm_local` 已创建且仍为空库；原业务迁移存在缺失文件。前端、业务与 AI 建表、真实队列、外部模型凭证及真实调用尚未完成联调，因此不能把图中的完整链路视为已经在本机跑通。

后续扩展新业务能力，优先在 `scenarios.py` 定义场景、在 `context.py` 增加明确授权的资料来源，并补充校验和测试；继续复用任务、凭证和通用模型适配器。

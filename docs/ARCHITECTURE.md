# 当前独立服务架构

2026-10-15：后端 `neopm_ai` 与前端 `neopm_ai_web` 是独立目录及构建单元，不需要原项目代码或迁移。完整产品目标继续保存在 `ai/docs/TARGET_ARCHITECTURE.md`。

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

# 业务流程日志与多系统 Docker 日志

> 同机 Docker 部署现优先使用[Docker 日志来源](DOCKER_LOG_SOURCES.md)：页面选择项目/容器即可，无需配置文件目录。

> 2026-10-20 新增[文件目录日志来源](FILE_LOG_SOURCES.md)。可在页面配置各系统目录，无需业务容器采集标签或 Loki。

当前版本（2026-10-16）已实现多系统日志查询 API、前端来源切换与 Our 的独立步骤日志。单机部署流程、系统隔离、配置、真实验收脚本和未完成的服务器验证见 [同机双系统部署](DEPLOY_TWO_SYSTEMS.md)。

## 已实现

- AI 业务步骤：受理、资料整理、逐文件解析、排队、权限核对、模型调用、结果整理及完成/失败；本地日志详情保留任务时间线和请求/响应。
- 未配置集中来源时仍查询 AI 自身数据库；Docker 示例改为查询 Loki。前端的“日志系统”每次选择一个来源，不提供混合系统结果。
- Our 启动、入口请求/登录跳转、框架异常、健康检查、照片处理和提醒推送输出自身 JSON 日志，无 AI 代码或网络依赖；其他现有非 JSON 输出按原行采集。
- 同一 Alloy 进程使用两条独立管道，按可信容器标签向 Loki 的 `neopm-ai` / `our` 空间写入。Loki 开启多空间，后端限定空间及 system 标签，不把外部日志存入 AI 数据库。
- 集中日志按所选范围检索关键词、级别、分类、服务、请求/任务号和时间；返回最新 100 条并提示超限，无伪造完整总量。Our 空间不复用 AI 业务租户，统一运维账号才有访问权。
- 查询只读、限时限长、禁跳转、错误信息不暴露内部地址；日志正文展示再次脱敏。当前未实现集中时间线重建、跨系统链路追踪、全量导出或告警。

## 通用 JSON 与配置

AI 和 Our 各自实现日志器，未共享包。事件包含 schema_version、created_at、system、service、level、category、step_label、event_code、message、request_id 及受限 metadata。AI 另含 task_id、tenant_id、请求/响应等。请求、任务、用户编号放在 JSON 中，不作为高基数 Loki 标签。身份由部署与应用固定，不能由客户端更改。

AI 配置：`OPS_SYSTEM_NAME`、`OPS_SERVICE_NAME`、`OPS_ENVIRONMENT`、`OPS_INSTANCE_ID`、`OPS_LOG_FILE_ENABLED`、`OPS_LOG_INDEX_ENABLED` 延续原默认；新增 `OPS_LOKI_URL` 和 `OPS_LOG_SYSTEMS`（JSON 数组）。Loki 系统项含 id、name、loki_tenant、tenant_mode（ai / independent），全部由服务端配置。Docker Compose 已配置两来源并关闭本地文件/日志索引；独立开发配置不变。

日志查询 API：`GET /api/ops/log-systems/`、`GET /api/ops/central-logs/?system=our`。来源不支持由前端随意新增服务器地址或传递 LogQL。详细权限、边界和验收步骤见部署文档。

## 保存与运维边界

Docker 本地轮转与 Loki 14 天保存分别生效，老数据库日志不会回灌。日志基础设施故障不阻断两应用业务，但会影响集中查看；本地轮转期间不能保证所有日志都补齐，不替代可靠审计系统。

逻辑隔离仍共享 Loki 资源与故障域。Loki 不做账号登录，必须只在可信内部网络使用；Docker socket 权限需按主机运维权限管理。公网访问统一通过经过认证的后台，不能直接开放 Loki API。

本机已通过 152 项后端测试、14 项前端测试、构建和 10 组受控 HTTP Loki 浏览器联调；Our 21 项测试、类型检查、lint（两条既有图片提示）与 Webpack 生产构建通过，真实隔离请求验证健康检查失败日志。未在本机运行 Docker 或真实 Loki/Alloy，服务器仍需执行真实验收脚本。

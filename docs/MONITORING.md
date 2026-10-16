# 日志监控告警

入口为独立运维前端“运行日志 → 监控告警”。规则和告警使用独立 AI 服务数据库，不导入原 neopm_server 业务模型，也不访问 Our 数据库。AI 按已授权顶栏租户隔离；Our 使用独立系统范围，AI 租户切换不会映射成 Our 的用户或空间。

## 规则与行为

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
- Loki 或来源异常时保留原告警，记录固定检查错误。页面提示首次未检查、检查失败及超过三分钟未正常检查的规则。扫描器自身仍需要基础设施监督。
- 告警仅记录事件、时间、请求/任务号和阈值，不复制业务请求/响应正文。关联日志继续走现有权限和脱敏接口，过期日志可能无法重现。
- 通知渠道是本运维台告警列表；本期没有邮件、短信、企业消息推送及接收人配置。
- 每范围最多 100 条规则；每次每规则读取最近最多 5000 条匹配日志，不据此声称精确全量错误率。高流量时应收窄事件及服务，或后续使用指标聚合。

## 授权与接口

读取要求原 `ops.view_runtimelog`；配置、启停、确认及手动检查另需 `ops.cross_tenant_access`。沿用超级管理员或 `grant_ops` 统一运维角色，不增加模型配置权限。所有接口使用独立 JWT、经授权 Tenant-Id 及 `system` 参数（默认 neopm-ai）。浏览器不能提交任意 Loki 地址、空间或 LogQL。

| 方法 | 路径 | 功能 |
| --- | --- | --- |
| GET | `/api/ops/monitoring/` | 概览、可用类型、管理能力及检查状态 |
| POST | `/api/ops/monitoring/check/` | 手动检查当前系统范围规则 |
| GET / POST | `/api/ops/alert-rules/` | 规则列表 / 创建 |
| PATCH | `/api/ops/alert-rules/{id}/` | 编辑 / 启停 |
| GET | `/api/ops/alerts/` | 分页列表 |
| POST | `/api/ops/alerts/{uuid}/acknowledge/` | 幂等确认 |

列表支持 state、severity、kind、acknowledged、page、page_size（默认20，最大100）。响应为 result/data，列表 data 含 items/total/page/page_size。所有资源按服务端确定的系统及租户过滤。

## 启用与验证

新增独立迁移 `ops/migrations/0002_monitoring_alerts.py` 创建 `ops_alert_rule`、`ops_monitor_alert`。不依赖原业务仓库迁移；本次没有迁移实际开发库或生产库。

```powershell
# 在独立后端目录，沿用既有流程先备份实际数据库。
.venv/Scripts/python.exe -B manage.py migrate ops
# 单独终端运行，关闭浏览器后仍监控。
.venv/Scripts/python.exe -B manage.py ops_scan_alerts --watch --interval 60
```

重启后端加载接口，更新前端并配置规则。可由系统调度器每分钟执行单次 `ops_scan_alerts`，任一规则失败返回非零退出码。扫描不依赖业务 Worker 或 Celery Beat，不触发模型调用。

Compose 新增独立 alerts 服务，连接 AI 数据库和受控日志网络；后端 Jenkins 脚本在迁移后更新 backend、worker、alerts。没有新增 Our 对 AI 的运行依赖。Docker/Jenkins 实际发布、真实 Loki 高流量、扫描器恢复及 PostgreSQL 行锁并发仍需部署环境验收。

```powershell
.venv/Scripts/python.exe -B manage.py test ops accounts --settings=config.test_settings
.venv/Scripts/python.exe -B manage.py makemigrations --check --dry-run --settings=config.test_settings
```

新增回归覆盖四类触发、去重、确认、恢复、停用、历史类型快照、失效租户、角色与跨系统/租户隔离、Loki 空间/事件二次校验、读取失败保留告警和参数验证。前端 `npm run test:alerts` 是受控 API 浏览器测试，不代表生产采集验收。

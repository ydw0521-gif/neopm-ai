# 独立服务 API

除存活探针、登录及令牌刷新外，接口需要 `Authorization: Bearer <本服务 access token>`。普通用户的租户来自本服务账号，不信任客户端指定的身份。无租户的超级管理员须指定有效 `Tenant-Id`，建议使用带租户账号。

## 登录

`POST /api/auth/token/`，JSON：`{"username":"<本服务账号>","password":"<密码>"}`，返回 `access` 和 `refresh`。

`POST /api/auth/token/refresh/`，JSON：`{"refresh":"<refresh token>"}`。

`GET /api/auth/me/` 返回本服务用户、租户及 `can_manage`。本服务 JWT 与原业务系统不互通。

## AI 入口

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

## 文本及文件分析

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

任务对象同时返回 `scenario`（码值）和 `scenario_name`（中文名，取自后端场景注册表）。展示场景名称一律用 `scenario_name`，不要再在前端维护第二份码值表；码值已从注册表下线时该字段回落为码值本身，不会返回空。`contract_autofill` 这类 `backend_only` 场景不会出现在 `GET /api/ai/scenarios/` 默认结果里，但其任务仍带 `scenario_name`，详见 `docs/CONTRACT_AUTOFILL_BACKEND.md`。

任务状态：`pending/running/cancelling/succeeded/failed/cancelled/timed_out`。模型调用异步执行，详情接口轮询。取消不能保证撤回已发送内容及费用。人工重试传 `{"idempotency_key":"<新键>"}`，仅失败、超时和取消任务可重试。

合同结果为 `fields/warnings`，字段包含 `raw/quote/source_id/alternatives/normalized/needs_review`，未识别项为 null。项目结果含 `overview/progress/customer_needs/issues/todos/suggestions`。引用存在不保证解释正确，需要人工核对。

业务对象 ID 和原附件读取默认返回 `business_connector_unavailable`，须先按接入契约建设适配器。接口不提供自动业务回填。

## 用量

`GET /api/ai/usage/` 支持 `date_from/date_to/configuration_id/scenario`。普通用户查看自己，管理员查看本租户统计。`calls` 包括测试、失败及重试；未知 Token 为 null，`unknown_usage_calls` 记录不完整用量。未提供价格估算。
# 统一运维扩展

运行日志与租户检索 API 见 [OPERATIONS_LOGS.md](OPERATIONS_LOGS.md)。有 `ops.cross_tenant_access` 权限的账号可通过 `Tenant-Id` 切换整个 AI 后台上下文，普通账号仍限制在自身租户。模型管理与任务创建人权限保持独立校验。

## 合同客户确认扩展

合同 v3 将非逐字匹配的内容保留为 `needs_review=true`，用 `review_reasons` 说明原因；任务完成状态为 succeeded，用户自行核对采用。任务查询新增只读 `failure_info`，含 title/message/suggestions/field_label/next_action/can_retry，原 error_code/error_message 保留供诊断。详见 [CONTRACT_REVIEW.md](CONTRACT_REVIEW.md)。

## 多系统集中日志（2026-10-16）

- GET `/api/ops/log-systems/`：当前账号可见来源列表（id/name/backend/tenant_mode）；不暴露 Loki 地址与空间配置。未具跨租户运维权限的日志账号只见 AI 本地来源。
- GET `/api/ops/central-logs/`：system 必填；q（200 字）、level、category、service、request_id、task_id、problems、scope、date_from/to、limit（1–200，默认 100）。默认 24h、最大 31 天，按时间倒序，返回 items/has_more/limit/date_from/to；不提供精确 total。超限请缩小查询，暂无游标翻页。
- AI 来源 scope 为 tenant（使用经授权的 Tenant-Id）、all 或 system；Our 等 independent 来源查看该系统独立空间，忽略 AI 租户筛选。所有集中来源均要求日志查看及跨租户运维权限。
- 响应 400：参数或系统未配置；403：权限不足；503：Loki 不可用或无法处理响应。前端不接受 Loki 地址、空间头和任意 LogQL；后端只读固定目标，不导入外部日志。

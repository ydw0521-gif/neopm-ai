# 上传合同自动填单：后端接口与接入边界

2026-10-16。此版本只开发后端，未修改任何前端或连接生产。

## 当前可以使用的部分

新增 `contract_autofill` v1 场景，覆盖截图29个字段，并提供签署日期、币种、原合同、税率百分数和签订金额口径，共34个稳定语义字段。原 `contract_extract` v3 九字段接口保持原样。

文件解析继续支持 TXT、文字层 PDF、DOCX。新结果包含字段证据、冲突候选、付款节点及税率明细。引用存在仅表示可在输入中找到，不证明模型理解正确。不同表述、来源不明和冲突字段保留建议，供用户修改，不直接作为确定值预填。

草稿支持唯一精确基础资料匹配、业务上下文默认值、十进制金额计算、手动编辑、重置、版本检查和整单确认。用户无需逐字段勾选。申请人/业务日期只能来自业务上下文；文件合同编号与业务系统生成编号分开。

**尚未实现实际原系统连接。** 默认 `UnconnectedBackend` 不导入 `core`、不读取原业务数据库、不匹配真实基础资料，也不创建业务合同。确认保存返回503与 `business_connector_unavailable`。已有的是保存编排接口和适配器契约，不能称为原系统落单已完成。业务测试使用隔离替身，不是原系统联调。

尚无 OCR、原系统身份交换/账号映射、原页面入口及前端自动填表。扫描 PDF 返回现有 `ocr_required` 提示，图片不能直接作为可解析合同。

## 调用顺序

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

## 金额与条款规则

- `amount_basis` 为 gross（含税）或 net（不含税）。原文没说明时不猜签订金额口径；文件没有变更金额时，只有业务上下文明确 `initial_contract=true` 且合同性质为原始，才复制初始金额作为变更后金额。
- 金额使用 Decimal、人民币元语义和两位小数，`万元/亿元` 换算，税率百分数最多四位小数。业务适配器必须处理实际币种与小数位规则；多币种、非两位币种不应直接落单。
- 任意两项含税/不含税/税额可校验或推导第三项；明确单税率可反算，四舍五入，允许0.01元误差。对已给三项同时检验相加关系和税率。负数、非有限数、含糊金额与超过范围的值拒绝。
- 多税率首版阻止单合同自动保存，需拆分或业务适配扩展；税率证据不确定时停止反算，用户可明确修正税率。不能选平均税率掩盖问题。
- 多候选、无权限和相似名称不产生数据库 ID，不自动新建客户/供应商/项目。用户填入的无效关联，即使为可选字段也阻止保存，避免静默丢弃编辑。
- 补充合同必须关联有权限的原合同。初始合同不生成合同变更、收入、产值、分摊、结算等记录。
- 不根据比例自动计算条款金额：可能涉及累计比例、不含税口径或支付上限。保留原文比例/金额供核对；合计超过100%提示核对，结束日期不能早于开始日期，条款条件不得为空。

## 原业务适配器必须提供的能力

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

## 幂等、清理与运行

草稿表 `ai_contract_draft` 仅属于独立 AI 数据库。正文、引用和编辑内容存于 encrypted_document，使用现有独立 Fernet 密钥；HTTP 草稿接口诊断不采集合同正文/银行账户。原模型调用/任务诊断沿用现有正文采集配置，部署应按业务敏感等级设置 `OPS_LOG_CAPTURE_CONTENT`；此功能不意味着所有模型输入和结果日志均已加密。

确认前先持久化固定提交内容，状态改为 submitting；外部保存用稳定键 `contract-draft:{UUID}`。网络失败、响应格式有误或结果未知均保留 submitting，以同一内容/键重试。真正的跨服务防重保证来自业务端持久幂等，不能靠 AI 本地事务代替。若权限、表单或固定提交内容改变，需要业务端核对已有结果，不自动解除锁定或新建单据。

沿用 `ai_maintenance` 与结果保留期（默认90天）：过期未提交草稿清理；saved 清除草稿正文和源任务结果但保留最小任务/草稿/业务 ID/项目作用域幂等关联；submitting 保留固定内容直至业务核对，不能自动清除未知保存结果。幂等关联的进一步归档需在原业务幂等策略确定后设计。

更新代码后运行 `python manage.py migrate`，再重启 Web/worker。本次只在隔离测试数据库执行迁移，没有修改本地实际数据库或生产数据库。

新增完整合同加多节点引用可能需要较高输出预算，建议管理员用4096–8192输出 Token起测并观察截断，不自动调整已有配置或产生模型调用。真实模型识别质量尚待代表性样本验收。

## 验证记录

2026-10-16：合同后端46项、原 AI93项、账号/运维68项，共207项隔离测试通过。合同新增测试使用独立账号、内存 SQLite、模拟模型及业务主从表替身，覆盖证据、34字段目录、权限/跨租户、重名与无效 ID、金额/税率/多税率、条款、编辑不覆盖、版本冲突、整单确认、超时后幂等、主从事务回滚、日志正文隐藏及过期清理。

```powershell
python manage.py test contract_tests --settings=config.contract_test_settings --noinput
python manage.py test ai.tests --settings=ai.tests.settings --noinput
python manage.py test accounts ops --settings=config.test_settings --noinput
python manage.py makemigrations ai --check --dry-run --settings=config.test_settings
```

Jenkins 增加第三组隔离测试。没有运行真实 Jenkins/Docker、PostgreSQL 并发、原系统接口、浏览器或计费模型测试，不能用上述替身结果代替这些验收。

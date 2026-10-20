# 合同主从保存模拟

本地独立 AI 服务可通过原助手草稿卡片完成模拟保存，主表及条款确实写入 `ai_simulation_*` 表；没有向原系统发请求、导入原业务模型或写原业务库。模拟结果始终返回 `simulation=true`、`simulation_saved=true`、`business_saved=false`。

## 对照的原业务代码

- `neopm_server/core/api/contract/contract.py:140`：专用创建接口从认证身份注入租户、创建人、修改人、申请人，并检查项目，再走 `ContractFormSerializer`。该入口的 `contract_fields` 是额外字段值，不是付款条款。
- `neopm_server/core/api/app/app_list.py:59`、`:1309`：动态入口依据应用字段配置赋值、唯一性校验，保存当前主/从表，配置父外键并执行计算；不能把语义字段直接解包为生产 ORM 参数。
- `neopm_server/core/models/contract.py:334`、`core/models/sys.py:686`：服务端生成内部单据编号；文件 `contract_number` 与内部 `number` 不同。
- `neopm_server/core/models/contract.py:1420`：条款关联合同，包含 `seq/sequence`、`description`、`pay_rate`、金额、起止日期和组织/身份字段。
- `neopm_server/core/choices.py:382`：单据状态 `0` 为待提交。保存和提交审批是分开的操作，本模拟不运行审批。

本实现按这些结构模拟关键步骤，没有声称逐行复制原接口。主从事务、固定提交和持久幂等用于整单模拟；原专用创建接口本身没有整单写入付款条款。生产动态 AppList/AppListField、风险规则、编号模板、组织数据权限、外部同步及完整审批引擎仍需真实业务适配器接入。

## 流程

1. 用户上传附件分析，或提交已完成分析生成草稿；模型不能直接保存。
2. 预览只展示当前用户、当前租户的演示资料。唯一精确匹配才采用；缺失字段展示候选而不自动选取。示例文件位于 `samples/合同模拟示例.txt`，全部内容虚构。
3. 用户在卡片核对，保存修改后再点“核对并模拟保存”，提交草稿版本和预览哈希。
4. 后端固定提交、实时复核用户与模拟项目/往来单位等资料，校验金额、税率、类型、关联项目和条款。
5. 同一事务建立主表、生成 `SIM-HT-日期-流水`、建立有顺序的条款；任何条款失败均回滚主从。
6. 相同草稿重复确认复用同一模拟单据。提交后回执丢失时保留 submitting，使用相同幂等键重试，不重复建单。
7. 返回模拟编号，状态为待提交。可通过卡片“查看模拟保存结果”或 `GET /api/ai/contracts/simulations/{id}/` 读取自己的模拟单据。

申请人从服务端当前账号获取，业务日期来自服务端；文件编号保留在 `contract_number`。主表记录租户/创建人/修改人，`amount_basis` 映射为模拟配置的 `is_including_tax='1'/'0'`；百分数 `ratio` 映射为模拟条款的 `pay_rate`（0–100）。真实应用的布尔表示、比例单位与别名还需依据实际字段配置确认。金额以 Decimal 校验并在快照中保留十进制文本，不复制原 Float 的精度问题。

模拟基础资料与主从记录分表；正文、账户和字段快照加密保存，初始化只写虚构基础资料，不读取原系统客户或项目。模拟记录按账号与租户隔离，账号锁定或项目停用后复核权限。身份和业务关联不由模型指定。

## 启用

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

## 验证

隔离测试使用内存数据库、真实模拟适配器及真实主从事务，覆盖完整确认、字段映射、防重、条款失败回滚、提交后回执丢失、权限撤回、跨用户/租户、候选不自动采用、只读身份、金额复核、模式切换和初始化防重。浏览器使用受控响应检查模拟提示、确认文案和模拟回执；不以模拟通过替代真实原系统验收。


2026-10-19：随用户要求的 AI 数据库迁移扩展本地 PostgreSQL 支持；LOCAL_MODE 与显式模拟开关仍必须同时成立，生产仍拒绝模拟。保存仍仅操作 AI 自有模拟表。验证结果见 POSTGRES_LOCAL.md。

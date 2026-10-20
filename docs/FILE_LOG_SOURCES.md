# 配置目录查看系统日志

> 同机 Docker 部署现优先使用[Docker 日志来源](DOCKER_LOG_SOURCES.md)：页面选择项目/容器即可，无需配置文件目录。

2026-10-20：日志页新增「日志来源」，可为不同系统配置目录，无需给业务容器添加采集标签，也不要求接入 Alloy/Loki。原有本地 AI 日志与 Loki 来源仍可使用。

## 使用

1. 部署新后端和前端，备份独立 AI 数据库，执行 `python manage.py migrate`（新增 ops/0003），重启 Web 与告警扫描器。来源配置保存在 AI 自有数据库，不修改业务库。
2. 部署管理员设置 `OPS_LOG_ALLOWED_ROOTS` 为 JSON 绝对目录数组，并重启后端/告警扫描器。例如 Linux 为 `["/srv/logs"]`，Windows 为 `["D:/app-logs"]`。本机开发默认仅允许本项目 `.local/logs`，不会授权整个磁盘。根目录必须实际存在，且后端操作系统账号有读取权限。
3. 运维账号登录 → 运行日志 → 日志来源 → 新增日志来源。填写系统名称、唯一标识、日志目录、文件匹配、编码、服务名称和时区。
4. 保存后点击「测试读取」，检查脱敏预览；点击「查看日志」进入该系统的运行日志。可按时间、关键词、级别、分类、请求/任务编号筛选和自动刷新。来源可编辑、停用、重新启用；标识创建后不可修改。停用不会删除原文件。

示例：CRM 目录 `/srv/logs/crm`，规则 `app.log*`，UTF-8，服务 `crm-web`，时区 `Asia/Hong_Kong`。每个来源读取当前目录，不递归子目录；可为不同子目录建立不同来源。日志页面不会列出其他来源的目录。

只有同时具备日志查看和跨租户运维权限的账号（或超级管理员）能管理和读取文件来源；普通账号保留原 AI 租户日志权限。文件来源是独立系统范围，不以顶栏 AI 租户过滤第三方系统。管理入口提示允许的根目录，浏览器不能通过日志查询接口临时指定文件路径。

## Docker 与 Jenkins

容器只能读取挂载进去的目录。宿主机有 `/srv/logs/crm` 和 `/srv/logs/erp` 时，仅需把 `/srv/logs` 作为公共根目录只读挂载到日志后端和告警扫描器；之后在页面分别配置 `/host-logs/crm`、`/host-logs/erp`，无需修改两个业务系统的 Compose。

提供 `deploy/compose.file-logs.yml` 覆盖文件：关闭 Loki 来源、恢复 AI 数据库日志索引，创建普通内部日志网络，给 backend/alerts 挂载目录，不依赖 Alloy/Loki 网络。配置服务器 `.env`：

```dotenv
FILE_LOG_HOST_ROOT=/srv/logs
```

后端 Jenkins 选择 `LOG_SOURCE_MODE=file`，并保持 `INITIALIZE_OBSERVABILITY=false`。后续发布继续选择 file 模式。流水线仍先备份数据库再迁移；新页面需另行发布前端。已有 Loki 服务及其历史数据不会自动删除，切换后也不会把它们导入文件日志。

手工部署时，所有 Compose 操作必须带同一组覆盖文件；示例从后端项目根目录执行：

```sh
docker compose -f compose.yaml -f deploy/compose.file-logs.yml config --quiet
# 已有部署先使用既有备份流程备份数据库，再升级。
docker compose -f compose.yaml -f deploy/compose.file-logs.yml up -d --build backend worker alerts maintenance
```

独立前端仍沿用原发布方式。若使用根 Compose 联合前端部署，再显式启动 `frontend`。后端自身的 AI 运行日志继续使用原数据库索引，外部文件只按需读取，不写入 RuntimeLog。

目录应仅包含允许运维读取的日志。不同挂载点可由部署管理员增加只读挂载并加入允许根目录。其他服务器的文件需先通过现有采集或文件系统挂载使其在本机可读，本版本不支持在页面填写 SSH 账号、远程 Windows 路径或直接访问另一台机器。

仅输出 Docker stdout/stderr 的系统需要先落盘，或继续使用已有 Loki 来源。配置目录不会自动让应用产生文件日志。

## 文件格式与查询范围

- 支持 UTF-8、GB18030/GBK，逐行 JSON 对象和普通文本；`.log`、`.jsonl` 及未压缩轮转文件可用。自动跳过符号链接、非普通文件和 `.gz/.zip/.bz2/.xz`，不递归、不解压。
- JSON 时间识别 `created_at`、`timestamp`、`time`、`@timestamp` 的 ISO 日期字符串；消息支持 `message/msg`、级别支持 `level/levelname`，沿用已有分类、事件、请求号、任务号。普通文本识别开头的 ISO/`YYYY-MM-DD HH:mm:ss` 日期及 DEBUG/INFO/WARN/WARNING/ERROR/FATAL/CRITICAL，缩进堆栈随前一条记录显示。
- 日期不带时区时使用来源配置时区；无法识别日期时使用文件修改时间，详情明确标记。JSON 数字时间戳、其他日期模板及多行 JSON 暂不支持。消息不渲染为 HTML。
- 服务身份来自来源配置，正文的 system/service 不能改变归属。日志展示和预览复用既有脱敏，不展示凭证字段。原文件保留内容不受本页面更改。
- 查询最新 100 条（API 最多 200）。每次最多扫描 100 个匹配文件、10,000 个目录项、每文件末尾 1 MiB，总计 8 MiB，并设 3 秒处理预算。按解析出的时间倒序；同时间记录不承诺跨文件顺序。
- 达到扫描预算、超长事件或最后一行尚未写完时明确显示结果可能不完整。时间/关键词筛选只作用于本次已扫描内容，不表示完整历史检索。目录不可读返回 503，空目录正常显示无匹配文件。
- 每次刷新重新枚举文件，支持新建、重命名轮转和截断；轮转期间若文件消失/替换，提示重试。未结束的最后一行留待后续读取。
- 不复制日志、不提供额外历史留存。文件删除或轮转清理后，此页面也无法查询；大规模历史检索继续使用 Loki。
- 文件来源可供现有事件告警读取，但需要结构化 `event_code`。窗口扫描不完整时扫描失败、保留原告警，不推断恢复或漏执行。普通文本本身不能提供业务成功/失败事件与任务运行状态。

API：`GET/POST /api/ops/log-sources/`，`PATCH /api/ops/log-sources/{id}/`，`POST /api/ops/log-sources/{id}/probe/`；查看沿用 `/api/ops/log-systems/` 和 `/api/ops/central-logs/?system={id}`。

## 验收

在授权目录准备含当前日期的脱敏测试日志，页面新增来源、测试读取、查看及搜索，追加一行后刷新，再轮转并验证新文件；切换其他来源不应混入原来源。普通账号调用来源管理/读取接口应被拒绝，越过允许根目录的保存应失败。目录不可读应明确报错。Docker 挂载及真实服务器日志格式仍需在部署环境验收。

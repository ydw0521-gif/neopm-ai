# 同一台服务器，直接查看 Docker 日志

2026-10-20：日志来源默认使用 Docker。所有系统部署在同一 Docker Engine 时，只需给 AI 日志后端接通该 Engine，页面配置 Compose 项目/服务或容器名称，即可查询 stdout/stderr。不需要改动各业务系统的 Compose、添加采集标签、配置日志文件目录或启动 Alloy/Loki。

## 服务器一次性接入

后端仍以非 root 用户运行。查看 socket 所属组，并在 AI 服务器 `.env` 中填写数字组 ID：

```sh
stat -c '%g' /var/run/docker.sock
```

```dotenv
DOCKER_SOCKET_GID=上一步输出的数字
```

后端 Jenkins 选择 `LOG_SOURCE_MODE=docker`（新默认），`INITIALIZE_OBSERVABILITY=false`，部署前端新版本。流水线使用 `deploy/compose.docker-logs.yml`，只给 backend/alerts 挂载 `/var/run/docker.sock`，恢复 AI 本地数据库日志索引，不再依赖 Loki 网络。既有服务及数据卷继续保留。

手工维护时统一使用同一组 Compose 文件：

```sh
docker compose -f compose.yaml -f deploy/compose.docker-logs.yml config --quiet
# 已有环境按原备份流程备份数据库，再更新应用与迁移。
docker compose -f compose.yaml -f deploy/compose.docker-logs.yml up -d --build backend worker alerts maintenance
```

新增迁移为 `ops.0004_dockerlogsource`。独立前端沿用原发布方式；仅在使用联合部署时额外启动 `frontend`。不需要重启其他业务系统。

Docker socket 属于主机管理权限：`:ro` 是挂载属性，不是 Docker API 只读授权。本功能只调用 GET 版本、容器列表、容器日志，没有执行命令、启停或删除接口。来源管理和读取都要求统一运维权限；不要给普通业务账号此权限，也不要向公网开放 Docker API。需要收紧主机权限时，可由部署方配置固定 `OPS_DOCKER_URL` 指向受控日志代理，页面不能修改该地址。

## 页面配置

登录 → 运行日志 → 日志来源 → 新增日志来源，默认「Docker 容器日志」。

- 按 Compose 项目：从自动发现列表选择项目，可选择服务；不选服务表示项目全部常驻服务，排除 `docker compose run` 的一次性容器。使用 Docker 已有 `com.docker.compose.project/service` 元信息，不需要手动加标签。容器重建后会重新发现新实例。
- 按容器名称：从当前容器中添加，或填写名称，逗号/换行分隔。适用于不使用 Compose 的系统。按名称精确匹配，容器重建后需保持相同名称。

填写系统名称和唯一来源标识，保存后点击「测试读取」查看最近 24 小时的脱敏预览，再点「查看日志」。支持时间、关键词、级别、服务、请求/任务号过滤及每 5 秒自动刷新；详情显示容器、stdout/stderr/console 及容器短 ID。可编辑、停用和重新启用；来源标识不可修改。

只列出安全的项目/服务/容器名称与状态，不返回环境变量、挂载或启动命令。既有文件来源保留为兼容选项，原本地 AI 与 Loki 查询继续可用。

## 日志范围

- 通过 Docker Engine `/containers/{id}/logs` 获取，与 `docker logs` 同源；不读取 `/var/lib/docker` 内部文件，不需要容器提供业务日志目录。应用必须输出到 stdout/stderr，且该容器的日志驱动需要支持读取。
- 每次刷新重新枚举容器，包含尚未删除的已停止容器。容器已删除时日志无法取回；驱动已轮转清理的记录也不会恢复。不导入 RuntimeLog，不复制、长期保留外部系统日志。
- 默认查询最近 24 小时、展示最新 100 条；API 最多返回 200 条。每容器最多拉取尾部 2000 行，每次最多 20 个容器、总计 8 MiB。达到读取范围时明确提示结果可能不完整，搜索仅作用于本次取回的保留日志，不承诺完整历史。
- 兼容 TTY 原始文本和 stdout/stderr 多路复用帧。文本/JSON 消息复用已有解析、脱敏；展示和筛选时间以 Docker 时间为准，正文不能伪造系统、服务或容器归属。
- 没有容器或 Docker 不可访问时明确报错；某个容器读取失败时整体请求失败，不把部分失败当作“无日志”。后台事件告警可读取 Docker 来源，但需要 JSON 业务事件；读取窗口不完整时不推断恢复。
- 项目列表为空或 503 时检查 socket 挂载、数字组 ID、Docker 服务、所连 Engine，以及容器是否仍存在。页面的“容器服务”与 AI 租户无映射，外部系统来源使用独立范围。

本机使用独立测试后端和受控 Docker API 验证基础接入；真实服务器 socket、权限和日志驱动需在目标机部署后验证，不能将受控响应称为真实 Docker 验收。

API：`GET /api/ops/docker-containers/`；来源管理沿用 `/api/ops/log-sources/`，创建 Docker 来源传 `kind=docker`、`project/services` 或 `containers`，查看仍使用 `/api/ops/central-logs/?system={id}`。

依据：[Docker Engine API](https://docs.docker.com/reference/api/engine/)。

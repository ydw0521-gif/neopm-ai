# 写日志与查看日志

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

AI 来源默认隐藏耗时小于 1 秒、INFO 级别且 HTTP 2xx/3xx 的已知 GET 查询；可以取消勾选恢复。筛选在 Loki 查询端、条数限制之前执行，不删除原始日志。异常、慢请求和业务日志保留；按请求或任务精确追踪时绕过降噪。其他系统不套用 AI 接口规则。

页面统计只描述本次最多 100 条返回记录，不代表整个时段的总数。自动刷新保持列表和已打开的详情；更换条件、租户、来源或读取失败时清空不再适用的记录。

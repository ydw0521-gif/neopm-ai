# 原业务系统接入契约

当前尚未对原系统新增接口。独立后端不导入 `core`，不连接原业务数据库，不自动接受原系统 JWT。

## 身份

本服务使用 `accounts.User`、`accounts.Tenant` 及独立 JWT。未来单点登录需要受信身份交换或令牌验证协议，并维护部署、用户与租户映射；不能直接相信浏览器提交的用户或租户 ID。配置管理权限不授予业务读取权。

## 资料适配器

生产默认 `ai.integrations.DisabledBusinessBackend`。后续在独立服务配置受审查的适配器类，实现：

```python
class BusinessBackend:
    def collect_sources(self, user, tenant_id, data):
        # 与业务系统核验调用主体，复用原权限，返回最小必要资料。
        return [{'id': 'track_project:123', 'object_type': 'track_project',
                 'object_id': 123, 'name': '项目名称', 'location': 'record', 'text': '授权文本'}]

    def check_sources(self, task, user):
        # 执行及结果查询时，复核用户、租户、来源权限和关联归属。
        # 不可访问时抛 AIError；不能静默略过。
        pass
```

这是接口形状示例，不是可直接启用的适配器。真实适配器应通过固定的业务服务地址调用受控接口，定义服务鉴权、用户映射、重放保护、超时和响应大小，不允许客户端指定任意 URL、SQL 或文件路径。

必须复核项目进展记录及附件是否仍属于所选对象；权限撤回时不得继续发送正文或展示旧结果。异常不得携带上游凭证、正文或内部连接配置。

测试替身 `ai.tests.host.business.FixtureBusinessBackend` 使用隔离业务模型，禁止用于生产。

## 当前 API 行为

- 直接提交 `text` 或 `files`：可独立受理，仍需有效模型及运行设施。
- 提交 `source_type/source_id`：默认返回 503 / `business_connector_unavailable`，不会创建任务或猜测权限。
- 未指定业务对象但提交 `attachment_ids`：拒绝。上传文件不写入原业务附件。
- 原系统回填、跨系统登录及多项目汇总尚未实施；本次拆分不修改原业务系统接口。

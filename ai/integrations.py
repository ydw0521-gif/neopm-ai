"""业务接入契约；独立服务默认不读取任何原业务库。"""
from .errors import AIError


class DisabledBusinessBackend:
    """未完成业务系统对接时明确拒绝，不把对象 ID 当成访问授权。"""

    def collect_sources(self, user, tenant_id, data):
        """后续适配器通过业务接口读取最小必要资料并核验权限。"""
        raise AIError('business_connector_unavailable', '业务系统尚未接入，请先提交文本或文件分析。', 503)

    def check_sources(self, task, user):
        """执行及读取历史结果时需要业务系统复核来源权限。"""
        raise AIError('business_connector_unavailable', '业务系统尚未接入，无法复核资料权限。', 503)

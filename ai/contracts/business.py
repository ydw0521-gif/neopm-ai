"""受部署配置控制的业务适配器，不加载原业务模型或跨库读取。"""
from django.utils.module_loading import import_string

from ai.conf import option
from ai.errors import AIError
from .schema import FIELDS


class UnconnectedBackend:
    """文件识别和预填可用；没有业务连接时明确禁止正式保存。"""
    def describe(self, user, tenant_id, target, project_id):
        return {'connected': False, 'schema_version': 'unconnected-v1', 'fields': {},
                'defaults': {}, 'initial_contract': False, 'terms_required': False}

    def candidates(self, user, tenant_id, target, field, text, selected_id, context):
        return []

    def validate(self, user, tenant_id, target, values, terms, context):
        return []

    def save(self, user, tenant_id, target, values, terms, context, idempotency_key):
        raise AIError('business_connector_unavailable', '尚未接入原业务保存接口，不能创建合同单据。', 503)


def backend():
    """路径只能由管理员部署配置指定，请求和模型均不能选择实现类。"""
    if str(option('CONTRACT_SIMULATION', 'false')).lower() in ('true', '1', 'yes'):
        from .simulation import SimulationBackend, guard
        guard()
        return SimulationBackend()
    return import_string(option('CONTRACT_BACKEND', 'ai.contracts.business.UnconnectedBackend'))()


def describe(adapter, user, tenant_id, target, project_id):
    result = adapter.describe(user, tenant_id, target, project_id)
    if (not isinstance(result, dict) or not isinstance(result.get('fields'), dict)
            or not isinstance(result.get('defaults'), dict)
            or not isinstance(result.get('schema_version'), str)
            or not 1 <= len(result['schema_version']) <= 200
            or not isinstance(result.get('connected'), bool)
            or set(result['fields']) - FIELDS.keys() or set(result['defaults']) - FIELDS.keys()):
        raise AIError('invalid_business_schema', '业务表单配置不可用，请联系管理员。', 503)
    for config in result['fields'].values():
        if not isinstance(config, dict) or any(key in config and not isinstance(config[key], bool)
                                               for key in ('required', 'writable')):
            raise AIError('invalid_business_schema', '业务字段的可写或必填配置有误。', 503)
    for key in ('initial_contract', 'terms_required'):
        if key in result and not isinstance(result[key], bool):
            raise AIError('invalid_business_schema', '业务表单配置不可用，请联系管理员。', 503)
    if result.get('mode', 'business') not in ('business', 'simulation'):
        raise AIError('invalid_business_schema', '业务执行模式不可用。', 503)
    return result

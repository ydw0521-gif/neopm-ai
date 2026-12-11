import base64
import hashlib
import json

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from ai.errors import AIError
from ai.models import AnalysisTask, ScenarioExecution
from ai.security import encrypt, decrypt
from ai.system_access import check_identity
from ops.events import emit
from ops.exchanges import clean_text
from . import client
from .data import connection_for, external_tenant, match_fields, catalog_table
from .schema import field_definitions, values_for, payload_for


def workflow_config(value, tenant_id, fields, *, platform_admin=False):
    if value == {}:
        return {}
    # 旧版本标识仅保留兼容，后续处理不再据此查询固定业务表。
    allowed = {'connection_id', 'connection_revision', 'source_revision', 'app_id', 'contract_category_id',
               'table', 'columns', 'details',
               'create_path', 'unresolved', 'import_fingerprint'}
    if not isinstance(value, dict) or set(value) - allowed or type(value.get('connection_id')) is not int:
        raise ValidationError('业务执行配置无效。')
    connection = connection_for(tenant_id, value['connection_id'])
    source = connection.data_source
    if not platform_admin:
        external_tenant(tenant_id, source)
    result = dict(value)
    if any(key in result for key in ('table', 'columns', 'details')):
        from .inputs import TableInput, DetailInput
        from .importer import selected_table
        selection = TableInput(data={key: result[key] for key in ('table', 'columns') if key in result})
        selection.is_valid(raise_exception=True)
        selected_table(source, **selection.validated_data)
        detail_input = DetailInput(data=result.get('details', []), many=True)
        detail_input.is_valid(raise_exception=True)
        for detail in detail_input.validated_data:
            selected_table(source, detail['table'], detail['columns'])
    if result.get('create_path'):
        client.relative_path(result['create_path'])
    if not isinstance(result.get('unresolved', []), list) or any(not isinstance(v, str) for v in result.get('unresolved', [])):
        raise ValidationError('待适配字段必须是字段名列表。')
    if result.get('connection_revision', connection.revision) != connection.revision or result.get('source_revision', source.revision) != source.revision:
        raise AIError('business_config_changed', '连接或数据源已变更，请重新导入配置。', 409)
    result.update(connection_revision=connection.revision, source_revision=source.revision)

    def check(items):
        for field in items:
            if field['type'] == 'reference':
                ref = field['reference']
                catalog_table(source, ref['table'], [ref['id_column'], ref['name_column'], ref['tenant_column'],
                    *ref['filters'], *([ref['global_column']] if ref.get('global_column') else [])])
            elif field['type'] in ('object', 'object_list'):
                check(field['children'])
    check(field_definitions(fields))
    return result


def execution_data(execution):
    return {'task_id': str(execution.task_id), 'status': execution.status, 'result': execution.result,
            'error_code': execution.error_code, 'message': execution.error_message,
            'created_at': execution.created_at, 'finished_at': execution.finished_at}


def confirm(task, user, fields):
    if task.owner_id != user.pk or task.tenant_id != user.tenant_id:
        raise PermissionDenied('任务不存在或无权访问。')
    if task.status != AnalysisTask.SUCCEEDED or not task.scenario_snapshot.get('workflow'):
        raise AIError('business_not_ready', '仅已完成提取的业务场景任务可以确认。', 409)
    identity = check_identity(user, 'scenarios:execute')
    if identity is None or identity.tenant_binding_id is None:
        raise PermissionDenied('业务新增需要由接入系统的外部用户确认。')
    definition = task.scenario_snapshot
    workflow = definition['workflow']
    connection = connection_for(task.tenant_id, workflow['connection_id'])
    tenant = external_tenant(task.tenant_id, connection.data_source)
    if identity.tenant_binding.source.data_source_id != connection.data_source_id or str(identity.tenant_binding.external_tenant_id) != tenant:
        raise PermissionDenied('任务数据源与外部用户身份不匹配。')
    values = values_for(definition['schema'], fields)
    digest = hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    # 重复确认不重新查询资料或调用接口；不同数据不能覆盖已经确认的版本。
    existing = ScenarioExecution.objects.filter(task=task).first()
    if existing:
        if existing.input_hash != digest:
            raise AIError('confirmation_conflict', '此任务已确认其他数据，请新建任务。', 409)
        return existing
    values, _, _ = match_fields(definition['schema'], values, connection.data_source, tenant, confirming=True)
    with transaction.atomic():
        AnalysisTask.objects.select_for_update().get(pk=task.pk)
        execution = ScenarioExecution.objects.filter(task=task).first()
        if execution:
            if execution.input_hash != digest:
                raise AIError('confirmation_conflict', '此任务已确认其他数据，请新建任务。', 409)
            return execution
        execution = ScenarioExecution.objects.create(task=task, tenant_id=task.tenant_id, input_hash=digest,
            encrypted_fields=encrypt(json.dumps(values, ensure_ascii=False)), external_user_id=identity.external_id,
            external_tenant_id=tenant)
    emit('scenario.confirmed', tenant_id=task.tenant_id, actor_id=user.pk, task_id=task.pk)
    return execution


def execute(execution, user, token):
    task = execution.task
    if task.owner_id != user.pk or task.tenant_id != user.tenant_id:
        raise PermissionDenied('任务不存在或无权访问。')
    identity = check_identity(user, 'scenarios:execute')
    if identity is None or identity.external_id != execution.external_user_id:
        raise PermissionDenied('执行身份与确认用户不一致。')
    if execution.status != 'confirmed':
        return execution
    workflow = task.scenario_snapshot['workflow']
    connection = connection_for(task.tenant_id, workflow['connection_id'])
    if not workflow.get('create_path') or not connection.base_url:
        execution.error_code = 'business_not_configured'
        execution.error_message = '已保存确认结果；尚未配置原系统新增接口，未新增数据。'
        execution.save(update_fields=['error_code', 'error_message', 'updated_at'])
        return execution
    if workflow.get('unresolved'):
        raise AIError('business_mapping_unresolved', '场景仍有待适配字段，请管理员核对参数映射。', 409)
    if (connection.revision != workflow['connection_revision'] or connection.data_source.revision != workflow['source_revision']
            or external_tenant(task.tenant_id, connection.data_source) != execution.external_tenant_id):
        raise AIError('business_config_changed', '业务连接已变更，请使用新配置重新提取确认。', 409)
    # 由原系统验证签名后才读取 claims，不用本系统密钥伪造原系统身份。
    try:
        code, body = client.call(connection, connection.verify_path, {'token': token}, token, execution.external_tenant_id)
    except AIError as error:
        if error.unknown:
            raise AIError('business_identity_unavailable', '暂时无法验证原系统身份，未调用新增接口，请稍后重试。', 503) from None
        raise
    if code != 200 or body.get('result') in ('0', 0):
        raise AIError('business_identity_invalid', '原系统访问令牌验证失败，请重新登录原系统。', 409)
    try:
        segment = token.split('.')[1]
        claims = json.loads(base64.urlsafe_b64decode(segment + '=' * (-len(segment) % 4)))
        if claims.get('token_type') != 'access' or str(claims.get('user_code')) != execution.external_user_id:
            raise ValueError()
    except (ValueError, IndexError, TypeError, AttributeError):
        raise AIError('business_identity_mismatch', '原系统访问令牌与当前操作用户不一致。', 409) from None
    if not execution.encrypted_fields:
        raise AIError('business_input_expired', '已确认字段超过保留期限，请重新提交资料。', 409)
    values = json.loads(decrypt(execution.encrypted_fields))
    values, _, _ = match_fields(task.scenario_snapshot['schema'], values, connection.data_source,
                               execution.external_tenant_id, confirming=True)
    payload = payload_for(task.scenario_snapshot['schema'], values)
    # 先提交执行意图再发送。崩溃后由维护任务标为 unknown，不自动重放。
    with transaction.atomic():
        execution = ScenarioExecution.objects.select_for_update().get(pk=execution.pk)
        if execution.status != 'confirmed':
            return execution
        execution.status, execution.started_at = 'executing', timezone.now()
        execution.error_code = execution.error_message = ''
        execution.save()
    emit('scenario.executing', tenant_id=task.tenant_id, actor_id=user.pk, task_id=task.pk)
    try:
        code, body = client.call(connection, workflow['create_path'], payload, token, execution.external_tenant_id)
        if 200 <= code < 300 and str(body.get('result')) == '1' and isinstance(body.get('data'), dict) and body['data'].get('id'):
            execution.status = 'succeeded'
            execution.result = {'id': body['data']['id']}
        else:
            # 业务接口失败时也可能已保存部分数据，不能自动重复新增。
            execution.status = 'unknown'
            execution.error_code = 'business_result_unconfirmed'
            message = body.get('client_msg') or body.get('message') or '请核实原系统执行结果。'
            execution.error_message = clean_text(str(message), (token,))[:240] + '；不会自动重复新增。'
    except Exception:
        execution.status = 'unknown'
        execution.error_code = 'business_result_unknown'
        execution.error_message = '原系统结果未能确认，请核实是否已新增；不会自动重试。'
    execution.finished_at = timezone.now()
    execution.save()
    emit('scenario.executed', tenant_id=task.tenant_id, actor_id=user.pk, task_id=task.pk,
         status=execution.status, error_code=execution.error_code)
    return execution

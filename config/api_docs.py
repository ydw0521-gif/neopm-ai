"""外部业务 API 的 OpenAPI 3 文档；字段来自生产序列化器，不访问业务库。"""
from pathlib import Path
from html import escape
import json
import re
from django.http import HttpResponse, JsonResponse
from django.views.decorators.http import require_GET
from rest_framework import serializers


def field_schema(field):
    if isinstance(field, serializers.ListField):
        schema = {'type': 'array', 'items': field_schema(field.child)}
        for attribute, key in [('max_length', 'maxItems'), ('min_length', 'minItems')]:
            if getattr(field, attribute, None) is not None:
                schema[key] = getattr(field, attribute)
    elif isinstance(field, serializers.ChoiceField):
        schema = {'type': 'string', 'enum': list(field.choices)}
    elif isinstance(field, serializers.IntegerField):
        schema = {'type': 'integer'}
    elif isinstance(field, serializers.BooleanField):
        schema = {'type': 'boolean'}
    elif isinstance(field, serializers.FileField):
        schema = {'type': 'string', 'format': 'binary'}
    elif isinstance(field, serializers.UUIDField):
        schema = {'type': 'string', 'format': 'uuid'}
    elif isinstance(field, serializers.DateTimeField):
        schema = {'type': 'string', 'format': 'date-time'}
    elif isinstance(field, serializers.DateField):
        schema = {'type': 'string', 'format': 'date'}
    elif isinstance(field, (serializers.JSONField, serializers.SerializerMethodField)):
        schema = {}
    else:
        schema = {'type': 'string'}
    for attribute, key in [('max_length', 'maxLength'), ('min_length', 'minLength'),
                           ('min_value', 'minimum'), ('max_value', 'maximum')]:
        value = getattr(field, attribute, None)
        if value is not None and schema.get('type') != 'array':
            schema[key] = value
    if field.allow_null:
        schema['nullable'] = True
    return schema


def serializer_schema(serializer):
    fields = serializer.fields
    schema = {'type': 'object', 'properties': {name: field_schema(field) for name, field in fields.items()}}
    required = [name for name, field in fields.items() if field.required and not field.read_only]
    if required:
        schema['required'] = required
    return schema


def schema_document():
    from ai.serializers import TaskCreateSerializer, TaskSerializer
    from ai.agent_views import CreateSerializer, MessageSerializer
    from ai.knowledge.views import SearchInput
    from ai.workflows.views import ConfirmInput

    ref = lambda name: {'$ref': '#/components/schemas/' + name}
    wrap = lambda data: {'type': 'object', 'properties': {
        'result': {'type': 'string', 'enum': ['1']}, 'message': {'type': 'string'}, 'data': data}}
    task = serializer_schema(TaskSerializer())
    for key in ('result', 'configuration_snapshot', 'parameters', 'failure_info'):
        task['properties'][key] = {'type': 'object', 'nullable': key in ('result', 'failure_info')}
    task['properties']['status'] = {'type': 'string', 'enum': [
        'pending', 'running', 'cancelling', 'succeeded', 'failed', 'cancelled', 'timed_out']}
    task['properties']['sources'] = {'type': 'array', 'items': {'type': 'object'}}
    task['properties']['output_fields'] = {'type': 'array', 'items': {'type': 'object'}}
    for key in ('original_configuration_id', 'actual_configuration_id'):
        task['properties'][key] = {'type': 'integer', 'nullable': True}
    task['properties']['used_fallback'] = {'type': 'boolean'}
    task['properties']['fallback_reason'] = {'type': 'string'}
    task['properties']['retry_of'] = {'type': 'string', 'format': 'uuid', 'nullable': True}
    schemas = {'TaskCreate': serializer_schema(TaskCreateSerializer()), 'Task': task,
               'ConversationCreate': serializer_schema(CreateSerializer()),
               'MessageCreate': serializer_schema(MessageSerializer()),
               'KnowledgeQuery': {key: value for key, value in serializer_schema(SearchInput()).items()}}
    schemas['ScenarioConfirmation'] = serializer_schema(ConfirmInput())
    schemas['ScenarioConfirmation'].update(additionalProperties=False)
    schemas['ScenarioConfirmation']['properties']['fields'] = {
        'type': 'object', 'description': '按任务 output_fields 定义提交全部确认字段；关联资料传原系统 ID，明细传对象数组。'}
    schemas['ScenarioConfirmation']['properties']['execute'].update(default=True)
    business_token = {'type': 'string', 'maxLength': 8192, 'writeOnly': True,
                      'description': '当前外部用户的原系统 access token；由可信后端传入，不入库。不是本服务的系统令牌。'}
    schemas['ScenarioConfirmation']['properties']['business_token'] = business_token
    schemas['ScenarioExecution'] = {'type': 'object', 'required': ['task_id', 'status'], 'properties': {
        'task_id': {'type': 'string', 'format': 'uuid'},
        'status': {'type': 'string', 'enum': ['awaiting_confirmation', 'confirmed', 'executing', 'succeeded', 'unknown']},
        'result': {'type': 'object', 'properties': {'id': {}}},
        'error_code': {'type': 'string'}, 'message': {'type': 'string'},
        'created_at': {'type': 'string', 'format': 'date-time'},
        'finished_at': {'type': 'string', 'format': 'date-time', 'nullable': True}}}
    schemas['TaskCreate']['properties']['scenario'].update(maxLength=50, pattern='^[a-z][a-z0-9_]{0,49}$')
    schemas['Conversation'] = {'type': 'object', 'properties': {
        'id': {'type': 'string', 'format': 'uuid'}, 'title': {'type': 'string'},
        'configuration_id': {'type': 'integer'}, 'busy': {'type': 'boolean'},
        'updated_at': {'type': 'string', 'format': 'date-time'},
        **{key: {'type': 'array', 'items': {'type': 'object'}} for key in ('messages', 'attachments', 'events', 'tasks')}}}
    schemas['KnowledgeSource'] = {'type': 'object', 'properties': {
        **{key: {'type': 'string'} for key in ('id', 'title', 'knowledge_base', 'document_id', 'version_id', 'location', 'text')},
        'version': {'type': 'integer'}, 'score': {'type': 'number', 'description': '检索排序分数，详情接口不返回。'}}}
    # 对外 query 不接受管理端检索调参。
    schemas['KnowledgeQuery']['properties'] = {key: value for key, value in schemas['KnowledgeQuery']['properties'].items()
                                               if key in ('query', 'base_id')}
    schemas['TaskCreate']['properties']['scenario']['description'] = 'GET /api/ai/scenarios/ 返回的已启用 code。'
    schemas['TaskCreate']['properties']['attachment_paths']['description'] = '共享附件根目录内的相对路径，使用 / 分隔；不接受 URL、绝对路径或 ..。仅任务接口支持。'
    schemas['TaskCreate']['description'] = '至少有正文、文件或已接通的业务来源；source_type/source_id 成对出现；attachment_ids 需业务适配器。'
    schemas['Error'] = {'type': 'object', 'required': ['result', 'code', 'message', 'request_id', 'details'], 'properties': {
        'result': {'type': 'string', 'enum': ['0']}, 'code': {'type': 'string'}, 'message': {'type': 'string'},
        'client_msg': {'type': 'string'}, 'data': {'nullable': True},
        'request_id': {'type': 'string', 'format': 'uuid'}, 'details': {'type': 'object'}, 'detail': {}}}
    paths = {}
    trace = {'name': 'X-Request-ID', 'in': 'header', 'required': False,
             'description': '可选 UUID；无效或缺失时重新生成。与消息正文 request_id、幂等键不同。',
             'schema': {'type': 'string', 'format': 'uuid'}}
    user = {'name': 'X-External-User-Id', 'in': 'header', 'required': True,
            'description': '原系统中稳定的真实用户标识，不得包含首尾空白或控制字符。',
            'schema': {'type': 'string', 'maxLength': 128}}
    tenant = {'name': 'X-External-Tenant-Id', 'in': 'header', 'required': False,
              'description': '多租户身份目录必填，传原系统租户 ID；与 X-External-User-Id 一起复核用户所属租户。首次使用有效的新租户时自动登记，不能省略后回退到运维租户。旧版单租户凭证可省略。',
              'schema': {'type': 'string', 'maxLength': 128}}
    response_headers = {'X-Request-ID': {'description': '本次 HTTP 请求追踪 UUID。', 'schema': {'type': 'string', 'format': 'uuid'}}}

    def operation(path, method, title, group, scope, data=None, body=None, status='200', description='', parameters=()):
        response = {'description': '成功；异步受理不代表分析成功。' if status == '202' else '成功',
                    'headers': response_headers, 'content': {'application/json': {'schema': wrap(data or {'type': 'object'})}}}
        op = {'operationId': group + '_' + method + '_' + path.replace('/', '_').replace('{', '').replace('}', ''),
              'summary': title, 'tags': [group], 'description': description + '\n所需授权：' + scope,
              'security': [{'SystemBearer': []}], 'parameters': [trace, user, tenant, *parameters],
              'responses': {status: response, **{str(code): {'$ref': '#/components/responses/Error'}
                                                for code in (400, 401, 403, 404, 409, 413, 415, 429, 500, 503)}}}
        if status == '202':
            op['responses']['200'] = {**response, 'description': '幂等复用已有任务，读取实际任务状态。'}
        for name in re.findall(r'\{(\w+)\}', path):
            op['parameters'].append({'name': name, 'in': 'path', 'required': True,
                                     'schema': {'type': 'string', 'format': 'uuid'}})
        if body:
            op['requestBody'] = {'required': True, 'content': {'application/json': {'schema': body}}}
        paths.setdefault(path, {})[method] = op
        return op

    operation('/api/ai/', 'get', '服务能力与启用状态', '接入', '任一已登记能力')
    operation('/api/ai/scenarios/', 'get', '查询场景与输出字段', '分析任务', '任一已登记能力',
              {'type': 'array', 'items': {'type': 'object'}}, parameters=[{
                  'name': 'include_backend_only', 'in': 'query', 'schema': {'type': 'boolean'}}])
    create = operation('/api/ai/tasks/', 'post', '提交分析任务', '分析任务', 'analysis', ref('Task'), ref('TaskCreate'), '202',
                      '保存 data.id，按该 ID 查询。幂等键在租户、用户、场景内唯一。相同键不同有效输入返回 409；复用时仍会收集文件输入。')
    upload = {**schemas['TaskCreate'], 'properties': {**schemas['TaskCreate']['properties'],
               'files': {'type': 'array', 'maxItems': 5, 'items': {'type': 'string', 'format': 'binary'}}}}
    create['requestBody']['content']['multipart/form-data'] = {'schema': upload}
    create['requestBody']['content']['application/json']['example'] = {
        'scenario': 'contract_autofill', 'idempotency_key': 'contract-001', 'attachment_paths': ['contracts/example.pdf']}
    listing = wrap({'type': 'array', 'items': ref('Task')})
    listing['properties']['total_count'] = {'type': 'integer'}
    page = [{'name': 'page', 'in': 'query', 'schema': {'type': 'integer', 'minimum': 1, 'default': 1}},
            {'name': 'size', 'in': 'query', 'schema': {'type': 'integer', 'minimum': 1, 'maximum': 100, 'default': 20}}]
    op = operation('/api/ai/tasks/', 'get', '分页查询当前用户任务', '分析任务', 'analysis', parameters=page)
    op['responses']['200']['content']['application/json']['schema'] = listing
    operation('/api/ai/tasks/{task_id}/', 'get', '查询任务状态与结果', '分析任务', 'analysis', ref('Task'),
              description='pending/running/cancelling 继续查询；succeeded/failed/cancelled/timed_out 为终态。HTTP 200 不代表任务成功。')
    deleted = {'type': 'object', 'properties': {'deleted': {'type': 'boolean'}}}
    operation('/api/ai/tasks/{task_id}/', 'delete', '删除终态任务', '分析任务', 'analysis', deleted,
              description='不删除原业务附件。活动任务或已有业务确认/执行记录的任务返回 409。')
    for path, title, body in (
        ('confirm', '提交用户确认的业务字段', ref('ScenarioConfirmation')),
        ('execution', '执行已确认的业务新增', {'type': 'object', 'required': ['business_token'],
             'additionalProperties': False, 'properties': {'business_token': business_token}}),
    ):
        op = operation('/api/ai/tasks/{task_id}/' + path + '/', 'post', title, '业务场景',
            'analysis + scenarios:execute（需管理员显式授予）', ref('ScenarioExecution'), body,
            description='仅当前外部用户自己的业务场景任务。confirm 默认立即执行；execute=false 先保存确认结果。'
            '相同任务、相同确认字段幂等复用，不同字段返回 409。confirmed 表示尚未新增；succeeded 才表示已获取新增记录 ID。'
            'executing/unknown 禁止重复新增；unknown 请先核实原系统结果。HTTP 200/result=1 只表示请求处理完成。')
        op['responses']['202'] = {**op['responses']['200'], 'description': '业务执行尚在进行，请读取执行状态。'}
    operation('/api/ai/tasks/{task_id}/execution/', 'get', '查询业务确认及执行状态', '业务场景', 'analysis',
              ref('ScenarioExecution'), description='提取成功与业务新增成功是两个状态；尚未确认时返回 awaiting_confirmation。')
    operation('/api/ai/tasks/{task_id}/cancel/', 'post', '请求取消任务', '分析任务', 'analysis', ref('Task'))
    operation('/api/ai/tasks/{task_id}/retry/', 'post', '创建人工重试任务', '分析任务', 'analysis', ref('Task'),
              {'type': 'object', 'required': ['idempotency_key'], 'properties': {
                  'idempotency_key': {'type': 'string', 'maxLength': 100}}}, '202',
              '仅失败、超时或取消任务可重试，使用新的幂等键；复用输入快照，可能再次计费。')
    operation('/api/ai/contracts/fields/', 'get', '合同字段定义', '分析任务', 'analysis')
    usage_params = [{'name': key, 'in': 'query', 'schema': field_schema(TaskCreateSerializer().fields[key])}
                    for key in ('date_from', 'date_to', 'configuration_id', 'scenario')]
    operation('/api/ai/usage/', 'get', '查询用量', '分析任务', 'analysis', parameters=usage_params)
    operation('/api/ai/agent/options/', 'get', '助手模型与附件限制', '助手会话', 'agent')
    operation('/api/ai/agent/conversations/', 'get', '最近 50 个会话', '助手会话', 'agent', {'type': 'array', 'items': {'type': 'object'}})
    operation('/api/ai/agent/conversations/', 'post', '创建会话', '助手会话', 'agent', ref('Conversation'), body=ref('ConversationCreate'), status='201')
    operation('/api/ai/agent/conversations/{conversation_id}/', 'get', '读取会话历史', '助手会话', 'agent', ref('Conversation'))
    operation('/api/ai/agent/conversations/{conversation_id}/', 'delete', '删除空闲会话', '助手会话', 'agent', deleted)
    message = operation('/api/ai/agent/conversations/{conversation_id}/messages/', 'post', '发送消息并继续对话', '助手会话', 'agent', ref('Conversation'), body=ref('MessageCreate'),
                        description='同步返回会话；正文 request_id 为发送去重 UUID。同一会话连续发送，最多 60 条消息。不支持 attachment_paths。')
    json_message = {**schemas['MessageCreate'], 'properties': {key: value for key, value in schemas['MessageCreate']['properties'].items() if key != 'files'}}
    message['requestBody']['content'] = {'application/json': {'schema': json_message},
                                        'multipart/form-data': {'schema': ref('MessageCreate')}}
    operation('/api/ai/knowledge/options/', 'get', '知识服务选项', '知识检索', 'knowledge')
    operation('/api/ai/knowledge/query/', 'post', '检索已发布且有权访问的片段', '知识检索', 'knowledge',
              {'type': 'object', 'properties': {'sources': {'type': 'array', 'items': ref('KnowledgeSource')}}}, ref('KnowledgeQuery'),
              description='返回片段，不生成自然语言答案；需要综合回答时使用助手。片段 id 用于查询详情及下载。')
    operation('/api/ai/knowledge/sources/{chunk_id}/', 'get', '读取知识引用详情', '知识检索', 'knowledge', ref('KnowledgeSource'))
    download = operation('/api/ai/knowledge/sources/{chunk_id}/download/', 'get', '下载引用源文件', '知识检索', 'knowledge')
    download['responses']['200']['content'] = {'application/octet-stream': {'schema': {'type': 'string', 'format': 'binary'}}}
    paths['/api/integration/token/'] = {'post': {
        'operationId': 'integration_token', 'tags': ['接入'], 'summary': '获取系统令牌（15 分钟）',
        'description': 'Basic 使用 client_id:client_secret。仅接受 grant_type，不接受 scope；凭证保存在可信后端。失败保留认证协议格式。',
        'security': [{'ClientBasic': []}], 'parameters': [trace],
        'requestBody': {'required': True, 'content': {'application/x-www-form-urlencoded': {'schema': {
            'type': 'object', 'required': ['grant_type'], 'additionalProperties': False,
            'properties': {'grant_type': {'type': 'string', 'enum': ['client_credentials']}}}}}},
        'responses': {'200': {'description': '缓存并复用 access_token，到期重新获取；无 refresh token。', 'headers': response_headers,
            'content': {'application/json': {'schema': {'type': 'object', 'properties': {
                'access_token': {'type': 'string'}, 'token_type': {'type': 'string'},
                'expires_in': {'type': 'integer'}, 'scope': {'type': 'string'}}}}}},
            **{str(code): {'description': '认证协议错误或入口保护拒绝；响应头仍带 X-Request-ID。'} for code in (400, 401, 413, 415, 429, 503)}}}}
    return {'openapi': '3.0.3', 'info': {'title': 'NEOPM AI · 对外业务接口', 'version': '1.0.0',
             'description': '系统凭证只开放已登记业务能力。普通接入无需 AI 内部租户 ID。统一错误带 request_id；令牌端点保留认证协议格式。'},
            'servers': [{'url': '/'}], 'tags': [{'name': name} for name in ('接入', '分析任务', '业务场景', '助手会话', '知识检索')],
            'paths': paths, 'components': {'schemas': schemas, 'securitySchemes': {
                'ClientBasic': {'type': 'http', 'scheme': 'basic'}, 'SystemBearer': {'type': 'http', 'scheme': 'bearer', 'bearerFormat': 'JWT'}},
                'responses': {'Error': {'description': '统一错误；code 是业务错误标识，details 为字段错误。',
                    'headers': {**response_headers, 'Retry-After': {'description': '限流时等待秒数（若提供）。', 'schema': {'type': 'string'}}},
                    'content': {'application/json': {'schema': ref('Error'), 'example': {
                        'result': '0', 'code': 'invalid_parameter', 'message': '请求参数不正确。', 'data': None,
                        'request_id': '7e04b068-4944-42c7-b684-738296ef8570', 'details': {'scenario': ['该字段是必填项。']}}}}}}}}


@require_GET
def schema_view(request):
    response = JsonResponse(schema_document(), json_dumps_params={'ensure_ascii': False})
    response['Cache-Control'] = 'no-store'
    return response


@require_GET
def docs_view(request):
    spec = schema_document()

    def expand(value, depth=0):
        if depth > 8:
            return value
        if isinstance(value, list):
            return [expand(item, depth + 1) for item in value]
        if isinstance(value, dict):
            if '$ref' in value:
                target = spec
                for part in value['$ref'].split('/')[1:]:
                    target = target[part]
                return expand(target, depth + 1)
            return {key: expand(item, depth + 1) for key, item in value.items()}
        return value

    def block(title, value):
        return f'<h3>{escape(title)}</h3><pre>{escape(json.dumps(expand(value), ensure_ascii=False, indent=2))}</pre>'

    groups, links, count = [], [], 0
    for index, tag in enumerate(spec['tags']):
        operations = []
        for path, methods in spec['paths'].items():
            for method, operation in methods.items():
                if tag['name'] not in operation['tags']:
                    continue
                search = ' '.join([path, operation['summary'], operation.get('description', ''),
                                   json.dumps(operation.get('requestBody', {}), ensure_ascii=False)]).lower()
                parts = [f'<details data-search="{escape(search, quote=True)}"><summary>'
                         f'<span class="method {escape(method)}">{escape(method.upper())}</span>'
                         f'<code>{escape(path)}</code><span class="title">{escape(operation["summary"])}</span></summary>',
                         f'<p>{escape(operation.get("description", ""))}</p>']
                if operation.get('parameters'):
                    parts.append('<div class="scroll"><table><thead><tr><th>参数</th><th>位置 / 必填</th><th>类型</th><th>说明</th></tr></thead><tbody>')
                    for parameter in operation['parameters']:
                        values = [parameter['name'], parameter['in'] + ' / ' + ('是' if parameter.get('required') else '否'),
                                  parameter.get('schema', {}).get('type', ''), parameter.get('description', '')]
                        parts.append('<tr>' + ''.join(f'<td>{escape(value)}</td>' for value in values) + '</tr>')
                    parts.append('</tbody></table></div>')
                for media_type, body in operation.get('requestBody', {}).get('content', {}).items():
                    parts.append(block('请求 · ' + media_type, body['schema']))
                    if 'example' in body:
                        parts.append(block('请求示例', body['example']))
                for code, response_ref in operation['responses'].items():
                    response = response_ref
                    if '$ref' in response:
                        response = spec['components']['responses'][response['$ref'].split('/')[-1]]
                    parts.append(f'<details><summary>{escape(code + " · " + response["description"])}</summary>')
                    for media_type, body in response.get('content', {}).items():
                        parts.append(block(media_type, body['schema']))
                    parts.append('</details>')
                parts.append('</details>')
                operations.append(''.join(parts))
        if operations:
            group_id = f'group-{index}'
            name = escape(tag['name'])
            groups.append(f'<section id="{group_id}"><h2>{name}</h2>{"".join(operations)}</section>')
            links.append(f'<a href="#{group_id}" data-name="{name}">{name} · {len(operations)}</a>')
            count += len(operations)
    html = Path(__file__).with_name('api_docs.html').read_text(encoding='utf-8')
    html = html.replace('<!-- API_NAV -->', ''.join(links)).replace(
        '<!-- API_ENDPOINTS -->', ''.join(groups)).replace('<!-- API_COUNT -->', str(count))
    response = HttpResponse(html)
    response['Cache-Control'] = 'no-store'
    response['Content-Security-Policy'] = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'"
    return response

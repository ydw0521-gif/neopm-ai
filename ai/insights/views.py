from types import SimpleNamespace
from django.db import transaction, IntegrityError
from django.db.models.deletion import ProtectedError
from django.utils import timezone
from rest_framework import serializers
from ai.strict_serializers import StrictSerializer
from ai.views import AIView,response
from ai.system_access import check_identity
from ai.errors import AIError
from ai.security import encrypt
from ai.models import ModelConfiguration, KnowledgeBase
from ai.services import default_configuration_id
from ai.knowledge.services import get_base
from ai.knowledge.access import allowed_bases
from .models import DataSource,DataConversation
from . import database,services


class ConnectionInput(StrictSerializer):
    name=serializers.CharField(max_length=100)
    host=serializers.RegexField(r'^[a-zA-Z0-9_.:\-]+$',max_length=253)
    port=serializers.IntegerField(min_value=1,max_value=65535,default=5432)
    database=serializers.CharField(max_length=128)
    username=serializers.CharField(max_length=128)
    password=serializers.CharField(max_length=1000,allow_blank=True,required=False,trim_whitespace=False)
    schema=serializers.CharField(max_length=128,default='public')
    sslmode=serializers.ChoiceField(choices=['disable','prefer','require','verify-ca','verify-full'],default='prefer')
    description=serializers.CharField(max_length=3000,allow_blank=True,default='')
    is_enabled=serializers.BooleanField(default=True)
    knowledge_base_id=serializers.UUIDField(required=False,allow_null=True)
    revision=serializers.IntegerField(min_value=1,required=False)
    source_id=serializers.IntegerField(min_value=1,required=False)


def connection_input(request,tenant_id,source=None):
    serializer=ConnectionInput(data=request.data);serializer.is_valid(raise_exception=True)
    values=dict(serializer.validated_data)
    if values.get('knowledge_base_id'):
        get_base(request.user,tenant_id,values['knowledge_base_id'],manage=False)
    if source is None and not values.get('password'):
        raise AIError('password_required','请输入数据库密码。')
    return values


def source_data(source,detail=False):
    result={'id':source.pk,'name':source.name,'schema':source.schema,'description':source.description,
        'is_enabled':source.is_enabled,'revision':source.revision,'synced_at':source.synced_at,
        'table_count':sum(t.get('enabled',True) for t in source.metadata)}
    if detail:
        result.update(host=source.host,port=source.port,database=source.database,username=source.username,
            sslmode=source.sslmode,knowledge_base_id=source.knowledge_base_id,metadata=source.metadata,has_password=bool(source.encrypted_password))
    return result


class InsightView(AIView):
    def initial(self,request,*args,**kwargs):
        super().initial(request,*args,**kwargs)
        check_identity(request.user,'agent')


class OptionsView(InsightView):
    def get(self,request):
        models=ModelConfiguration.objects.filter(tenant_id=self.tenant_id,is_enabled=True,protocol='chat_completions').exclude(encrypted_api_key='')
        default=default_configuration_id(self.tenant_id)
        if default:models=models.filter(pk=default)
        return response({'models':list(models.values('id','name')),'default_model_id':default,
            'knowledge_bases':list(allowed_bases(
                request.user,self.tenant_id,KnowledgeBase.objects.filter(tenant_id=self.tenant_id,is_enabled=True)).values('id','name'))})


class ProbeView(InsightView):
    def post(self,request):
        self.admin()
        source=services.source_for(self.tenant_id,request.data['source_id']) if request.data.get('source_id') else None
        values=connection_input(request,self.tenant_id,source)
        temp=SimpleNamespace(**{k:values[k] for k in ['host','port','database','username','schema','sslmode']},encrypted_password=source.encrypted_password if source else '')
        return response({'schemas':database.schemas(temp,values.get('password') or None)})


class SourcesView(InsightView):
    def get(self,request):
        return response([source_data(item) for item in DataSource.objects.filter(tenant_id=self.tenant_id).order_by('id')])

    def post(self,request):
        self.admin();values=connection_input(request,self.tenant_id)
        password=values.pop('password');values.pop('revision',None);values.pop('source_id',None)
        try:
            item=DataSource.objects.create(tenant_id=self.tenant_id,encrypted_password=encrypt(password),**values)
        except IntegrityError:
            raise AIError('source_name_exists','数据源名称已存在。',409) from None
        return response(source_data(item,True),201)


class SourceView(InsightView):
    def get(self,request,pk):
        self.admin();return response(source_data(services.source_for(self.tenant_id,pk),True))

    def put(self,request,pk):
        self.admin();item=services.source_for(self.tenant_id,pk)
        values=connection_input(request,self.tenant_id,item)
        revision=values.pop('revision',None);password=values.pop('password','');values.pop('source_id',None)
        try:
            with transaction.atomic():
                item=DataSource.objects.select_for_update().get(pk=item.pk,tenant_id=self.tenant_id)
                if revision!=item.revision:raise AIError('source_changed','配置已更新，请重新打开后编辑。',409)
                changed=any(getattr(item,k)!=values[k] for k in ['host','port','database','username','schema','sslmode']) or bool(password)
                for key,value in values.items():setattr(item,key,value)
                if password:item.encrypted_password=encrypt(password)
                if changed:item.metadata=[];item.synced_at=None
                item.revision+=1;item.save()
        except IntegrityError:
            raise AIError('source_name_exists','数据源名称已存在。',409) from None
        return response(source_data(item,True))

    def delete(self,request,pk):
        self.admin();item=services.source_for(self.tenant_id,pk)
        try:item.delete()
        except ProtectedError:raise AIError('source_in_use','数据源已有问数记录，请改为停用。',409) from None
        return response()


class TableCatalogView(InsightView):
    def get(self,request,pk):
        self.admin();item=services.source_for(self.tenant_id,pk)
        return response({'revision':item.revision,'tables':database.table_catalog(item)})


class SyncInput(StrictSerializer):
    revision=serializers.IntegerField(min_value=1,required=False)
    tables=serializers.ListField(child=serializers.CharField(max_length=128,trim_whitespace=False),
        allow_empty=False,required=False)

    def validate_tables(self,value):
        if len(set(value))!=len(value):raise serializers.ValidationError('不能重复选择表。')
        return value


class SyncView(InsightView):
    def post(self,request,pk):
        self.admin();item=services.source_for(self.tenant_id,pk)
        serializer=SyncInput(data=request.data);serializer.is_valid(raise_exception=True)
        values=serializer.validated_data
        if values.get('revision',item.revision)!=item.revision:
            raise AIError('source_changed','配置已更新，请重新打开表列表。',409)
        tables=database.metadata(item,values['tables']) if 'tables' in values else database.metadata(item)
        updated=DataSource.objects.filter(pk=item.pk,tenant_id=self.tenant_id,revision=item.revision).update(
            metadata=tables,synced_at=timezone.now(),revision=item.revision+1)
        if not updated:raise AIError('source_changed','同步期间配置已更新，请重试。',409)
        return response(source_data(services.source_for(self.tenant_id,pk),True))


class ColumnNote(StrictSerializer):
    name=serializers.CharField(max_length=128)
    description=serializers.CharField(max_length=500,allow_blank=True)


class TableNote(StrictSerializer):
    name=serializers.CharField(max_length=128)
    description=serializers.CharField(max_length=1000,allow_blank=True)
    enabled=serializers.BooleanField()
    columns=ColumnNote(many=True)


class MetadataInput(StrictSerializer):
    revision=serializers.IntegerField(min_value=1)
    tables=TableNote(many=True)


class MetadataView(InsightView):
    def put(self,request,pk):
        self.admin();serializer=MetadataInput(data=request.data);serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            item=DataSource.objects.select_for_update().filter(pk=pk,tenant_id=self.tenant_id).first()
            if item is None:raise AIError('data_source_missing','数据源不存在。',404)
            values=serializer.validated_data
            if item.revision!=values['revision']:raise AIError('source_changed','配置已更新，请刷新后再保存。',409)
            originals={t['name']:t for t in item.metadata};seen=set()
            for table in values['tables']:
                name=table['name']
                if name not in originals or name in seen:raise AIError('invalid_metadata','表结构已变化，请重新同步。')
                seen.add(name);target=originals[name];target.update(description=table['description'],enabled=table['enabled'])
                columns={c['name']:c for c in target['columns']};column_seen=set()
                for column in table['columns']:
                    if column['name'] not in columns or column['name'] in column_seen:raise AIError('invalid_metadata','字段结构已变化，请重新同步。')
                    column_seen.add(column['name']);columns[column['name']]['description']=column['description']
            item.revision+=1;item.save(update_fields=['metadata','revision','updated_at'])
        return response(source_data(item,True))


class ConversationInput(StrictSerializer):
    source_id=serializers.IntegerField(min_value=1)
    configuration_id=serializers.IntegerField(min_value=1,required=False)


class ConversationsView(InsightView):
    def get(self,request):
        items=DataConversation.objects.filter(tenant_id=self.tenant_id,owner_id=request.user.pk)[:50]
        return response([{'id':str(x.pk),'title':x.title,'source_id':x.source_id,'updated_at':x.updated_at} for x in items])

    def post(self,request):
        serializer=ConversationInput(data=request.data);serializer.is_valid(raise_exception=True)
        source=services.source_for(self.tenant_id,serializer.validated_data['source_id'],True)
        if not source.metadata:raise AIError('metadata_required','请管理员先同步表结构。',409)
        selected=services.configuration(request.user,self.tenant_id,serializer.validated_data.get('configuration_id'))
        item=DataConversation.objects.create(tenant_id=self.tenant_id,owner_id=request.user.pk,source=source,configuration=selected)
        return response(services.present(item,request.user,self.tenant_id),201)


class ConversationView(InsightView):
    def get(self,request,pk):
        return response(services.present(services.conversation_for(request.user,self.tenant_id,pk),request.user,self.tenant_id))


class QuestionInput(StrictSerializer):
    question=serializers.CharField(max_length=2000)
    request_id=serializers.UUIDField()
    configuration_id=serializers.IntegerField(min_value=1,required=False)


class QuestionsView(InsightView):
    def post(self,request,pk):
        serializer=QuestionInput(data=request.data);serializer.is_valid(raise_exception=True)
        item=services.conversation_for(request.user,self.tenant_id,pk)
        return response(services.ask(request.user,self.tenant_id,item,**serializer.validated_data))


class SQLInput(StrictSerializer):
    sql=serializers.CharField(max_length=20000,trim_whitespace=True)
    max_rows=serializers.IntegerField(min_value=1,max_value=10000,default=200)
    max_columns=serializers.IntegerField(min_value=1,max_value=1000,default=60)
    timeout_seconds=serializers.IntegerField(min_value=1,max_value=300,default=10)


class SQLView(InsightView):
    """Manual queries use the same tenant scope, AST policy and read-only connection as AI queries."""
    def get(self,request,pk):
        source=services.source_for(self.tenant_id,pk,enabled=True)
        limits={name:{'default':field.default,'min':field.min_value,'max':field.max_value}
                for name,field in SQLInput().fields.items() if name != 'sql'}
        return response({'schema':source.schema,'query_limits':limits,'tables':[
            {'name':t['name'],'description':t.get('description',''),'columns':t.get('columns',[])}
            for t in source.metadata if t.get('enabled',True)]})

    def post(self,request,pk):
        import time
        from .sql import validate
        values=SQLInput(data=request.data);values.is_valid(raise_exception=True)
        source=services.source_for(self.tenant_id,pk,enabled=True)
        options={name:values.validated_data[name] for name in ('max_rows','max_columns','timeout_seconds')}
        statement,tables=validate(values.validated_data['sql'],source,maximum=options['max_rows'])
        started=time.monotonic()
        payload=database.execute(source,statement,maximum=options['max_rows'],
                                 max_columns=options['max_columns'],timeout_seconds=options['timeout_seconds'])
        payload.update(sql=statement,tables=tables,chart='table',title='SQL 查询结果',
            query_limits=options,
            duration_ms=round((time.monotonic()-started)*1000))
        return response(payload)

"""Personal dashboards reuse validated queries; refresh never invokes a model."""
import json
import time
import uuid
from datetime import timedelta
from django.db import transaction
from django.db.models import F,Max
from django.utils import timezone
from rest_framework import serializers
from ai.errors import AIError
from ai.identity import tenant_for
from ai.security import encrypt,decrypt
from ai.strict_serializers import StrictSerializer
from ai.views import response
from ai.knowledge import services as knowledge
from .views import InsightView
from .models import DataDashboard,DataDashboardCard,DataQuestion,DataSource
from .services import question_data,source_for
from .sql import validate
from . import database


def board_for(user,tenant_id,pk,lock=False):
    query=DataDashboard.objects.select_for_update() if lock else DataDashboard.objects
    item=query.filter(pk=pk,tenant_id=tenant_id,owner_id=user.pk).first()
    if item is None:raise AIError('dashboard_missing','仪表盘不存在。',404)
    return item


def card_for(user,tenant_id,pk):
    item=DataDashboardCard.objects.select_related('dashboard','source').filter(
        pk=pk,tenant_id=tenant_id,dashboard__tenant_id=tenant_id,dashboard__owner_id=user.pk).first()
    if item is None:raise AIError('dashboard_card_missing','卡片不存在。',404)
    return item


def card_data(item,user,tenant_id):
    source=item.source
    data={'id':str(item.pk),'dashboard_id':str(item.dashboard_id),'title':item.title,'source_name':source.name,
        'tab_id':item.tab_id,'width':item.width,'position':item.position,'revision':item.revision,'presentation':item.presentation,
        'refreshed_at':item.refreshed_at,'error_message':item.error_message,
        'refreshing':bool(item.busy_until and item.busy_until>timezone.now())}
    if not source.is_enabled or source.revision!=item.source_revision:
        data['unavailable']='数据源已停用或配置已变化，请重新问数并保存卡片。'
    elif item.encrypted_result:
        result=json.loads(decrypt(item.encrypted_result))
        if not knowledge.history_allowed(user,tenant_id,{'knowledge_sources':[s['id'] for s in result.get('sources',[])]}):
            data['unavailable']='关联知识资料已更新或停用，请重新问数并保存卡片。'
        else:
            result.update(title=item.title,presentation=item.presentation,chart=item.presentation.get('kind','table'))
            data['result']=result
    return data


def board_data(item):
    return {'id':str(item.pk),'name':item.name,'description':item.description,'tabs':item.tabs,'revision':item.revision,'updated_at':item.updated_at}


class TabInput(StrictSerializer):
    id=serializers.UUIDField()
    name=serializers.CharField(max_length=60)
    width=serializers.IntegerField(min_value=4,max_value=12,required=False)
    height=serializers.IntegerField(min_value=320,max_value=1400,required=False)


def valid_tab(board,tab_id):
    if tab_id and tab_id not in {t['id'] for t in board.tabs}:
        raise AIError('dashboard_tab_missing','Tab 已删除或不属于此仪表盘，请刷新后重试。',409)
    return tab_id


class BoardInput(StrictSerializer):
    tabs=TabInput(many=True,required=False)

    def validate_tabs(self,value):
        if len(value)>12:raise serializers.ValidationError('每个仪表盘最多添加12个 Tab。')
        ids=[str(t['id']) for t in value]
        if len(set(ids))!=len(ids):raise serializers.ValidationError('Tab 编号不能重复。')
        return [{**t,'id':str(t['id'])} for t in value]

    name=serializers.CharField(max_length=100)
    description=serializers.CharField(max_length=1000,allow_blank=True,default='')
    revision=serializers.IntegerField(min_value=1,required=False)


class BoardsView(InsightView):
    def get(self,request):
        return response([board_data(b) for b in DataDashboard.objects.filter(tenant_id=self.tenant_id,owner_id=request.user.pk).order_by('-updated_at')[:100]])

    def post(self,request):
        form=BoardInput(data=request.data);form.is_valid(raise_exception=True)
        values=dict(form.validated_data);values.pop('revision',None)
        item=DataDashboard.objects.create(tenant_id=self.tenant_id,owner_id=request.user.pk,**values)
        return response(board_data(item),201)


class BoardView(InsightView):
    def get(self,request,pk):
        item=board_for(request.user,self.tenant_id,pk)
        return response({**board_data(item),'cards':[card_data(c,request.user,self.tenant_id) for c in item.cards.select_related('source').order_by('position','id')]})

    def put(self,request,pk):
        form=BoardInput(data=request.data);form.is_valid(raise_exception=True)
        with transaction.atomic():
            item=board_for(request.user,self.tenant_id,pk,True)
            values=form.validated_data
            if values.get('revision')!=item.revision:raise AIError('dashboard_changed','仪表盘已更新，请刷新后重试。',409)
            if 'tabs' in values:
                remaining={t['id'] for t in values['tabs']}
                # Deleting a tab preserves its charts in the main area.
                item.cards.exclude(tab_id='').exclude(tab_id__in=remaining).update(tab_id='',revision=F('revision')+1)
                previous={t['id']:t for t in item.tabs}
                item.tabs=[{**previous.get(t['id'],{}),**t} for t in values['tabs']]
            item.name=values['name'];item.description=values['description'];item.revision+=1;item.save()
        return response(board_data(item))

    def delete(self,request,pk):
        board_for(request.user,self.tenant_id,pk).delete()
        return response()


class BoardExportView(InsightView):
    """Portable query templates; never execute SQL or include cached business rows."""

    def get(self,request,pk):
        with transaction.atomic():
            board=board_for(request.user,self.tenant_id,pk,True)
            sources={};cards=[]
            for card in board.cards.select_related('source').order_by('position','id'):
                visible=card_data(card,request.user,self.tenant_id)
                result=visible.get('result')
                if card.source.tenant_id!=self.tenant_id or not result:
                    raise AIError('dashboard_export_unavailable',f'卡片“{card.title}”不可导出，请重新问数并保存后重试。',409)
                statement,tables=validate(decrypt(card.encrypted_sql),card.source)
                form=Presentation(data=card.presentation);form.is_valid(raise_exception=True)
                presentation=dict(form.validated_data)
                columns=result.get('columns',[])
                if not isinstance(columns,list) or not columns or not all(isinstance(c,str) for c in columns) or max(presentation['x'],presentation['y'])>=len(columns):
                    raise AIError('dashboard_export_unavailable',f'卡片“{card.title}”字段配置已失效，请重新保存。',409)
                valid_tab(board,card.tab_id)
                if card.source_id not in sources:
                    sources[card.source_id]={'key':f'source_{len(sources)+1}','name':card.source.name,
                        'dialect':'postgresql','schema':card.source.schema}
                cards.append({'id':str(card.pk),'title':card.title,'tab_id':card.tab_id,
                    'width':card.width,'position':card.position,'source_key':sources[card.source_id]['key'],
                    'presentation':presentation,'query':{'sql':statement,'columns':columns,'tables':tables,
                        'max_rows':200,'timeout_seconds':10}})
            package={'format':'neopm.dashboard','version':1,'exported_at':timezone.now().isoformat(),
                'dashboard':{'name':board.name,'description':board.description,'grid_columns':12,
                    'tabs':[{'id':t['id'],'name':t['name'],'width':t.get('width',12),'height':t.get('height',620)} for t in board.tabs],
                    'cards':cards},'data_sources':list(sources.values())}
        result=response(package)
        result['Cache-Control']='no-store'
        return result


class Presentation(StrictSerializer):
    kind=serializers.ChoiceField(choices=['line','bar','pie','horizontal','table'])
    x=serializers.IntegerField(min_value=0,max_value=59)
    y=serializers.IntegerField(min_value=0,max_value=59)


class SaveInput(StrictSerializer):
    tab_id=serializers.CharField(max_length=36,allow_blank=True,default='')
    question_id=serializers.IntegerField(min_value=1)
    request_id=serializers.UUIDField()
    title=serializers.CharField(max_length=120)
    presentation=Presentation()


class CardsView(InsightView):
    def post(self,request,pk):
        form=SaveInput(data=request.data);form.is_valid(raise_exception=True);values=form.validated_data
        with transaction.atomic():
            board=board_for(request.user,self.tenant_id,pk,True)
            valid_tab(board,values['tab_id'])
            question=DataQuestion.objects.select_related('conversation__source').filter(pk=values['question_id'],tenant_id=self.tenant_id,
                conversation__owner_id=request.user.pk,conversation__tenant_id=self.tenant_id,status='succeeded').first()
            if question is None:raise AIError('query_result_missing','问数结果不存在或无权使用。',404)
            existing=board.cards.filter(request_id=values['request_id']).first()
            if existing:
                if existing.origin_question_id!=question.pk or existing.title!=values['title'] or existing.presentation!=values['presentation'] or existing.tab_id!=values['tab_id']:
                    raise AIError('request_conflict','同一保存编号不能用于不同卡片。',409)
                return response(card_data(existing,request.user,self.tenant_id))
            if board.cards.count()>=20:raise AIError('dashboard_capacity','每个仪表盘最多保存20张卡片。')
            source=question.conversation.source
            payload=question_data(question,source,request.user,self.tenant_id).get('result')
            if not payload or not payload.get('sql') or 'clarification' in payload:
                raise AIError('query_result_unavailable','结果已失效或尚未执行查询，请重新问数后保存。',409)
            presentation=dict(values['presentation'])
            if max(presentation['x'],presentation['y'])>=len(payload['columns']):raise AIError('chart_fields_changed','图表字段无效。')
            statement,_=validate(payload['sql'],source)
            payload={**payload,'sql':statement}
            position=(board.cards.aggregate(value=Max('position'))['value'] or 0)+1
            card=DataDashboardCard.objects.create(tenant_id=self.tenant_id,dashboard=board,source=source,
                origin_question=question,request_id=values['request_id'],source_revision=source.revision,
                title=values['title'],presentation=presentation,position=position,tab_id=values['tab_id'],
                encrypted_sql=encrypt(statement),encrypted_result=encrypt(json.dumps(payload,ensure_ascii=False)),refreshed_at=question.updated_at)
            board.updated_at=timezone.now();board.save(update_fields=['updated_at'])
        return response(card_data(card,request.user,self.tenant_id),201)


class CardInput(StrictSerializer):
    tab_id=serializers.CharField(max_length=36,allow_blank=True,required=False)
    title=serializers.CharField(max_length=120)
    width=serializers.ChoiceField(choices=[6,12])
    revision=serializers.IntegerField(min_value=1)


class CardView(InsightView):
    def put(self,request,pk):
        form=CardInput(data=request.data);form.is_valid(raise_exception=True)
        item=card_for(request.user,self.tenant_id,pk);values=form.validated_data
        with transaction.atomic():
            board=board_for(request.user,self.tenant_id,item.dashboard_id,True)
            updates={'title':values['title'],'width':values['width'],'revision':values['revision']+1}
            if 'tab_id' in values:updates['tab_id']=valid_tab(board,values['tab_id'])
            changed=DataDashboardCard.objects.filter(pk=item.pk,revision=values['revision']).update(**updates)
            if not changed:raise AIError('card_changed','卡片已更新，请刷新后重试。',409)
        item.refresh_from_db();return response(card_data(item,request.user,self.tenant_id))

    def delete(self,request,pk):
        card_for(request.user,self.tenant_id,pk).delete();return response()


class OrderInput(StrictSerializer):
    card_ids=serializers.ListField(child=serializers.UUIDField(),max_length=20,allow_empty=True)


class OrderView(InsightView):
    def put(self,request,pk):
        form=OrderInput(data=request.data);form.is_valid(raise_exception=True)
        with transaction.atomic():
            board=board_for(request.user,self.tenant_id,pk,True)
            ids=form.validated_data['card_ids'];actual=set(board.cards.values_list('id',flat=True))
            if len(ids)!=len(set(ids)) or set(ids)!=actual:raise AIError('dashboard_changed','卡片列表已变化，请刷新后重试。',409)
            for position,card_id in enumerate(ids):board.cards.filter(pk=card_id).update(position=position)
        return response()


class RefreshView(InsightView):
    def post(self,request,pk):
        item=card_for(request.user,self.tenant_id,pk)
        token=uuid.uuid4();now=timezone.now()
        with transaction.atomic():
            source=DataSource.objects.select_for_update().get(pk=item.source_id,tenant_id=self.tenant_id)
            item=DataDashboardCard.objects.select_for_update().get(pk=item.pk)
            if not source.is_enabled or source.revision!=item.source_revision:raise AIError('card_source_changed','数据源已停用或配置变化，请重新问数并保存卡片。',409)
            if item.busy_until and item.busy_until>now:raise AIError('card_busy','卡片正在刷新。',409)
            active=DataDashboardCard.objects.filter(source=source,busy_until__gt=now).count()+DataQuestion.objects.filter(conversation__source=source,status='running',deadline_at__gt=now).count()
            if active>=2:raise AIError('query_busy','数据源查询并发已达上限，请稍后刷新。',409)
            cached=json.loads(decrypt(item.encrypted_result))
            if not knowledge.history_allowed(request.user,self.tenant_id,{'knowledge_sources':[s['id'] for s in cached.get('sources',[])]}):
                raise AIError('card_knowledge_changed','知识资料已变化，请重新问数并保存卡片。',409)
            item.refresh_token=token;item.busy_until=now+timedelta(seconds=45);item.save(update_fields=['refresh_token','busy_until'])
        started=time.monotonic()
        try:
            statement,tables=validate(decrypt(item.encrypted_sql),source)
            result=database.execute(source,statement)
            request.user.refresh_from_db();tenant_for(request.user,str(self.tenant_id))
            current=source_for(self.tenant_id,source.pk,True)
            if current.revision!=item.source_revision:raise AIError('source_changed','刷新期间数据源发生变化，请重新确认卡片。',409)
            if not knowledge.history_allowed(request.user,self.tenant_id,{'knowledge_sources':[s['id'] for s in cached.get('sources',[])]}):
                raise AIError('card_knowledge_changed','知识资料已变化，请重新问数并保存卡片。',409)
            result.update(sql=statement,tables=tables,explanation=cached.get('explanation',''),sources=cached.get('sources',[]),duration_ms=int((time.monotonic()-started)*1000))
            updated=DataDashboardCard.objects.filter(pk=item.pk,refresh_token=token,revision=item.revision).update(
                encrypted_result=encrypt(json.dumps(result,ensure_ascii=False)),refreshed_at=timezone.now(),error_message='',refresh_token=None,busy_until=None)
            if not updated:raise AIError('card_changed','刷新期间卡片已更新或删除，请刷新仪表盘。',409)
        except Exception as error:
            message=error.message if isinstance(error,AIError) else '刷新失败，请稍后重试。'
            DataDashboardCard.objects.filter(pk=item.pk,refresh_token=token).update(error_message=message[:300],refresh_token=None,busy_until=None)
            if isinstance(error,AIError):raise
            raise AIError('dashboard_refresh_failed',message,502) from None
        return response(card_data(card_for(request.user,self.tenant_id,pk),request.user,self.tenant_id))

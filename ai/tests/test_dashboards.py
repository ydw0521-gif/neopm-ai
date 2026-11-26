import json
import uuid
from datetime import timedelta
from unittest.mock import patch
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken
from ai.tests.host.models import Tenant,User
from ai.models import DataSource,DataConversation,DataQuestion,DataDashboard,DataDashboardCard
from ai.security import encrypt,decrypt
from ai.errors import AIError


class DashboardTests(TestCase):
    def setUp(self):
        self.tenant=Tenant.objects.create(name='dashboards')
        self.user=User.objects.create_user(username='owner',tenant_id=self.tenant)
        self.other=User.objects.create_user(username='other',tenant_id=self.tenant)
        self.source=DataSource.objects.create(tenant_id=self.tenant.pk,name='business',host='db',database='db',username='reader',encrypted_password=encrypt('db-secret'),metadata=[{'name':'orders','enabled':True,'columns':[{'name':'category'},{'name':'amount'}]}])
        self.conversation=DataConversation.objects.create(tenant_id=self.tenant.pk,owner_id=self.user.pk,source=self.source)
        self.result={'sql':'SELECT category,amount FROM public.orders','columns':['category','amount'],'rows':[['A','1.25']],'row_count':1,'truncated':False,'chart':'bar','summary':'旧结果解读','explanation':'订单金额','sources':[]}
        self.question=DataQuestion.objects.create(tenant_id=self.tenant.pk,conversation=self.conversation,request_id=uuid.uuid4(),encrypted_question=encrypt('金额'),encrypted_result=encrypt(json.dumps(self.result)),source_revision=1,status='succeeded',deadline_at=timezone.now())
        self.board=DataDashboard.objects.create(tenant_id=self.tenant.pk,owner_id=self.user.pk,name='业务概览')
        self.client=APIClient();self.login(self.user);self.root='/api/ai/insights/'

    def login(self,user):self.client.credentials(HTTP_AUTHORIZATION='Bearer '+str(AccessToken.for_user(user)))

    def save(self,key=None):
        return self.client.post(self.root+f'dashboards/{self.board.pk}/cards/',{'question_id':self.question.pk,'request_id':str(key or uuid.uuid4()),'title':'订单金额','presentation':{'kind':'bar','x':0,'y':1}},format='json')

    def card(self):
        r=self.save();self.assertEqual(r.status_code,201,r.data);return r.data['data']['id']

    def refresh(self,card):return self.client.post(self.root+f'dashboard-cards/{card}/refresh/',{},format='json')

    def test_owner_and_tenant_boundaries(self):
        card=self.card();self.login(self.other)
        self.assertEqual(self.client.get(self.root+'dashboards/').data['data'],[])
        self.assertEqual(self.client.get(self.root+f'dashboards/{self.board.pk}/').status_code,404)
        self.assertEqual(self.save().status_code,404);self.assertEqual(self.refresh(card).status_code,404)
        self.assertEqual(self.client.delete(self.root+f'dashboard-cards/{card}/').status_code,404)

    def test_save_is_idempotent_and_encrypts_sql_and_results(self):
        key=uuid.uuid4();one=self.save(key);two=self.save(key)
        self.assertEqual(one.status_code,201,one.data);self.assertEqual(two.status_code,200)
        self.assertEqual(one.data['data']['id'],two.data['data']['id']);self.assertEqual(DataDashboardCard.objects.count(),1)
        card=DataDashboardCard.objects.get();self.assertNotIn('SELECT',card.encrypted_sql);self.assertNotIn('1.25',card.encrypted_result)
        self.assertEqual(decrypt(card.encrypted_sql),one.data['data']['result']['sql'])

    def test_invalid_question_or_changed_source_cannot_be_saved(self):
        self.conversation.owner_id=self.other.pk;self.conversation.save();self.assertEqual(self.save().status_code,404)
        self.conversation.owner_id=self.user.pk;self.conversation.save()
        self.source.revision=2;self.source.save();self.assertEqual(self.save().status_code,409)
        self.source.revision=1;self.source.save();self.question.encrypted_result=encrypt(json.dumps({'clarification':'补充时间'}));self.question.save()
        self.assertEqual(self.save().status_code,409)

    def test_refresh_executes_saved_sql_without_model_and_removes_stale_summary(self):
        card=self.card()
        with patch('ai.insights.dashboards.database.execute',return_value={'columns':['category','amount'],'rows':[['A','2.50']],'row_count':1,'truncated':False}) as execute,patch('ai.insights.services.invoke') as model:
            r=self.refresh(card);self.assertEqual(r.status_code,200,r.data);model.assert_not_called()
            self.assertIn('"public"."orders"',execute.call_args.args[1])
            self.assertEqual(r.data['data']['result']['rows'],[['A','2.50']]);self.assertNotIn('summary',r.data['data']['result'])
        item=DataDashboardCard.objects.get();self.assertIsNone(item.busy_until);self.assertIsNone(item.refresh_token)

    def test_disabled_or_changed_source_hides_cache_and_blocks_execution(self):
        card=self.card();self.source.is_enabled=False;self.source.save()
        data=self.client.get(self.root+f'dashboards/{self.board.pk}/').data['data']['cards'][0]
        self.assertNotIn('result',data);self.assertIn('unavailable',data)
        with patch('ai.insights.dashboards.database.execute') as execute:
            self.assertEqual(self.refresh(card).status_code,409);execute.assert_not_called()

    def test_refresh_failure_keeps_last_success_and_records_safe_error(self):
        card=self.card()
        with patch('ai.insights.dashboards.database.execute',side_effect=AIError('query_timeout','查询超时',504)):
            self.assertEqual(self.refresh(card).status_code,504)
        item=DataDashboardCard.objects.get();self.assertEqual(item.error_message,'查询超时');self.assertIsNone(item.busy_until)
        payload=self.client.get(self.root+f'dashboards/{self.board.pk}/').data['data']['cards'][0]
        self.assertEqual(payload['result']['rows'],[['A','1.25']])

    def test_saved_sql_is_revalidated_before_refresh(self):
        card=self.card();DataDashboardCard.objects.filter(pk=card).update(encrypted_sql=encrypt('DELETE FROM public.orders'))
        with patch('ai.insights.dashboards.database.execute') as execute:
            self.assertEqual(self.refresh(card).status_code,400);execute.assert_not_called()

    def test_order_width_and_revision_conflict(self):
        first=self.card();second=self.card()
        r=self.client.put(self.root+f'dashboards/{self.board.pk}/order/',{'card_ids':[second,first]},format='json');self.assertEqual(r.status_code,200)
        self.assertEqual(list(DataDashboardCard.objects.order_by('position').values_list('id',flat=True)),[uuid.UUID(second),uuid.UUID(first)])
        body={'title':'订单汇总','width':12,'revision':1}
        r=self.client.put(self.root+f'dashboard-cards/{first}/',body,format='json');self.assertEqual(r.status_code,200,r.data)
        self.assertEqual(r.data['data']['width'],12)
        self.assertEqual(self.client.put(self.root+f'dashboard-cards/{first}/',body,format='json').status_code,409)
        self.assertEqual(self.client.put(self.root+f'dashboards/{self.board.pk}/order/',{'card_ids':[first,first]},format='json').status_code,409)

    def test_deleting_dashboard_only_removes_cards_not_questions(self):
        self.card();self.assertEqual(self.client.delete(self.root+f'dashboards/{self.board.pk}/').status_code,200)
        self.assertEqual(DataDashboardCard.objects.count(),0);self.assertTrue(DataQuestion.objects.filter(pk=self.question.pk).exists())

    def test_source_concurrency_and_simultaneous_card_edits(self):
        card=self.card();other=self.card()
        DataDashboardCard.objects.update(busy_until=timezone.now()+timedelta(seconds=30))
        self.assertEqual(self.refresh(card).status_code,409)
        DataDashboardCard.objects.update(busy_until=None)
        def edit(*args,**kwargs):
            DataDashboardCard.objects.filter(pk=card).update(title='更新标题',revision=2)
            return {'columns':['amount'],'rows':[['9.00']],'row_count':1,'truncated':False}
        with patch('ai.insights.dashboards.database.execute',side_effect=edit):self.assertEqual(self.refresh(card).status_code,409)
        item=DataDashboardCard.objects.get(pk=card);self.assertEqual(item.title,'更新标题');self.assertIsNone(item.busy_until)
        self.assertIn('1.25',decrypt(item.encrypted_result))

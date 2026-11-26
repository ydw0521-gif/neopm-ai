import json
import uuid
from types import SimpleNamespace
from unittest.mock import patch,MagicMock
from django.test import TestCase,SimpleTestCase
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken
from ai.tests.host.models import Tenant,User
from ai.models import ModelConfiguration,DataSource,DataConversation,DataQuestion
from ai.security import encrypt,decrypt
from ai.insights.sql import validate
from ai.insights import database,services
from ai.errors import AIError

TABLES=[{'name':'orders','description':'订单','enabled':True,'relations':[],
         'columns':[{'name':'amount','type':'numeric','description':'金额'}]},
        {'name':'secrets','description':'凭据','enabled':False,'columns':[]}]


class SQLBoundaryTests(SimpleTestCase):
    def setUp(self):self.source=SimpleNamespace(schema='public',metadata=TABLES)

    def test_aggregates_cte_and_union_are_qualified_and_bounded(self):
        for text in ['SELECT SUM(amount) FROM orders',
                     'WITH x AS (SELECT amount FROM orders) SELECT SUM(amount) FROM x',
                     'SELECT amount FROM orders UNION ALL SELECT amount FROM orders']:
            sql,tables=validate(text,self.source)
            self.assertEqual(tables,['orders']);self.assertIn('"public"."orders"',sql);self.assertIn('LIMIT 201',sql)
        self.assertIn('LIMIT 3',validate('SELECT amount FROM orders LIMIT 3',self.source)[0])

    def test_rejects_nested_writes_catalogs_functions_and_disabled_tables(self):
        statements=[
            'DELETE FROM orders','SELECT 1; DELETE FROM orders',
            'WITH x AS (DELETE FROM orders RETURNING *) SELECT * FROM x',
            'SELECT * INTO copy FROM orders','SELECT * FROM orders FOR UPDATE',
            'SELECT * FROM pg_catalog.pg_authid','SELECT * FROM other.orders',
            'SELECT * FROM secrets','SELECT pg_sleep(10) FROM orders',
            "SELECT pg_read_file('/etc/passwd') FROM orders",
            "SELECT dblink('dbname=x','select 1') FROM orders",
            'SELECT public.sum(amount) FROM orders',
            "SELECT 'orders'::regclass FROM orders",
            'WITH RECURSIVE x AS (SELECT amount FROM orders) SELECT * FROM x',
            'SELECT * FROM generate_series(1,100000000)',
            'SELECT * FROM orders -- injected comment',
            'WITH orders AS (SELECT * FROM secrets) SELECT * FROM orders',
        ]
        for text in statements:
            with self.subTest(text=text),self.assertRaises(AIError):validate(text,self.source)

    def test_shadowing_cte_does_not_hide_physical_table(self):
        with self.assertRaises(AIError):
            validate('WITH secrets AS (SELECT * FROM orders) SELECT * FROM public.secrets',self.source)

    def test_connection_rolls_back_and_does_not_return_driver_error(self):
        import psycopg2
        s=SimpleNamespace(host='db',port=5432,database='app',username='reader',sslmode='prefer',schema='public',encrypted_password=encrypt('hidden'))
        with self.settings(AI_ENCRYPTION_KEY='YWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWE='),patch('ai.insights.database.psycopg2.connect',side_effect=psycopg2.OperationalError('password=hidden')):
            with self.assertRaises(AIError) as caught:
                with database.connect(s):pass
            self.assertNotIn('hidden',str(caught.exception))


class InsightAPITests(TestCase):
    def setUp(self):
        self.tenant=Tenant.objects.create(name='insights')
        self.user=User.objects.create_user(username='reader',tenant_id=self.tenant)
        self.admin=User.objects.create_user(username='admin',tenant_id=self.tenant,is_superuser=True)
        self.other=User.objects.create_user(username='other',tenant_id=self.tenant)
        self.source=DataSource.objects.create(tenant_id=self.tenant.pk,name='business',host='business-pg',database='business',username='reader',encrypted_password=encrypt('private-db-password'),metadata=TABLES)
        self.model=ModelConfiguration.objects.create(tenant_id=self.tenant.pk,name='text',model='model',base_url='https://models.example.com/v1',encrypted_api_key=encrypt('private-key'))
        self.client=APIClient();self.login(self.user)
        self.prefix='/api/ai/insights/'

    def login(self,user):self.client.credentials(HTTP_AUTHORIZATION='Bearer '+str(AccessToken.for_user(user)))

    def new(self):
        r=self.client.post(self.prefix+'conversations/',{'source_id':self.source.pk},format='json')
        self.assertEqual(r.status_code,201,r.data);return r.data['data']['id']

    def send(self,pk,question='订单总金额',key=None):
        return self.client.post(self.prefix+f'conversations/{pk}/questions/',{'question':question,'request_id':str(key or uuid.uuid4())},format='json')

    def test_connection_credentials_are_admin_only_and_never_returned(self):
        self.assertEqual(self.client.get(self.prefix+f'sources/{self.source.pk}/').status_code,403)
        self.login(self.admin)
        response=self.client.get(self.prefix+f'sources/{self.source.pk}/')
        self.assertEqual(response.status_code,200)
        self.assertNotIn('private-db-password',json.dumps(response.data))
        self.assertNotIn('encrypted_password',response.data['data'])
        foreign=Tenant.objects.create(name='other-tenant');self.source.tenant_id=foreign.pk;self.source.save()
        self.assertEqual(self.client.get(self.prefix+f'sources/{self.source.pk}/').status_code,404)

    def test_full_question_flow_encrypts_history_and_idempotency(self):
        cid=self.new();key=uuid.uuid4()
        result={'columns':['total'],'rows':[['9007199254740993.01']],'row_count':1,'truncated':False}
        with patch('ai.insights.services.invoke',side_effect=[json.dumps({'sql':'SELECT SUM(amount) AS total FROM orders','explanation':'累计订单金额','chart':'bar'}),json.dumps({'answer':'订单总金额为9007199254740993.01。'})]) as model,patch('ai.insights.database.execute',return_value=result) as query:
            first=self.send(cid,key=key);second=self.send(cid,key=key)
            self.assertEqual(first.data['data']['status'],'succeeded',first.data)
            self.assertEqual(first.data['data']['result']['rows'],result['rows'])
            self.assertEqual(second.data['data']['id'],first.data['data']['id'])
            self.assertEqual(model.call_count,2);self.assertEqual(query.call_count,1)
            self.assertNotIn('private-db-password',json.dumps(model.call_args.args))
            self.assertEqual(self.send(cid,'different',key).status_code,409)
        row=DataQuestion.objects.get();self.assertNotIn('订单',row.encrypted_question);self.assertNotIn('9007199254740993',row.encrypted_result)

    def test_clarification_does_not_execute_and_followup_receives_history(self):
        cid=self.new()
        with patch('ai.insights.services.invoke',return_value=json.dumps({'clarification':'请问统计哪个时间段？'})),patch('ai.insights.database.execute') as execute:
            self.assertIn('clarification',self.send(cid).data['data']['result']);execute.assert_not_called()
        with patch('ai.insights.services.invoke',return_value=json.dumps({'clarification':'还需要确认金额单位。'})) as model:
            self.send(cid,'今年')
            context=json.loads(model.call_args.args[3][1]['content'])
            self.assertEqual(context['history'][0]['clarification'],'请问统计哪个时间段？')

    def test_other_owner_cannot_open_or_send_and_tenant_header_rejected(self):
        cid=self.new();self.login(self.other)
        self.assertEqual(self.client.get(self.prefix+f'conversations/{cid}/').status_code,404)
        self.assertEqual(self.send(cid).status_code,404)
        self.assertEqual(self.client.get(self.prefix+'sources/',HTTP_TENANT_ID='99999').status_code,403)

    def test_sql_rejected_without_execution_and_disabled_source(self):
        cid=self.new()
        with patch('ai.insights.services.invoke',return_value=json.dumps({'sql':'SELECT * FROM secrets'})),patch('ai.insights.database.execute') as execute:
            response=self.send(cid);self.assertEqual(response.data['data']['error_code'],'unsafe_sql');execute.assert_not_called()
        self.source.is_enabled=False;self.source.save()
        self.assertEqual(self.send(cid).status_code,409)

    def test_concurrent_source_edit_prevents_query_execution(self):
        cid=self.new()
        def change(*args,**kwargs):
            DataSource.objects.filter(pk=self.source.pk).update(revision=2)
            return json.dumps({'sql':'SELECT amount FROM orders'})
        with patch('ai.insights.services.invoke',side_effect=change),patch('ai.insights.database.execute') as execute:
            response=self.send(cid);self.assertEqual(response.data['data']['error_code'],'source_changed');execute.assert_not_called()

    def test_probe_uses_saved_password_and_sync_preserves_schema_types(self):
        self.login(self.admin)
        body={'name':'business','host':'business-pg','port':5432,'database':'business','username':'reader','schema':'public','source_id':self.source.pk,'password':''}
        with patch('ai.insights.database.schemas',return_value=['public']) as probe:
            r=self.client.post(self.prefix+'sources/probe/',body,format='json')
            self.assertEqual(r.status_code,200,r.data);self.assertEqual(decrypt(probe.call_args.args[0].encrypted_password),'private-db-password')
        with patch('ai.insights.database.metadata',return_value=TABLES):
            r=self.client.post(self.prefix+f'sources/{self.source.pk}/sync/',{},format='json');self.assertEqual(r.status_code,200,r.data)
        body={'revision':r.data['data']['revision'],'tables':[{'name':'orders','enabled':True,'description':'订单金额','columns':[{'name':'amount','description':'元'}]}]}
        r=self.client.put(self.prefix+f'sources/{self.source.pk}/metadata/',body,format='json');self.assertEqual(r.status_code,200,r.data)
        self.assertEqual(r.data['data']['metadata'][0]['columns'][0]['type'],'numeric')
        self.assertEqual(self.client.put(self.prefix+f'sources/{self.source.pk}/metadata/',body,format='json').status_code,409)

    def test_knowledge_base_reuses_existing_search(self):
        from ai.models import KnowledgeBase
        base=KnowledgeBase.objects.create(tenant_id=self.tenant.pk,name='业务口径',owner_id=self.user.pk)
        self.source.knowledge_base=base;self.source.save();cid=self.new()
        with patch('ai.insights.services.knowledge.search',return_value=[]) as search,patch('ai.insights.services.invoke',return_value=json.dumps({'clarification':'请补充时间。'})):
            self.send(cid);search.assert_called_once_with(self.user,self.tenant.pk,'订单总金额',base_id=base.pk)

    def test_result_summary_failure_keeps_successful_query(self):
        cid=self.new()
        with patch('ai.insights.services.invoke',side_effect=[json.dumps({'sql':'SELECT amount FROM orders'}),AIError('provider_timeout','解读超时',504)]),patch('ai.insights.database.execute',return_value={'columns':['amount'],'rows':[['1.25']],'row_count':1,'truncated':False}):
            value=self.send(cid).data['data']
            self.assertEqual(value['status'],'succeeded');self.assertIn('summary_note',value['result'])

    def test_configuration_change_hides_old_results_in_history_and_retries(self):
        cid=self.new();key=uuid.uuid4()
        with patch('ai.insights.services.invoke',return_value=json.dumps({'clarification':'请补充时间'})):
            self.send(cid,key=key)
        DataSource.objects.filter(pk=self.source.pk).update(revision=2)
        history=self.client.get(self.prefix+f'conversations/{cid}/').data['data']['questions'][0]
        self.assertNotIn('result',history);self.assertIn('result_unavailable',history)
        retry=self.send(cid,key=key).data['data'];self.assertNotIn('result',retry)

    def test_source_query_concurrency_is_bounded(self):
        from django.utils import timezone
        from datetime import timedelta
        for _ in range(2):
            c=DataConversation.objects.create(tenant_id=self.tenant.pk,owner_id=self.user.pk,source=self.source)
            DataQuestion.objects.create(tenant_id=self.tenant.pk,conversation=c,request_id=uuid.uuid4(),encrypted_question=encrypt('pending'),source_revision=1,deadline_at=timezone.now()+timedelta(minutes=1))
        cid=self.new()
        with patch('ai.insights.services.invoke') as model:
            self.assertEqual(self.send(cid).status_code,409);model.assert_not_called()

    def test_editing_connection_clears_stale_metadata_without_returning_password(self):
        self.login(self.admin)
        values={'name':'business','host':'new-pg','database':'business','username':'reader','revision':1,'password':''}
        r=self.client.put(self.prefix+f'sources/{self.source.pk}/',values,format='json')
        self.assertEqual(r.status_code,200,r.data);self.assertEqual(r.data['data']['metadata'],[])
        self.source.refresh_from_db();self.assertEqual(decrypt(self.source.encrypted_password),'private-db-password')

    def test_malformed_model_response_fails_without_execution(self):
        cid=self.new()
        with patch('ai.insights.services.invoke',return_value='not JSON'),patch('ai.insights.database.execute') as execute:
            r=self.send(cid).data['data'];self.assertEqual(r['status'],'failed');self.assertEqual(r['error_code'],'invalid_query_response');execute.assert_not_called()

    def test_insights_http_diagnostics_omit_query_and_result_bodies(self):
        from django.test import RequestFactory
        from rest_framework.response import Response
        from ops.exchanges import http_exchange,OMITTED
        request=RequestFactory().post('/api/ai/insights/conversations/abc/questions/')
        request.ops_tenant_id=self.tenant.pk;request.ops_body={'question':'confidential-question'}
        result=http_exchange(request,Response({'rows':[['confidential-result']]}))
        self.assertNotIn('confidential',json.dumps(result))


    def test_new_conversation_persists_selected_model_and_restores_it(self):
        alternate=ModelConfiguration.objects.create(tenant_id=self.tenant.pk,name='alternate',model='other',base_url='https://models.example.com/v1',encrypted_api_key=encrypt('key'))
        r=self.client.post(self.prefix+'conversations/',{'source_id':self.source.pk,'configuration_id':alternate.pk},format='json')
        self.assertEqual(r.status_code,201,r.data)
        cid=r.data['data']['id']
        self.assertEqual(r.data['data']['configuration_id'],alternate.pk)
        self.assertEqual(self.client.get(self.prefix+f'conversations/{cid}/').data['data']['configuration_id'],alternate.pk)
        with patch('ai.insights.services.invoke',return_value=json.dumps({'clarification':'补充时间'})) as model:
            self.send(cid)
            self.assertEqual(model.call_args.args[0],alternate.pk)
        r=self.client.post(self.prefix+f'conversations/{cid}/questions/',{'question':'test','request_id':str(uuid.uuid4()),'configuration_id':self.model.pk},format='json')
        self.assertEqual(r.status_code,409)

    def test_new_conversation_rejects_model_from_another_tenant(self):
        other=Tenant.objects.create(name='foreign-model')
        config=ModelConfiguration.objects.create(tenant_id=other.pk,name='foreign',model='foreign',base_url='https://models.example.com/v1',encrypted_api_key=encrypt('key'))
        r=self.client.post(self.prefix+'conversations/',{'source_id':self.source.pk,'configuration_id':config.pk},format='json')
        self.assertEqual(r.status_code,503)
        self.assertFalse(DataConversation.objects.exists())

    def test_old_conversation_adopts_default_model_on_first_new_question(self):
        item=DataConversation.objects.create(tenant_id=self.tenant.pk,owner_id=self.user.pk,source=self.source)
        self.assertIsNone(item.configuration_id)
        with patch('ai.insights.services.invoke',return_value=json.dumps({'clarification':'补充时间'})):
            self.send(str(item.pk))
        item.refresh_from_db();self.assertEqual(item.configuration_id,self.model.pk)

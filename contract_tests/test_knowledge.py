"""真实 ORM/事务、真实 Agno 工具循环，外部 Embedding 和聊天响应受控。"""
import base64
import json
import math
import uuid
from datetime import timedelta
from unittest.mock import patch, MagicMock

from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import Tenant, User
from ai import agent, provider
from ai.errors import AIError
from ai.models import CallAttempt, ModelConfiguration
from ai.security import decrypt, encrypt
from ai.knowledge import index, services
from ai.knowledge.models import EmbeddingConfiguration, KnowledgeBase, KnowledgeDocument, KnowledgeVersion, KnowledgeChunk


class KnowledgeTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name='知识租户')
        self.other_tenant = Tenant.objects.create(name='另一租户')
        self.admin = User.objects.create_superuser(username='knowledge-admin', password='fixture-only', tenant=self.tenant)
        self.user = User.objects.create_user(username='knowledge-user', tenant=self.tenant)
        self.other = User.objects.create_user(username='knowledge-other', tenant=self.other_tenant)
        self.config = ModelConfiguration.objects.create(tenant_id=self.tenant.pk, name='知识向量', protocol='embeddings',
            base_url='https://models.example.com/v1', model='fixture-embedding', encrypted_api_key=encrypt('fixture-secret'))
        self.embedding = EmbeddingConfiguration.objects.create(tenant_id=self.tenant.pk, configuration=self.config, dimensions=3, batch_size=2)
        self.base = KnowledgeBase.objects.create(tenant_id=self.tenant.pk, name='系统手册', owner_id=self.admin.pk, embedding=self.embedding)
        self.client = self.client_for(self.admin)

    def client_for(self, user):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION='Bearer ' + str(AccessToken.for_user(user)))
        return client

    def url(self, suffix):
        return '/api/ai/knowledge/' + suffix

    def post(self, suffix, body):
        return self.client.post(self.url(suffix), body, format='json')

    def create(self, text='合同审批退回后，请先修改草稿并重新提交。', document=None):
        with patch('ai.knowledge.services.enqueue'):
            result = services.add_version(self.admin, self.tenant.pk, self.base.pk, '合同操作手册', 'guide.txt',
                text.encode(), document.pk if document else None)
        return result

    def process(self, item, vector=None):
        def embed(config, secret, payload):
            self.assertEqual(secret, 'fixture-secret')
            return ([vector or [1.0, 0.0, 0.0] for text in payload['input']], {'input_tokens': 12, 'output_tokens': 0})
        with patch('ai.services.provider.embed', side_effect=embed):
            services.process(item.pk)
        item.refresh_from_db()
        return item

    def published(self):
        document, item, _ = self.create()
        self.process(item)
        self.assertEqual(item.status, 'ready', item.error_message)
        services.publish(self.admin, self.tenant.pk, item.pk, None)
        return document, item

    def search(self, user=None, vector=None):
        with patch('ai.services.provider.embed', return_value=([vector or [1.0, 0.0, 0.0]], {'input_tokens': 2, 'output_tokens': 0})):
            return services.search(user or self.user, self.tenant.pk, '合同审批退回怎么修改')

    def test_api_auth_permissions_and_trusted_tenant(self):
        self.assertEqual(APIClient().get(self.url('bases/')).status_code, 401)
        self.assertEqual(self.client_for(self.user).get(self.url('bases/')).status_code, 403)
        self.assertEqual(self.client_for(self.user).post(self.url('search/'), {'query': 'test'}, format='json').status_code, 403)
        self.assertEqual(self.client_for(self.user).get(self.url('options/')).data['data']['can_manage'], False)
        self.assertEqual(self.client_for(self.other).get(self.url('bases/'), HTTP_TENANT_ID=str(self.tenant.pk)).status_code, 403)
        self.assertEqual(self.post('bases/', {'name': '错误', 'tenant_id': self.tenant.pk}).status_code, 400)
        self.user.user_permissions.add(Permission.objects.get(codename='manage_knowledge'))
        self.assertEqual(self.client_for(self.user).get(self.url('bases/')).status_code, 200)

    def test_durable_source_encryption_and_explicit_publication(self):
        document, item, _ = self.create()
        self.assertNotIn('合同审批', item.encrypted_source)
        self.assertEqual(base64.b64decode(decrypt(item.encrypted_source)).decode(), '合同审批退回后，请先修改草稿并重新提交。')
        self.process(item)
        self.assertNotIn('合同审批', item.encrypted_segments)
        self.assertNotIn('合同审批', item.chunks.first().encrypted_text)
        with patch('ai.services.provider.embed') as mocked:
            self.assertEqual(services.search(self.user, self.tenant.pk, '合同'), [])
            mocked.assert_not_called()
        services.publish(self.admin, self.tenant.pk, item.pk, None)
        self.assertEqual(len(self.search()), 1)
        self.assertEqual(CallAttempt.objects.filter(purpose='knowledge_embedding', status='succeeded').count(), 2)

    def test_word_is_converted_before_embedding_and_preview_exposes_markdown(self):
        from .test_knowledge_markdown import docx, paragraph
        raw = docx(paragraph('审批办法', '<w:pStyle w:val="Heading1"/>') + paragraph('提交前核对合同金额。'))
        with patch('ai.knowledge.services.enqueue'):
            document, item, _ = services.add_version(self.admin, self.tenant.pk, self.base.pk, 'Word 手册', 'manual.docx', raw)
        self.process(item)
        self.assertEqual(item.status, 'ready', item.error_message)
        preview = services.version_data(item, body=True)
        self.assertEqual(preview['content_format'], 'markdown')
        self.assertIn('# 审批办法', preview['markdown'])
        self.assertIn('# 审批办法', preview['chunks'][0]['text'])
        self.assertEqual(base64.b64decode(decrypt(item.encrypted_source)), raw)
        self.assertNotIn('审批办法', item.encrypted_segments)
        document.refresh_from_db()
        self.assertIsNone(document.published_version_id)

    def test_missing_embedding_keeps_parsed_preview_and_retry_succeeds(self):
        self.base.embedding = None; self.base.save()
        document, item, _ = self.create()
        services.process(item.pk); item.refresh_from_db()
        self.assertEqual(item.status, 'failed'); self.assertEqual(item.error_code, 'embedding_required')
        self.assertTrue(item.encrypted_segments); self.assertEqual(item.chunks.count(), 0)
        self.assertEqual(self.post(f'versions/{item.pk}/publish/', {'expected_version_id': None}).status_code, 409)
        self.base.embedding = self.embedding; self.base.save()
        with patch('ai.knowledge.services.enqueue'):
            services.retry(self.admin, self.tenant.pk, item.pk)
        self.process(item); self.assertEqual(item.status, 'ready')

    def test_duplicate_upload_and_worker_delivery_are_idempotent(self):
        document, item, _ = self.create()
        other_document, other_version, created = self.create()
        self.assertFalse(created); self.assertEqual(document.pk, other_document.pk); self.assertEqual(item.pk, other_version.pk)
        self.process(item)
        with patch('ai.services.provider.embed') as model:
            services.process(item.pk)
            model.assert_not_called()
        self.assertEqual(item.chunks.count(), 1)

    def test_updates_keep_old_version_until_atomic_publish(self):
        document, first = self.published()
        document, second, _ = self.create('新版合同规则：先补齐项目资料。', document)
        self.process(second)
        self.assertEqual(self.search()[0]['version'], 1)
        self.assertEqual(self.post(f'versions/{second.pk}/publish/', {'expected_version_id': None}).status_code, 409)
        services.publish(self.admin, self.tenant.pk, second.pk, str(first.pk))
        self.assertEqual(self.search()[0]['version'], 2)
        self.assertEqual(self.client_for(self.user).get(self.url(f'sources/{first.chunks.first().pk}/')).status_code, 404)

    def test_failed_replacement_keeps_old_published_content(self):
        document, first = self.published()
        _, second, _ = self.create('新版内容。', document)
        with patch('ai.services.provider.embed', side_effect=AIError('provider_timeout', '受控超时', 504, unknown=True)):
            services.process(second.pk)
        second.refresh_from_db(); self.assertEqual(second.status, 'failed')
        self.assertEqual(self.search()[0]['version'], 1)
        self.assertEqual(CallAttempt.objects.filter(status='unknown').count(), 1)

    def test_disabled_base_or_document_is_not_searched_or_opened(self):
        document, item = self.published(); chunk = item.chunks.first()
        KnowledgeBase.objects.filter(pk=self.base.pk).update(is_enabled=False)
        self.assertEqual(self.search(), [])
        self.assertEqual(self.client_for(self.user).get(self.url(f'sources/{chunk.pk}/')).status_code, 404)
        KnowledgeBase.objects.filter(pk=self.base.pk).update(is_enabled=True)
        KnowledgeDocument.objects.filter(pk=document.pk).update(is_enabled=False)
        self.assertEqual(self.search(), [])

    def test_cross_tenant_sources_and_search_do_not_leak(self):
        document, item = self.published(); chunk = item.chunks.first()
        with patch('ai.services.provider.embed') as model:
            self.assertEqual(services.search(self.other, self.other_tenant.pk, '合同'), [])
            model.assert_not_called()
        self.assertEqual(self.client_for(self.other).get(self.url(f'sources/{chunk.pk}/')).status_code, 404)
        self.assertEqual(self.client_for(self.other).get(self.url(f'sources/{chunk.pk}/download/')).status_code, 404)

    def test_delete_cleans_original_text_and_vectors(self):
        document, item = self.published(); chunk = item.chunks.first()
        self.assertEqual(self.client.delete(self.url(f'documents/{document.pk}/')).status_code, 200)
        item.refresh_from_db(); self.assertEqual(item.status, 'deleted')
        self.assertEqual(item.encrypted_source, ''); self.assertEqual(item.encrypted_segments, '')
        self.assertFalse(KnowledgeChunk.objects.filter(pk=chunk.pk).exists()); self.assertEqual(self.search(), [])

    def test_delete_during_embedding_does_not_resurrect_document(self):
        document, item, _ = self.create()
        def embed(config, secret, payload):
            self.client.delete(self.url(f'documents/{document.pk}/'))
            return ([[1, 0, 0]], {'input_tokens': 1, 'output_tokens': 0})
        with patch('ai.services.provider.embed', side_effect=embed):
            services.process(item.pk)
        item.refresh_from_db(); self.assertEqual(item.status, 'deleted'); self.assertEqual(item.chunks.count(), 0)

    def test_chunk_write_failure_rolls_back_all_chunks_and_retry_works(self):
        document, item, _ = self.create('很长的知识内容。' * 180)
        original = KnowledgeChunk.objects.create
        counter = [0]
        def fail_second(**values):
            counter[0] += 1
            if counter[0] == 2:
                raise RuntimeError('fixture failure')
            return original(**values)
        with patch('ai.knowledge.services.KnowledgeChunk.objects.create', side_effect=fail_second):
            self.process(item)
        self.assertEqual(item.status, 'failed'); self.assertEqual(item.chunks.count(), 0)
        with patch('ai.knowledge.services.enqueue'):
            services.retry(self.admin, self.tenant.pk, item.pk)
        self.process(item); self.assertEqual(item.status, 'ready'); self.assertGreater(item.chunks.count(), 1)

    def test_model_configuration_validation_and_secrets(self):
        self.assertEqual(self.post('embeddings/', {'name': '新向量', 'base_url': 'http://127.0.0.1/v1', 'model': 'v', 'dimensions': 3}).status_code, 400)
        result = self.post('embeddings/', {'name': '新向量', 'base_url': 'https://models.example.com/v1', 'model': 'v', 'dimensions': 3, 'api_key': 'new-fixture'})
        self.assertEqual(result.status_code, 201, result.data); self.assertNotIn('new-fixture', json.dumps(result.data))
        self.assertTrue(result.data['data']['has_api_key'])
        options = self.client.get('/api/ai/agent/options/').data['data']['models']
        self.assertEqual(options, [])
        self.assertEqual(self.client.get('/api/ai/configurations/').data['data'], [])
        document, item, _ = self.create()
        response = self.client.patch(self.url(f'embeddings/{self.embedding.pk}/'), {'dimensions': 4}, format='json')
        self.assertEqual(response.status_code, 409)

    def test_vector_response_rejects_malformed_or_partial_data(self):
        for rows in ([{'index': 0, 'embedding': [1, 0]}], [{'index': 0, 'embedding': [float('nan'), 0, 1]}],
                     [{'index': 0, 'embedding': [0, 0, 0]}], [{'index': True, 'embedding': [1, 0, 0]}]):
            with self.assertRaises(AIError):
                provider.embedding_content({'data': rows}, 1, 3)
        vectors, usage = provider.embedding_content({'data': [{'index': 1, 'embedding': [0, 1, 0]}, {'index': 0, 'embedding': [1, 0, 0]}], 'usage': {'total_tokens': 12}}, 2, 3)
        self.assertEqual(vectors[0], [1, 0, 0]); self.assertEqual(usage['input_tokens'], 12)

    def test_gateway_counts_embeddings_without_cumulative_limit(self):
        self.config.call_limit = 0
        self.config.save()
        with patch('ai.services.provider.embed', return_value=([[1, 0, 0]], {'input_tokens': 5, 'output_tokens': None})) as embed, patch('ai.services.provider.complete') as chat:
            vectors = services.vectors_for(self.embedding, self.tenant.pk, self.user.pk, ['测试'])
        self.assertEqual(vectors, [[1, 0, 0]])
        embed.assert_called_once()
        chat.assert_not_called()
        self.config.refresh_from_db()
        self.assertEqual(self.config.calls_used, 1)

    def test_embedding_transport_uses_pinned_https_and_embedding_route(self):
        connection = MagicMock()
        response = connection.getresponse.return_value
        response.status = 200
        response.read1.side_effect = [json.dumps({'data': [{'index': 0, 'embedding': [1, 0, 0]}], 'usage': {'prompt_tokens': 4}}).encode(), b'']
        with patch('ai.provider.endpoint', return_value=('models.example.com', 443, '93.184.216.34', '/v1/chat/completions')), patch('ai.provider.PinnedHTTPSConnection', return_value=connection) as pinned:
            vectors, usage = provider.embed(self.config, 'fixture-secret', {'input': ['测试文字'], 'dimensions': 3})
        pinned.assert_called_once_with('models.example.com', 443, '93.184.216.34', 10)
        self.assertEqual(connection.request.call_args.args, ('POST', '/v1/embeddings'))
        payload = json.loads(connection.request.call_args.kwargs['body'])
        self.assertEqual(payload['input'], ['测试文字']); self.assertEqual(vectors, [[1, 0, 0]])
        self.assertEqual(usage['input_tokens'], 4); connection.close.assert_called_once()

    def test_invalid_vector_response_still_records_known_token_usage(self):
        with patch('ai.services.provider.embed', side_effect=lambda *args: provider.embedding_content(
                {'data': [{'index': 0, 'embedding': [1, 0]}], 'usage': {'prompt_tokens': 9}}, 1, 3)):
            with self.assertRaises(AIError):
                services.vectors_for(self.embedding, self.tenant.pk, self.user.pk, ['测试'])
        attempt = CallAttempt.objects.latest('created_at')
        self.assertEqual(attempt.status, 'failed'); self.assertEqual(attempt.input_tokens, 9)

    def test_queue_failure_is_visible_and_does_not_publish(self):
        document, item, _ = self.create()
        with patch('ai.knowledge.tasks.ingest.apply_async', side_effect=RuntimeError('fixture broker failure')):
            services.enqueue(item.pk)
        item.refresh_from_db(); document.refresh_from_db()
        self.assertEqual(item.status, 'failed'); self.assertEqual(item.error_code, 'queue_unavailable')
        self.assertIsNone(document.published_version_id)

    def test_revoked_source_is_excluded_from_future_model_history(self):
        document, item = self.published(); chunk = item.chunks.first()
        message = {'role': 'assistant', 'content': '引用过的答案', 'knowledge_sources': [str(chunk.pk)]}
        self.assertTrue(services.history_allowed(self.user, self.tenant.pk, message))
        KnowledgeDocument.objects.filter(pk=document.pk).update(is_enabled=False)
        self.assertFalse(services.history_allowed(self.user, self.tenant.pk, message))
        displayed = agent.present_messages({'messages': [message]}, self.user, self.tenant.pk)
        self.assertNotIn('引用过的答案', displayed[0]['content']); self.assertTrue(displayed[0]['sources'][0]['unavailable'])

    def test_stale_running_task_can_be_recovered_without_paid_retry(self):
        _, item, _ = self.create()
        KnowledgeVersion.objects.filter(pk=item.pk).update(status='running', run_id=uuid.uuid4(), deadline_at=timezone.now()-timedelta(seconds=1))
        with patch('ai.services.provider.embed') as embed:
            call_command('knowledge_recover', verbosity=0)
            embed.assert_not_called()
        item.refresh_from_db(); self.assertEqual(item.error_code, 'knowledge_worker_timeout')
        with patch('ai.knowledge.services.enqueue'):
            services.retry(self.admin, self.tenant.pk, item.pk)
        self.process(item); self.assertEqual(item.status, 'ready')

    def test_markdown_upload_and_parse_failure_are_honest(self):
        with patch('ai.knowledge.services.enqueue'):
            result = self.client.post(self.url(f'bases/{self.base.pk}/documents/'), {'title': 'Markdown', 'file': SimpleUploadedFile('guide.md', '# 系统手册\n合同录入步骤'.encode())}, format='multipart')
        self.assertEqual(result.status_code, 201, result.data)
        item = KnowledgeVersion.objects.get(pk=result.data['data']['version']['id'])
        self.process(item); self.assertEqual(item.status, 'ready')
        _, broken, _ = services.add_version(self.admin, self.tenant.pk, self.base.pk, '损坏PDF', 'bad.pdf', b'not-a-pdf')
        services.process(broken.pk); broken.refresh_from_db(); self.assertEqual(broken.status, 'failed')

    def test_irrelevant_query_can_return_no_sources(self):
        self.published()
        with patch('ai.services.provider.embed', return_value=([[0, 1, 0]], {'input_tokens': 1, 'output_tokens': 0})):
            self.assertEqual(services.search(self.user, self.tenant.pk, '天气预报'), [])

    def test_retrieval_settings_default_to_the_previous_constants(self):
        self.assertEqual({key: getattr(self.base, key) for key in index.RETRIEVAL_FIELDS}, index.DEFAULTS)

    def test_raising_saved_lexical_threshold_drops_the_hit(self):
        self.published()
        with patch('ai.services.provider.embed', return_value=([[0, 1, 0]], {'input_tokens': 1, 'output_tokens': 0})):
            self.assertEqual(len(services.search(self.user, self.tenant.pk, '合同审批退回怎么修改')), 1)
            KnowledgeBase.objects.filter(pk=self.base.pk).update(lexical_threshold=0.95)
            self.assertEqual(services.search(self.user, self.tenant.pk, '合同审批退回怎么修改'), [])

    def test_semantic_weight_is_applied_when_ranking(self):
        self.published()
        semantic_heavy = self.search()[0]['score']
        KnowledgeBase.objects.filter(pk=self.base.pk).update(semantic_weight=0.0)
        keyword_only = self.search()[0]['score']
        self.assertLess(keyword_only, semantic_heavy)
        self.assertAlmostEqual(keyword_only, (semantic_heavy - 0.7) / 0.3, places=3)

    def test_top_k_limits_merged_hits(self):
        self.published()
        _, item, _ = self.create('合同审批退回以后，请修改草稿再重新提交。')
        self.process(item)
        services.publish(self.admin, self.tenant.pk, item.pk, None)
        self.assertEqual(len(self.search()), 2)
        KnowledgeBase.objects.filter(pk=self.base.pk).update(top_k=1)
        self.assertEqual(len(self.search()), 1)

    def test_search_test_overrides_do_not_persist(self):
        self.published()
        _, item, _ = self.create('合同审批退回以后，请修改草稿再重新提交。')
        self.process(item)
        services.publish(self.admin, self.tenant.pk, item.pk, None)
        with patch('ai.services.provider.embed', return_value=([[1, 0, 0]], {'input_tokens': 1, 'output_tokens': 0})):
            saved = self.post('search/', {'query': '合同审批退回怎么修改'}).data['data']['sources']
            hits = self.post('search/', {'query': '合同审批退回怎么修改', 'top_k': 1, 'semantic_weight': 0.0}).data['data']['sources']
        self.assertEqual(len(saved), 2)
        self.assertEqual(len(hits), 1)
        self.assertLess(hits[0]['score'], saved[0]['score'])
        self.base.refresh_from_db()
        self.assertEqual((self.base.top_k, self.base.semantic_weight), (6, 0.7))

    def test_retrieval_setting_validation_rejects_out_of_range(self):
        self.assertEqual(self.client.patch(self.url('bases/%s/' % self.base.pk), {'top_k': 99}, format='json').status_code, 400)
        self.assertEqual(self.client.patch(self.url('bases/%s/' % self.base.pk), {'semantic_threshold': 1.5}, format='json').status_code, 400)
        with patch('ai.services.provider.embed', return_value=([[1, 0, 0]], {'input_tokens': 1, 'output_tokens': 0})):
            self.assertEqual(self.post('search/', {'query': '合同审批退回怎么修改', 'top_k': 0}).status_code, 400)
        self.assertEqual(self.base.top_k, 6)

    def test_real_agno_knowledge_tool_loop_and_trusted_citations(self):
        document, item = self.published()
        chat = ModelConfiguration.objects.create(tenant_id=self.tenant.pk, name='对话模型',
            base_url='https://models.example.com/v1', model='fixture-chat', encrypted_api_key=encrypt('fixture-chat'))
        conversation = agent.create(self.user, self.tenant.pk, chat.pk)
        def complete(config, secret, messages, tools=None):
            if messages[-1]['role'] == 'user':
                return ({'content': None, 'tool_calls': [{'id': 'call_knowledge', 'type': 'function', 'function': {
                    'name': 'search_knowledge', 'arguments': json.dumps({'query': '合同审批退回怎么修改'})}}]}, {'input_tokens': 1, 'output_tokens': 0})
            self.assertEqual(messages[-1]['role'], 'tool')
            self.assertIn('合同操作手册', messages[-1]['content'])
            return ({'content': '请先修改草稿，再提交。', 'tool_calls': []}, {'input_tokens': 1, 'output_tokens': 1})
        with patch('ai.services.provider.complete', side_effect=complete), patch('ai.services.provider.embed', return_value=([[1, 0, 0]], {'input_tokens': 1, 'output_tokens': 0})):
            response = self.client_for(self.user).post(f'/api/ai/agent/conversations/{conversation.pk}/messages/',
                {'message': '合同审批退回怎么修改', 'request_id': str(uuid.uuid4())}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        answer = response.data['data']['messages'][-1]
        self.assertIsNone(answer['error']); self.assertEqual(answer['sources'][0]['id'], str(item.chunks.first().pk))
        self.assertEqual(response.data['data']['events'][-1]['name'], 'search_knowledge')

    def test_markdown_faq_embedding_inputs_and_saved_chunks_are_isolated(self):
        from .test_knowledge_chunking import FAQ

        with patch('ai.knowledge.services.enqueue'):
            _, item, _ = services.add_version(self.admin, self.tenant.pk, self.base.pk,
                '发票手册', 'invoice.md', FAQ.encode('utf-8'))
        batches = []

        def embed(config, secret, payload):
            batches.append(payload['input'])
            return ([[1, 0, 0] for _ in payload['input']], {'input_tokens': 12, 'output_tokens': 0})

        with patch('ai.services.provider.embed', side_effect=embed):
            services.process(item.pk)
        item.refresh_from_db()
        self.assertEqual(item.status, 'ready', item.error_message)
        self.assertEqual(item.chunk_count, 5)
        self.assertEqual([len(batch) for batch in batches], [2, 2, 1])
        texts = [decrypt(row.encrypted_text) for row in item.chunks.order_by('sequence')]
        self.assertEqual(texts, [text for batch in batches for text in batch])
        for number, text in enumerate(texts, 1):
            self.assertIn('## 9.%d ' % number, text)
            self.assertEqual(text.count('怎么办？'), 1)


    def test_chunking_configuration_create_patch_and_default_round_trip(self):
        self.assertEqual(self.client.get(self.url('bases/')).data['data'][0]['chunking_config']['mode'], 'auto')
        config = {'mode': 'delimiter', 'separators': ['\n---\n'], 'keep_separator': False,
                  'chunk_size': 500, 'chunk_overlap': 30}
        result = self.post('bases/', {'name': '自定义规则', 'chunking_config': config})
        self.assertEqual(result.status_code, 201, result.data)
        self.assertEqual(result.data['data']['chunking_config'], config)
        base_id = result.data['data']['id']
        result = self.client.patch(self.url(f'bases/{base_id}/'),
            {'chunking_config': {'mode': 'markdown', 'heading_level': 3}}, format='json')
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(result.data['data']['chunking_config']['heading_level'], 3)
        self.assertEqual(result.data['data']['chunking_config']['chunk_size'], 700)
        self.assertNotIn('separators', result.data['data']['chunking_config'])

    def test_preview_is_permission_checked_and_makes_no_model_calls(self):
        body = {'text': '问题1：甲答案。\n问题2：乙答案。',
                'chunking_config': {'mode': 'regex', 'pattern': r'^问题\d+[:：]'}}
        self.assertEqual(APIClient().post(self.url('chunking/preview/'), body, format='json').status_code, 401)
        self.assertEqual(self.client_for(self.user).post(self.url('chunking/preview/'), body, format='json').status_code, 403)
        with patch('ai.knowledge.services.invoke') as invoke:
            result = self.post('chunking/preview/', body)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(result.data['data']['chunk_count'], 2)
        self.assertEqual(result.data['data']['boundary_count'], 2)
        self.assertEqual(result.data['data']['warnings'], [])
        invoke.assert_not_called()
        self.assertEqual(CallAttempt.objects.count(), 0)
        self.assertEqual(KnowledgeVersion.objects.count(), 0)

    def test_preview_warns_on_unmatched_separator_and_limits_output(self):
        result = self.post('chunking/preview/', {'text': '原文内容。',
            'chunking_config': {'mode': 'delimiter', 'separators': ['未知边界']}})
        self.assertEqual(result.status_code, 200, result.data)
        self.assertTrue(result.data['data']['warnings'])
        result = self.post('chunking/preview/', {'text': '|'.join(['答案'] * 60),
            'chunking_config': {'mode': 'delimiter', 'separators': ['|'], 'keep_separator': False}})
        self.assertEqual(result.data['data']['chunk_count'], 60)
        self.assertEqual(len(result.data['data']['chunks']), 50)
        self.assertTrue(result.data['data']['truncated'])

    def test_invalid_api_rules_do_not_save_or_invoke_models(self):
        with patch('ai.knowledge.services.invoke') as invoke:
            for config in ({'mode': 'regex', 'pattern': '('}, {'mode': 'delimiter', 'separators': ['']},
                           {'mode': 'auto', 'chunk_size': 10}, {'mode': 'regex', 'pattern': '^'}):
                with self.subTest(config=config):
                    result = self.client.patch(self.url(f'bases/{self.base.pk}/'), {'chunking_config': config}, format='json')
                    self.assertEqual(result.status_code, 400, result.data)
                    result = self.post('chunking/preview/', {'text': '答案。', 'chunking_config': config})
                    self.assertEqual(result.status_code, 400, result.data)
        invoke.assert_not_called()
        self.base.refresh_from_db()
        self.assertEqual(self.base.chunking_config, {})

    def test_queued_ingestion_and_retry_keep_original_rule_snapshot(self):
        self.base.chunking_config = {'mode': 'delimiter', 'separators': ['|'], 'keep_separator': False}
        self.base.embedding = None; self.base.save()
        _, item, _ = self.create('第一题答案。|第二题答案。')
        original = item.chunking_config.copy()
        self.base.chunking_config = {'mode': 'delimiter', 'separators': ['另一种分隔符']}; self.base.save()
        services.process(item.pk)
        item.refresh_from_db()
        self.assertEqual(item.error_code, 'embedding_required')
        self.base.embedding = self.embedding; self.base.save()
        with patch('ai.knowledge.services.enqueue'):
            services.retry(self.admin, self.tenant.pk, item.pk)
        self.process(item)
        self.assertEqual(item.status, 'ready', item.error_message)
        self.assertEqual(item.chunking_config, original)
        self.assertEqual([decrypt(row.encrypted_text) for row in item.chunks.order_by('sequence')],
                         ['第一题答案。', '第二题答案。'])

    def test_changed_rule_rebuild_creates_new_version_and_keeps_old_published(self):
        document, first, _ = self.create('第一题答案。|第二题答案。')
        self.process(first)
        services.publish(self.admin, self.tenant.pk, first.pk, None)
        self.base.chunking_config = {'mode': 'delimiter', 'separators': ['|'], 'keep_separator': False}; self.base.save()
        with patch('ai.knowledge.services.enqueue'):
            result = self.post(f'documents/{document.pk}/rebuild/', {'source_version_id': str(first.pk)})
        self.assertEqual(result.status_code, 201, result.data)
        second = KnowledgeVersion.objects.get(pk=result.data['data']['version']['id'])
        self.assertEqual(second.number, 2)
        self.assertNotEqual(first.chunking_fingerprint, second.chunking_fingerprint)
        self.assertEqual(first.digest, second.digest)
        document.refresh_from_db()
        self.assertEqual(document.published_version_id, first.pk)
        self.assertEqual(services.visible(self.tenant.pk).count(), 1)
        self.process(second)
        self.assertEqual(second.chunk_count, 2)
        self.assertEqual(services.visible(self.tenant.pk).count(), 1)
        services.publish(self.admin, self.tenant.pk, second.pk, str(first.pk))
        self.assertEqual(services.visible(self.tenant.pk).count(), 2)
        with patch('ai.knowledge.services.enqueue') as enqueue:
            result = self.post(f'documents/{document.pk}/rebuild/', {'source_version_id': str(first.pk)})
        self.assertEqual(result.status_code, 200, result.data)
        self.assertTrue(result.data['data']['reused'])
        self.assertEqual(result.data['data']['version']['id'], str(second.pk))
        enqueue.assert_not_called()

    def test_changed_rule_same_upload_reuses_document_instead_of_old_version(self):
        first_document, first, _ = self.create('原文甲|原文乙')
        self.base.chunking_config = {'mode': 'delimiter', 'separators': ['|']}; self.base.save()
        second_document, second, created = self.create('原文甲|原文乙')
        self.assertTrue(created)
        self.assertEqual(second_document.pk, first_document.pk)
        self.assertNotEqual(first.pk, second.pk)
        _, reused, created = self.create('原文甲|原文乙')
        self.assertFalse(created)
        self.assertEqual(reused.pk, second.pk)

    def test_legacy_version_can_rebuild_under_new_engine(self):
        document, first = self.published()
        KnowledgeVersion.objects.filter(pk=first.pk).update(chunking_fingerprint='', chunking_config={})
        with patch('ai.knowledge.services.enqueue'):
            result = self.post(f'documents/{document.pk}/rebuild/', {'source_version_id': str(first.pk)})
        self.assertEqual(result.status_code, 201, result.data)
        self.assertFalse(result.data['data']['reused'])
        document.refresh_from_db()
        self.assertEqual(document.published_version_id, first.pk)

    def test_rebuild_rejects_unrelated_version_and_unprivileged_user(self):
        document, first, _ = self.create('第一份原文')
        other_document, other, _ = self.create('第二份原文')
        result = self.post(f'documents/{document.pk}/rebuild/', {'source_version_id': str(other.pk)})
        self.assertEqual(result.status_code, 404, result.data)
        result = self.client_for(self.user).post(self.url(f'documents/{document.pk}/rebuild/'),
            {'source_version_id': str(first.pk)}, format='json')
        self.assertEqual(result.status_code, 403)



    def test_database_busy_is_actionable_and_does_not_repeat_model_calls(self):
        if services.connection.vendor != 'sqlite':
            self.skipTest('SQLite-specific busy error mapping.')
        from django.db import OperationalError
        document, published = self.published()
        _, item, _ = self.create('重建的新原文。', document)
        with patch('ai.knowledge.services.vectors_for', side_effect=OperationalError('database is locked')) as embed:
            services.process(item.pk)
        item.refresh_from_db(); document.refresh_from_db()
        self.assertEqual(item.status, 'failed')
        self.assertEqual(item.error_code, 'knowledge_database_busy')
        self.assertIn('数据库正忙', item.error_message)
        self.assertNotIn('检查文件', item.error_message)
        self.assertEqual(document.published_version_id, published.pk)
        self.assertEqual(item.chunks.count(), 0)
        embed.assert_called_once()

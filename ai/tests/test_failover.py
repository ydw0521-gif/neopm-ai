"""容灾决策反例覆盖：未知计费不得重放，供应商退避不得截短。"""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from django.test import SimpleTestCase, override_settings
from ai import provider
from ai.errors import AIError
from ai.failover import can_fallback, retry_delay, SAFE_FALLBACK_CODES
from ai.provider import parse_retry_after, provider_error


class FailoverDecisionTests(SimpleTestCase):
    def test_provider_cannot_leak_body_through_finish_reason_metadata(self):
        with patch('ai.provider.emit') as emit:
            content, _ = provider.response_content({'choices': [{'finish_reason': 'private-contract',
                'message': {'content': 'business-result'}}]})
        self.assertEqual(content, 'business-result')
        self.assertNotIn('private-contract', str(emit.call_args_list))
        self.assertNotIn('business-result', str(emit.call_args_list))

    def test_related_http_logs_do_not_capture_business_bodies(self):
        from ops.exchanges import http_exchange
        from django.http import JsonResponse
        for path in ('/api/ai/tasks/', '/api/ai/agent/conversations/', '/api/ai/knowledge/search/'):
            request = SimpleNamespace(path_info=path, method='POST', headers={}, GET={'q': 'private-query'},
                                      ops_body={'message': 'private-message'}, ops_tenant_id=1)
            response = JsonResponse({})
            response.data = {'result': 'private-result'}
            logged = str(http_exchange(request, response))
            for secret in ('private-query', 'private-message', 'private-result'):
                self.assertNotIn(secret, logged)

    def test_provider_logs_only_metadata_and_preserves_business_result(self):
        connection = MagicMock()
        response = connection.getresponse.return_value
        response.status = 200
        response.read1.side_effect = [b'{"choices":[{"message":{"content":"private-response"}}]}', b'']
        config = SimpleNamespace(base_url='https://models.example.com/v1', model='test',
            connect_timeout=1, response_timeout=5, max_output_tokens=128)
        with patch('ai.provider.endpoint', return_value=('models.example.com', 443, '8.8.8.8', '/v1/chat/completions')), \
             patch('ai.provider.PinnedHTTPSConnection', return_value=connection), patch('ai.provider.emit') as emit:
            content, _ = provider.complete(config, 'private-key', [{'role': 'user', 'content': 'private-prompt'}])
        self.assertEqual(content, 'private-response')
        logged = str(emit.call_args_list)
        for secret in ('private-prompt', 'private-response', 'private-key', 'Authorization'):
            self.assertNotIn(secret, logged)
        self.assertIn('http_status', logged)
        self.assertIn('duration_ms', logged)

    def test_transport_passes_headers_for_json_and_non_json_429(self):
        for body in (b'{}', b'not-json'):
            with self.subTest(body=body):
                connection = MagicMock()
                response = connection.getresponse.return_value
                response.status = 429
                response.getheaders.return_value = [('Retry-After', '17')]
                response.read1.side_effect = [body, b'']
                config = SimpleNamespace(base_url='https://models.example.com/v1', model='test',
                    connect_timeout=1, response_timeout=5, max_output_tokens=128)
                with patch('ai.provider.endpoint', return_value=('models.example.com', 443, '8.8.8.8', '/v1/chat/completions')), \
                     patch('ai.provider.PinnedHTTPSConnection', return_value=connection):
                    with self.assertRaises(AIError) as caught:
                        provider.complete(config, 'fixture', [])
                self.assertEqual(caught.exception.retry_after, 17)
                self.assertFalse(caught.exception.unknown)
                connection.close.assert_called_once()

    def test_safe_errors_allow_fallback_without_changing_retryable(self):
        for status, code in ((401, 'invalid_api_key'), (403, 'provider_permission'),
                             (404, 'model_unavailable'), (429, 'rate_limited')):
            with self.subTest(status=status):
                error = provider_error(status, {})
                self.assertEqual(error.code, code)
                self.assertTrue(can_fallback(error))
                self.assertEqual(error.retryable, status == 429)
        error = provider_error(429, {'error': {'code': 'insufficient_quota'}})
        self.assertEqual(error.code, 'provider_quota')
        self.assertTrue(can_fallback(error))
        self.assertFalse(error.retryable)

    def test_unknown_always_prevents_fallback_and_retry(self):
        for code in SAFE_FALLBACK_CODES | {'network_unavailable', 'provider_timeout'}:
            with self.subTest(code=code):
                error = AIError(code, 'fixed', unknown=True, retryable=True, request_sent=False)
                self.assertFalse(can_fallback(error))
                self.assertIsNone(retry_delay(error, 0, remaining=100))

    def test_network_requires_explicit_unsent_evidence(self):
        for code in ('network_unavailable', 'provider_timeout'):
            for sent in (None, True, False):
                with self.subTest(code=code, sent=sent):
                    error = AIError(code, 'fixed', request_sent=sent)
                    self.assertEqual(can_fallback(error), sent is False)
                    self.assertFalse(error.retryable)

    def test_local_and_output_errors_cannot_switch(self):
        for code in ('concurrency_limit', 'invalid_endpoint', 'invalid_response',
                     'invalid_agent_response', 'output_truncated', 'business_validation'):
            self.assertFalse(can_fallback(AIError(code, 'fixed')))

    def test_provider_5xx_remains_unknown(self):
        error = provider_error(503, {})
        self.assertTrue(error.unknown)
        self.assertFalse(can_fallback(error))

    def test_retry_after_seconds_and_header_case(self):
        self.assertEqual(parse_retry_after({'Retry-After': ' 12 '}), 12)
        self.assertEqual(provider_error(429, {}, {'retry-after': '12'}).retry_after, 12)
        self.assertIsNone(provider_error(401, {}, {'Retry-After': '12'}).retry_after)

    def test_retry_after_http_date_and_expiration(self):
        self.assertEqual(parse_retry_after({'Retry-After': 'Wed, 21 Oct 2015 07:28:00 GMT'},
                                          now=1445412470), 10)
        self.assertIsNone(parse_retry_after({'Retry-After': 'Wed, 21 Oct 2015 07:28:00 GMT'},
                                           now=1445412480))

    def test_missing_and_invalid_headers(self):
        for value in (None, '', '-1', '1.5', 'invalid', 'NaN'):
            self.assertIsNone(parse_retry_after({'Retry-After': value}))
        self.assertIsNone(parse_retry_after(None))

    def test_original_exponential_backoff(self):
        error = provider_error(429, {})
        self.assertEqual(retry_delay(error, 0, remaining=100), 1)
        self.assertEqual(retry_delay(error, 1, remaining=100), 2)

    @override_settings(AI_MAX_RETRY_WAIT=30, AI_AGENT_MAX_RETRY_WAIT=5)
    def test_supplier_minimum_is_never_truncated(self):
        error = provider_error(429, {}, {'Retry-After': '20'})
        self.assertEqual(retry_delay(error, 0, remaining=100), 20)
        self.assertIsNone(retry_delay(error, 0, remaining=20))
        self.assertIsNone(retry_delay(error, 0, remaining=100, agent=True))
        error.retry_after = 31
        self.assertIsNone(retry_delay(error, 0, remaining=100))
        error.retry_after = parse_retry_after({'Retry-After': '9' * 5000})
        self.assertIsNone(retry_delay(error, 0, remaining=100))

    def test_nonretryable_errors_never_wait(self):
        self.assertIsNone(retry_delay(provider_error(401, {}), 0, remaining=100))

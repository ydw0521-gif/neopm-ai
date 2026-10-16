from django.test import SimpleTestCase
from ops.central import CentralQuery, build_query


class LogNoiseQueryTests(SimpleTestCase):
    def query(self, system=None, **values):
        query = CentralQuery(data={'system': 'neopm-ai', 'scope': 'all', 'hide_reads': True, **values})
        query.is_valid(raise_exception=True)
        return build_query(system or {'id': 'neopm-ai', 'tenant_mode': 'ai'}, query.validated_data, 7)

    def test_only_fast_successful_info_queries_are_hidden_before_limit(self):
        result = self.query()
        self.assertIn('metadata_method!="GET"', result)
        self.assertIn('metadata_http_status!~"[23][0-9]{2}"', result)
        self.assertIn('metadata_duration_ms!~"[0-9]{1,3}"', result)
        self.assertIn('level!="INFO"', result)
        self.assertIn('__error__!=""', result)
        self.assertIn('metadata_route!~', result)

    def test_toggle_and_explicit_tracing_restore_all_correlated_events(self):
        for values in [{'hide_reads': False}, {'request_id': '02001cde-b13b-4c78-93a8-19e22b5fedce'}, {'task_id': '02001cde-b13b-4c78-93a8-19e22b5fedce'}]:
            self.assertNotIn('metadata_route!~', self.query(**values))

    def test_external_sources_keep_their_own_format_and_ai_scope_is_retained(self):
        self.assertEqual(self.query({'id': 'our', 'tenant_mode': 'independent'}), '{system="our"}')
        self.assertIn('tenant_id="7"', self.query(scope='tenant'))

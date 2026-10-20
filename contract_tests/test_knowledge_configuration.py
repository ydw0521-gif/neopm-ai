"""验证显式切分规则、边界位置和复杂正则的受控失败。"""
from django.test import SimpleTestCase

from ai.errors import AIError
from ai.knowledge.chunking import split_segments
from ai.knowledge.configuration import normalize_config, config_fingerprint


class ChunkingConfigurationTests(SimpleTestCase):
    def split(self, text, config):
        return split_segments([{'location': 'text', 'text': text}], config)

    def test_markdown_selected_level_keeps_deeper_fields_and_rules(self):
        text = '# 手册\n## 问题甲\n### 说明\n甲说明。\n---\n### 方法\n甲方法。\n## 问题乙\n乙答案。'
        chunks = self.split(text, {'mode': 'markdown', 'heading_level': 2})
        self.assertEqual(len(chunks), 2)
        self.assertIn('### 说明\n甲说明。\n---\n### 方法\n甲方法。', chunks[0]['text'])
        self.assertNotIn('问题乙', chunks[0]['text'])
        chunks = self.split(text, {'mode': 'markdown', 'heading_level': 3})
        self.assertEqual(len(chunks), 3)
        self.assertIn('## 问题甲\n### 方法', chunks[1]['text'])

    def test_literal_separators_are_exact_and_not_regex(self):
        chunks = self.split('甲答案。.*乙答案。|丙答案。',
                            {'mode': 'delimiter', 'separators': ['.*', '|'], 'keep_separator': False})
        self.assertEqual([row['text'] for row in chunks], ['甲答案。', '乙答案。', '丙答案。'])
        self.assertEqual([row['location'] for row in chunks], ['text:0', 'text:6', 'text:11'])

    def test_retained_separator_starts_next_section(self):
        chunks = self.split('【问题】甲答案。\n【问题】乙答案。',
                            {'mode': 'delimiter', 'separators': ['【问题】'], 'keep_separator': True})
        self.assertEqual([row['text'] for row in chunks], ['【问题】甲答案。', '【问题】乙答案。'])

    def test_regex_matches_different_numbered_questions_without_losing_titles(self):
        chunks = self.split('问题1：甲答案。\n问题2:乙答案。',
                            {'mode': 'regex', 'pattern': r'^问题\d+[:：]', 'keep_separator': True})
        self.assertEqual([row['text'] for row in chunks], ['问题1：甲答案。', '问题2:乙答案。'])

    def test_regex_capture_groups_are_not_extra_chunks(self):
        chunks = self.split('甲答案。\n===\n乙答案。',
                            {'mode': 'regex', 'pattern': r'(\n===\n)', 'keep_separator': False})
        self.assertEqual([row['text'] for row in chunks], ['甲答案。', '乙答案。'])

    def test_configured_size_overlap_and_crlf_offsets(self):
        text = '甲' * 170 + '\r\n---\r\n' + '乙' * 170
        chunks = self.split(text, {'mode': 'delimiter', 'separators': ['\r\n---\r\n'],
                                  'keep_separator': False, 'chunk_size': 100, 'chunk_overlap': 20})
        self.assertEqual([len(row['text']) for row in chunks], [100, 90, 100, 90])
        self.assertEqual([row['location'] for row in chunks], ['text:0', 'text:80', 'text:177', 'text:257'])
        self.assertTrue(all(not ('甲' in row['text'] and '乙' in row['text']) for row in chunks))

    def test_zero_overlap_and_no_boundary_fallback_preserve_text(self):
        text = 'a' * 210
        chunks = self.split(text, {'mode': 'delimiter', 'separators': ['不存在'], 'chunk_size': 100, 'chunk_overlap': 0})
        self.assertEqual(''.join(row['text'] for row in chunks), text)
        self.assertEqual([row['location'] for row in chunks], ['text:0', 'text:100', 'text:200'])

    def test_invalid_configs_are_rejected(self):
        for config in ([], {'mode': 'unknown'}, {'chunk_size': True}, {'chunk_size': 99},
                       {'chunk_size': 4001}, {'chunk_overlap': -1}, {'chunk_size': 100, 'chunk_overlap': 51},
                       {'mode': 'markdown', 'heading_level': 7}, {'mode': 'delimiter', 'separators': []},
                       {'mode': 'delimiter', 'separators': ['']}, {'mode': 'delimiter', 'separators': ['x' * 101]},
                       {'mode': 'regex', 'pattern': '('}, {'mode': 'regex', 'pattern': 'a{99999999999999999999999999}'}, {'mode': 'regex', 'pattern': '^'},
                       {'mode': 'regex', 'pattern': ''}, {'unsupported': 'x'}):
            with self.subTest(config=config), self.assertRaises(AIError) as error:
                normalize_config(config)
            self.assertEqual(error.exception.code, 'invalid_chunking_config')

    def test_zero_width_matches_are_rejected_on_real_text(self):
        with self.assertRaises(AIError) as error:
            self.split('问题甲', {'mode': 'regex', 'pattern': r'(?=问题)'})
        self.assertEqual(error.exception.code, 'invalid_chunking_config')

    def test_pathological_regex_times_out(self):
        with self.assertRaises(AIError) as error:
            self.split('a' * 40000 + '!', {'mode': 'regex', 'pattern': '(a+)+$'})
        self.assertEqual(error.exception.code, 'invalid_chunking_config')
        self.assertIn('超时', error.exception.message)

    def test_fingerprint_ignores_inactive_fields_and_separator_order(self):
        self.assertEqual(config_fingerprint({}), config_fingerprint({'mode': 'auto', 'pattern': 'unused'}))
        self.assertEqual(config_fingerprint({'mode': 'delimiter', 'separators': ['a', 'b', 'a']}),
                         config_fingerprint({'mode': 'delimiter', 'separators': ['b', 'a']}))
        self.assertNotEqual(config_fingerprint({}), config_fingerprint({'mode': 'markdown'}))

import json
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from ai.errors import AIError
from ai.knowledge.markdown import parse_markdown
from ai.knowledge.configuration import config_fingerprint


@override_settings(AI_KNOWLEDGE_PARSER='docling')
class DoclingAdapterTests(SimpleTestCase):
    def raw(self):
        from .test_knowledge_markdown import docx, paragraph
        return docx(paragraph('测试内容'))

    def response(self, payload, code=0):
        def run(*args, **kwargs):
            kwargs['stdout'].write(json.dumps(payload).encode())
            return SimpleNamespace(returncode=code)
        return run

    def test_conversion_keeps_structure_and_uses_local_temporary_file(self):
        from pathlib import Path
        locations = []
        def run(command, **kwargs):
            request = json.loads(kwargs['input'])
            path = Path(request['path'])
            locations.append(path)
            self.assertTrue(path.is_file())
            self.assertEqual(path.name, 'source.docx')
            self.assertEqual(kwargs['env']['HF_HUB_OFFLINE'], '1')
            self.assertEqual(kwargs['stderr'], subprocess.DEVNULL)
            kwargs['stdout'].write(json.dumps({'markdown': '# 标题\n\n正文', 'structure': {'pages': {'1': {}}}}).encode())
            return SimpleNamespace(returncode=0)
        with patch('ai.knowledge.docling_adapter.subprocess.run', side_effect=run):
            result = parse_markdown('../../private.docx', self.raw())
        self.assertEqual(result[0]['scope'], 'docling')
        self.assertIn('pages', result[0]['structure'])
        self.assertFalse(locations[0].exists())

    def test_missing_sdk_is_explicit_without_basic_fallback(self):
        with patch('ai.knowledge.docling_adapter.subprocess.run', side_effect=self.response({'error': 'docling_unavailable'})):
            with self.assertRaises(AIError) as error:
                parse_markdown('a.docx', self.raw())
        self.assertEqual(error.exception.code, 'docling_unavailable')

    def test_timeout_and_incomplete_result_do_not_enter_index(self):
        for action, expected in ((subprocess.TimeoutExpired('docling', 1), 'document_parse_timeout'),
                (self.response({'error': 'document_parse_failed'}), 'document_parse_failed'),
                (self.response({'markdown': ''}), 'empty_file'),
                (self.response({'markdown': 'x' * 100001}), 'context_too_large')):
            with self.subTest(expected=expected), patch('ai.knowledge.docling_adapter.subprocess.run', side_effect=action):
                with self.assertRaises(AIError) as error:
                    parse_markdown('a.docx', self.raw())
                self.assertEqual(error.exception.code, expected)

    def test_text_bypasses_sdk(self):
        with patch('ai.knowledge.docling_adapter.subprocess.run') as run:
            self.assertEqual(parse_markdown('a.md', b'# title')[0]['text'], '# title')
        run.assert_not_called()

    def test_bad_file_is_rejected_before_sdk(self):
        with patch('ai.knowledge.docling_adapter.subprocess.run') as run:
            with self.assertRaises(AIError):
                parse_markdown('a.docx', b'bad file')
        run.assert_not_called()

    def test_engine_and_ocr_change_version_fingerprint(self):
        original = config_fingerprint({})
        with override_settings(AI_KNOWLEDGE_PARSER='basic'):
            self.assertNotEqual(original, config_fingerprint({}))
        with override_settings(AI_DOCLING_OCR=True):
            self.assertNotEqual(original, config_fingerprint({}))

    def test_scanned_pdf_reaches_local_sdk_when_models_and_ocr_are_configured(self):
        import io
        import tempfile
        from pypdf import PdfWriter
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        stream = io.BytesIO()
        writer.write(stream)
        def run(*args, **kwargs):
            request = json.loads(kwargs['input'])
            self.assertTrue(request['ocr'])
            kwargs['stdout'].write(json.dumps({'markdown': 'OCR text', 'structure': {}}).encode())
            return SimpleNamespace(returncode=0)
        with tempfile.TemporaryDirectory() as directory, override_settings(
                AI_DOCLING_OCR=True, AI_DOCLING_ARTIFACTS_PATH=directory):
            with patch('ai.knowledge.docling_adapter.subprocess.run', side_effect=run):
                result = parse_markdown('scan.pdf', stream.getvalue())
        self.assertEqual(result[0]['text'], 'OCR text')

    def test_missing_pdf_models_do_not_trigger_sdk_or_auto_download(self):
        import io
        from pypdf import PdfWriter
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        stream = io.BytesIO()
        writer.write(stream)
        with override_settings(AI_DOCLING_ARTIFACTS_PATH=''), patch(
                'ai.knowledge.docling_adapter.subprocess.run') as run:
            with self.assertRaises(AIError) as error:
                parse_markdown('scan.pdf', stream.getvalue())
        self.assertEqual(error.exception.code, 'docling_models_unavailable')
        run.assert_not_called()

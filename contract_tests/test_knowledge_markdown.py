import io
import zipfile

from django.test import SimpleTestCase

from ai.errors import AIError
from ai.knowledge.markdown import parse_markdown
from ai.knowledge.chunking import split_segments


NS = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'


def docx(body, styles='', numbering=''):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as archive:
        archive.writestr('[Content_Types].xml', '<Types/>')
        archive.writestr('word/document.xml', f'<w:document xmlns:w="{NS}"><w:body>{body}</w:body></w:document>')
        if styles:
            archive.writestr('word/styles.xml', f'<w:styles xmlns:w="{NS}">{styles}</w:styles>')
        if numbering:
            archive.writestr('word/numbering.xml', f'<w:numbering xmlns:w="{NS}">{numbering}</w:numbering>')
    return stream.getvalue()


def paragraph(text, properties=''):
    return f'<w:p><w:pPr>{properties}</w:pPr><w:r><w:t>{text}</w:t></w:r></w:p>'


class KnowledgeMarkdownTests(SimpleTestCase):
    def test_word_headings_become_markdown_and_drive_existing_splitter(self):
        body = paragraph('操作手册', '<w:pStyle w:val="Heading1"/>')
        body += paragraph('问题甲', '<w:pStyle w:val="Heading2"/>') + paragraph('甲的处理办法。')
        body += paragraph('问题乙', '<w:pStyle w:val="Heading2"/>') + paragraph('乙的处理办法。')
        segments = parse_markdown('manual.docx', docx(body))
        self.assertIn('# 操作手册\n\n## 问题甲', segments[0]['text'])
        chunks = split_segments(segments, {'mode': 'markdown', 'heading_level': 2})
        self.assertEqual(len(chunks), 2)
        self.assertIn('甲的处理办法', chunks[0]['text'])
        self.assertNotIn('乙的处理办法', chunks[0]['text'])
        self.assertTrue(all(c['location'].startswith('document:') for c in chunks))

    def test_custom_inherited_heading_style(self):
        styles = '<w:style w:styleId="Parent"><w:pPr><w:outlineLvl w:val="1"/></w:pPr></w:style>'
        styles += '<w:style w:styleId="Child"><w:basedOn w:val="Parent"/></w:style>'
        raw = docx(paragraph('审批流程', '<w:pStyle w:val="Child"/>') + paragraph('说明'), styles)
        self.assertIn('## 审批流程', parse_markdown('a.docx', raw)[0]['text'])

    def test_table_order_and_markdown_escaping(self):
        table = '<w:tbl><w:tr><w:tc>' + paragraph('字段') + '</w:tc><w:tc>' + paragraph('说明') + '</w:tc></w:tr>'
        table += '<w:tr><w:tc>' + paragraph('金额') + '</w:tc><w:tc>' + paragraph('元|万元') + '</w:tc></w:tr></w:tbl>'
        text = parse_markdown('a.docx', docx(paragraph('表前') + table + paragraph('表后')))[0]['text']
        self.assertIn('| 字段 | 说明 |\n| --- | --- |\n| 金额 | 元\\|万元 |', text)
        self.assertLess(text.index('表前'), text.index('| 字段'))
        self.assertLess(text.index('| 金额'), text.index('表后'))

    def test_numbered_and_bullet_lists(self):
        numbering = '<w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0"><w:numFmt w:val="decimal"/></w:lvl></w:abstractNum>'
        numbering += '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>'
        numbered = '<w:numPr><w:numId w:val="1"/><w:ilvl w:val="0"/></w:numPr>'
        bullet = '<w:numPr><w:numId w:val="2"/><w:ilvl w:val="1"/></w:numPr>'
        text = parse_markdown('a.docx', docx(paragraph('步骤', numbered) + paragraph('子项', bullet), numbering=numbering))[0]['text']
        self.assertIn('1. 步骤', text)
        self.assertIn('  - 子项', text)

    def test_markdown_and_text_remain_unchanged(self):
        text = '# 原标题\r\n\r\n```\n# 代码\n```\n'
        for suffix in ('md', 'txt'):
            segments = parse_markdown('manual.' + suffix, text.encode())
            self.assertEqual(segments[0]['text'], text)
            self.assertEqual(segments[0]['format'], 'markdown')

    def test_invalid_source_and_unsafe_styles_are_rejected(self):
        for raw, code in ((b'not a zip', 'unsupported_file'),
                          (docx(paragraph('内容'), '<!DOCTYPE x [<!ENTITY x "unsafe">]><x/>'), 'invalid_file')):
            with self.assertRaises(AIError) as error:
                parse_markdown('a.docx', raw)
            self.assertEqual(error.exception.code, code)

    def test_pdf_preserves_page_location_and_requires_ocr_for_blank_page(self):
        from pypdf import PdfWriter
        from pypdf.generic import NameObject, DictionaryObject, DecodedStreamObject
        writer = PdfWriter()
        page = writer.add_blank_page(width=300, height=300)
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({
            NameObject('/F1'): DictionaryObject({NameObject('/Type'): NameObject('/Font'),
                NameObject('/Subtype'): NameObject('/Type1'), NameObject('/BaseFont'): NameObject('/Helvetica')})})})
        content = DecodedStreamObject()
        content.set_data(b'BT /F1 12 Tf 30 200 Td (Hello document) Tj ET')
        page[NameObject('/Contents')] = writer._add_object(content)
        stream = io.BytesIO()
        writer.write(stream)
        segment = parse_markdown('a.pdf', stream.getvalue())[0]
        self.assertEqual(segment['location'], 'page:1')
        self.assertIn('Hello document', segment['text'])
        writer.add_blank_page(width=300, height=300)
        stream = io.BytesIO()
        writer.write(stream)
        with self.assertRaises(AIError) as error:
            parse_markdown('scan.pdf', stream.getvalue())
        self.assertEqual(error.exception.code, 'ocr_required')

import io
import zipfile
from pathlib import PurePath

from defusedxml import ElementTree

from .conf import integer
from .errors import AIError


def extract_file(name, raw, max_chars=None):
    """校验文件大小和类型，提取文字及位置；不支持扫描件 OCR。"""
    if len(raw) > integer('MAX_FILE_BYTES', 10 * 1024 * 1024):
        raise AIError('file_too_large', '文件超过大小限制。')
    suffix = PurePath(name).suffix.lower()
    try:
        if suffix == '.txt':
            text = raw.decode('utf-8-sig')
            if '\x00' in text or raw.startswith((b'%PDF', b'PK')):
                raise ValueError
            segments = [{'location': 'text', 'text': text, 'scope': 'plain_text'}]
        elif suffix == '.pdf' and raw.startswith(b'%PDF-'):
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(raw), strict=True)
            if reader.is_encrypted:
                raise AIError('encrypted_file', '暂不支持加密文件。')
            if len(reader.pages) > integer('MAX_PDF_PAGES', 100):
                raise AIError('file_too_large', 'PDF 页数超过限制。')
            segments = []
            for page_number, page in enumerate(reader.pages, 1):
                stream = page.get_contents()
                if stream and len(stream.get_data()) > integer('MAX_FILE_BYTES', 10 * 1024 * 1024):
                    raise AIError('file_too_large', 'PDF 页面内容超过限制。')
                text = page.extract_text() or ''
                if not text.strip():
                    raise AIError('ocr_required', 'PDF 包含无文字页面，请先完成 OCR；本模块不提供 OCR。')
                segments.append({'location': 'page:' + str(page_number), 'text': text, 'scope': 'pdf_text_layer'})
        elif suffix == '.docx' and raw.startswith(b'PK'):
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                if sum(item.file_size for item in archive.infolist()) > integer('MAX_EXPANDED_BYTES', 30 * 1024 * 1024):
                    raise AIError('file_too_large', '文档解压大小超过限制。')
                if '[Content_Types].xml' not in archive.namelist():
                    raise ValueError
                tree = ElementTree.fromstring(archive.read('word/document.xml'))
                ns = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
                text = '\n'.join(''.join(p.itertext()) for p in tree.findall('.//w:p', ns))
                segments = [{'location': 'document', 'text': text, 'scope': 'docx_main_document_text'}]
        else:
            raise AIError('unsupported_file', '只支持 UTF-8 文本、文本型 PDF 和 DOCX；文件类型必须匹配。')
    except AIError:
        raise
    except Exception:
        raise AIError('invalid_file', '文件损坏、类型不匹配或无法解析。') from None
    text_length = sum(len(item['text']) for item in segments)
    if not text_length or not any(item['text'].strip() for item in segments):
        raise AIError('empty_file', '文件没有可分析的文字。')
    if text_length > (max_chars if max_chars is not None else integer('MAX_CONTEXT_CHARS', 30000)):
        raise AIError('context_too_large', '文件文字超过上下文限制，请缩小分析范围。')
    return segments

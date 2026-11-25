"""现有 Celery worker 本地调用 SDK 子进程，无额外常驻服务。"""
import json
import os
from pathlib import Path, PurePath
import subprocess
import sys
import tempfile

from ai.conf import integer, option
from ai.errors import AIError
from ai.files import extract_file


SDK_VERSION = '2.152.0'
MAX_RESULT_BYTES = 8 * 1024 * 1024


def validate_source(filename, raw):
    suffix = PurePath(filename).suffix.lower()
    if not raw or len(raw) > integer('MAX_FILE_BYTES', 10 * 1024 * 1024):
        raise AIError('file_too_large', '文件不能为空或超过大小限制。')
    if suffix == '.docx':
        extract_file(filename, raw, max_chars=100000)
    elif suffix == '.pdf' and raw.startswith(b'%PDF-'):
        from pypdf import PdfReader
        import io
        try:
            reader = PdfReader(io.BytesIO(raw), strict=True)
            if reader.is_encrypted:
                raise AIError('encrypted_file', '暂不支持加密文件。')
            if not 0 < len(reader.pages) <= integer('MAX_PDF_PAGES', 100):
                raise AIError('file_too_large', 'PDF 页数超过限制。')
            for page in reader.pages:
                content = page.get_contents()
                if content and len(content.get_data()) > integer('MAX_EXPANDED_BYTES', 30 * 1024 * 1024):
                    raise AIError('file_too_large', 'PDF 页面解压内容超过限制。')
        except AIError:
            raise
        except Exception:
            raise AIError('invalid_file', 'PDF 文件损坏或无法解析。') from None
    else:
        raise AIError('unsupported_file', 'Docling 入口当前仅支持 PDF 和 DOCX。')


def parse_document(filename, raw):
    validate_source(filename, raw)
    artifacts = str(option('DOCLING_ARTIFACTS_PATH', '/opt/docling/models'))
    if PurePath(filename).suffix.lower() == '.pdf' and (not artifacts or not Path(artifacts).is_dir()):
        raise AIError('docling_models_unavailable', 'PDF 解析需预先准备本地模型并配置 AI_DOCLING_ARTIFACTS_PATH。', 503)
    timeout = max(1, min(integer('DOCLING_TIMEOUT', 300), 1200))
    ocr = str(option('DOCLING_OCR', 'false')).lower() in ('true', '1', 'yes')
    threads = max(1, min(integer('DOCLING_THREADS', 2), 16))
    env = {**os.environ, 'OMP_NUM_THREADS': str(threads), 'TOKENIZERS_PARALLELISM': 'false',
           'HF_HUB_OFFLINE': '1', 'HF_HUB_DISABLE_TELEMETRY': '1',
           'PYTHONIOENCODING': 'utf-8', 'PYTHONUTF8': '1'}
    with tempfile.TemporaryDirectory(prefix='neopm-docling-') as directory, tempfile.TemporaryFile() as output:
        path = Path(directory) / ('source' + PurePath(filename).suffix.lower())
        path.write_bytes(raw)
        request = {'path': str(path), 'ocr': ocr, 'threads': threads,
                   'artifacts_path': artifacts,
                   'max_pages': integer('MAX_PDF_PAGES', 100), 'timeout': timeout}
        try:
            result = subprocess.run([sys.executable, '-m', 'ai.knowledge.docling_runner'],
                input=json.dumps(request).encode(), stdout=output, stderr=subprocess.DEVNULL,
                env=env, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            raise AIError('document_parse_timeout', '文档解析超时，请减少页数或稍后重试。', 503) from None
        output.seek(0)
        encoded = output.read(MAX_RESULT_BYTES + 1)
    if len(encoded) > MAX_RESULT_BYTES:
        raise AIError('knowledge_capacity', '文档结构化解析结果超过大小限制。')
    try:
        payload = json.loads(encoded)
    except (ValueError, UnicodeError):
        raise AIError('document_parse_failed', 'Docling 解析失败，请检查依赖、模型和文件。', 503) from None
    if not isinstance(payload, dict):
        raise AIError('document_parse_failed', 'Docling 返回的解析结果格式不正确。', 503)
    if result.returncode or payload.get('error'):
        code = payload.get('error')
        if code == 'docling_unavailable':
            raise AIError(code, '未安装 Docling SDK，请重新构建包含解析依赖的镜像。', 503)
        raise AIError('document_parse_failed', 'Docling 解析未完成，请检查本地模型配置或文件后重试。', 503)
    text = payload.get('markdown')
    if not isinstance(text, str) or not text.strip():
        raise AIError('empty_file', '文档没有解析出可检索的内容；扫描件请启用 OCR。')
    if len(text) > 100000:
        raise AIError('context_too_large', '解析后的 Markdown 超过知识文档长度限制。')
    return [{'location': 'document', 'text': text, 'format': 'markdown', 'scope': 'docling',
             'parser': 'docling-' + SDK_VERSION, 'structure': payload.get('structure', {})}]

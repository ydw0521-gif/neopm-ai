"""知识入库格式统一；只转换可读取结构，不通过模型补写文档。"""
import io
import re
import zipfile
from pathlib import PurePath

from defusedxml import ElementTree

from ai.errors import AIError
from ai.conf import option
from ai.files import extract_file


W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'


def text_of(element):
    pieces = []
    for node in element.iter():
        if node.tag == W + 't':
            pieces.append(node.text or '')
        elif node.tag == W + 'tab':
            pieces.append('\t')
        elif node.tag in (W + 'br', W + 'cr'):
            pieces.append('\n')
    return ''.join(pieces).strip()


def docx_markdown(raw):
    # 调用前 extract_file 已校验签名、解压预算和 XML 安全性。
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        document = ElementTree.fromstring(archive.read('word/document.xml'))
        styles = {}
        if 'word/styles.xml' in archive.namelist():
            root = ElementTree.fromstring(archive.read('word/styles.xml'))
            styles = {node.get(W + 'styleId'): node for node in root.findall(W + 'style')}

        def heading_level(properties):
            style_node = properties.find(W + 'pStyle') if properties is not None else None
            style_id = style_node.get(W + 'val') if style_node is not None else None
            outline = properties.find(W + 'outlineLvl') if properties is not None else None
            visited = set()
            while outline is None and style_id and style_id not in visited:
                visited.add(style_id)
                match = re.fullmatch(r'(?:Heading|标题)\s*([1-6])', style_id, re.I)
                if match:
                    return int(match[1])
                if style_id.lower() == 'title':
                    return 1
                style = styles.get(style_id)
                if style is None:
                    break
                outline = style.find(W + 'pPr/' + W + 'outlineLvl')
                parent = style.find(W + 'basedOn')
                style_id = parent.get(W + 'val') if parent is not None else None
            if outline is not None:
                value = outline.get(W + 'val', '')
                if value.isdigit() and int(value) < 9:
                    return min(6, int(value) + 1)
            return None

        numbering, abstracts = {}, {}
        if 'word/numbering.xml' in archive.namelist():
            root = ElementTree.fromstring(archive.read('word/numbering.xml'))
            abstracts = {n.get(W + 'abstractNumId'): n for n in root.findall(W + 'abstractNum')}
            for node in root.findall(W + 'num'):
                abstract = node.find(W + 'abstractNumId')
                if abstract is not None:
                    numbering[node.get(W + 'numId')] = abstract.get(W + 'val')

        blocks = []
        body = document.find(W + 'body')
        if body is None:
            raise ValueError('Missing document body')
        for node in body:
            if node.tag == W + 'p':
                text = text_of(node)
                if not text:
                    continue
                properties = node.find(W + 'pPr')
                level = heading_level(properties)
                prefix = '#' * level + ' ' if level else ''
                num = properties.find(W + 'numPr') if properties is not None else None
                if not level and num is not None:
                    num_id, indent = num.find(W + 'numId'), num.find(W + 'ilvl')
                    value = indent.get(W + 'val', '0') if indent is not None else '0'
                    depth = min(8, int(value)) if value.isdigit() else 0
                    abstract = abstracts.get(numbering.get(num_id.get(W + 'val'))) if num_id is not None else None
                    fmt = abstract.find(f'{W}lvl[@{W}ilvl="{depth}"]/{W}numFmt') if abstract is not None else None
                    marker = '- ' if fmt is None or fmt.get(W + 'val') == 'bullet' else '1. '
                    prefix = '  ' * depth + marker
                blocks.append(prefix + text)
            elif node.tag == W + 'tbl':
                rows = []
                for row in node.findall(W + 'tr'):
                    cells = []
                    for cell in row.findall(W + 'tc'):
                        value = '\n'.join(text_of(p) for p in cell.findall('.//' + W + 'p'))
                        span = cell.find(W + 'tcPr/' + W + 'gridSpan')
                        width = span.get(W + 'val', '1') if span is not None else '1'
                        cells.append(value.replace('\\', '\\\\').replace('|', '\\|').replace('\n', '<br>'))
                        if width.isdigit():
                            cells.extend([''] * (min(100, int(width)) - 1))
                    if cells:
                        rows.append(cells)
                if rows:
                    width = max(map(len, rows))
                    lines = ['| ' + ' | '.join(row + [''] * (width - len(row))) + ' |' for row in rows]
                    lines.insert(1, '| ' + ' | '.join(['---'] * width) + ' |')
                    blocks.append('\n'.join(lines))
        return '\n\n'.join(blocks)


def parse_markdown(filename, raw):
    """返回 Markdown 分段和原始页/文档定位，供现有切分器使用。"""
    suffix = PurePath(filename).suffix.lower()
    engine = option('KNOWLEDGE_PARSER', 'basic')
    if engine not in ('basic', 'docling'):
        raise AIError('invalid_parser', '知识解析器配置仅支持 basic 或 docling。', 503)
    if engine == 'docling' and suffix in ('.pdf', '.docx'):
        from .docling_adapter import parse_document
        return parse_document(filename, raw)
    name = filename[:-3] + '.txt' if suffix == '.md' else filename
    segments = extract_file(name, raw, max_chars=100000)
    if suffix == '.docx':
        try:
            segments = [{'location': 'document', 'text': docx_markdown(raw), 'scope': 'docx_markdown'}]
        except AIError:
            raise
        except Exception:
            raise AIError('invalid_file', 'Word 文档无法转换为 Markdown，请检查文件。') from None
    # Markdown/TXT 保留原有内容；PDF 保留页定位与可提取的段落。
    # 纯文本段落也是合法 Markdown，不推断没有结构依据的标题和表格。
    for segment in segments:
        segment['format'] = 'markdown'
    if sum(len(segment['text']) for segment in segments) > 100000:
        raise AIError('context_too_large', '转换后的 Markdown 超过知识文档长度限制。')
    if not any(segment['text'].strip() for segment in segments):
        raise AIError('empty_file', '文档没有可转换的文字。')
    return segments

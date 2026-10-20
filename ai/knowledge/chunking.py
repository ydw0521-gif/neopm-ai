"""先按章节/问题隔离，再在同一节内分段，避免相邻问答污染检索。"""
import re

from ai.errors import AIError
from .configuration import normalize_config, compile_pattern, REGEX_TIMEOUT


HEADING = re.compile(r'^ {0,3}(#{1,6})[ \t]+(.+?)[ \t]*$')
FENCE = re.compile(r'^ {0,3}(`{3,}|~{3,})(.*)$')
RULE = re.compile(r'^ {0,3}(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})$')
QUESTION = re.compile(r'[？?]|怎么办|怎么|如何|为什么|是否|能否')
# 无问号的故障标题也可能带有这些答案字段，不能把字段当成新问题。
ANSWER_FIELDS = {
    '问题说明', '问题描述', '问题现象', '错误信息', '原因', '原因分析',
    '处理方法', '处理建议', '处理步骤', '解决方法', '解决方案', '解决步骤',
    '操作步骤', '注意事项', '适用单据', '适用范围', '前置条件', '转人工条件',
    '说明', '示例', '补充说明',
}


def _sections(text, heading_level=None):
    """返回正文原始范围和标题路径；代码块中的标题、分隔线不参与切分。"""
    headings = []
    start = offset = 0
    fence = None
    for line in text.splitlines(keepends=True):
        value = line.rstrip('\r\n')
        marker = FENCE.match(value)
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= fence[1] and not marker[2].strip():
                fence = None
        elif marker:
            fence = (marker[1][0], len(marker[1]))
        else:
            heading = HEADING.match(value)
            if heading:
                level = len(heading[1])
                title = re.sub(r'[ \t]+#+[ \t]*$', '', heading[2]).strip()
                parent_question = bool(headings and QUESTION.search(headings[-1][2]))
                detail = (level > heading_level) if heading_level is not None else bool(
                    headings and headings[-1][0] < level and (
                        title in ANSWER_FIELDS or level >= 3 and parent_question and not QUESTION.search(title)))
                if not detail:
                    yield start, offset, [item[1] for item in headings]
                    while headings and headings[-1][0] >= level:
                        headings.pop()
                    headings.append((level, value.strip(), title))
                    start = offset + len(line)
            elif heading_level is None and RULE.fullmatch(value):
                yield start, offset, [item[1] for item in headings]
                start = offset + len(line)
        offset += len(line)
    yield start, len(text), [item[1] for item in headings]


def _content_bounds(text, start, end):
    """仅去掉首尾空白；分隔线已由解析器处理，不能误删代码块中的行。"""
    raw = text[start:end]
    return start + len(raw) - len(raw.lstrip()), end - len(raw) + len(raw.rstrip())


def _configured_sections(text, config, stats):
    mode = config['mode']
    if mode in ('auto', 'markdown'):
        yield from _sections(text, config.get('heading_level'))
        return
    expression = (compile_pattern(config['pattern']) if mode == 'regex' else re.compile(
        '|'.join(re.escape(item) for item in sorted(config['separators'], key=len, reverse=True))))
    start = 0
    try:
        matches = expression.finditer(text, timeout=REGEX_TIMEOUT) if mode == 'regex' else expression.finditer(text)
        for match in matches:
            if match.start() == match.end():
                raise AIError('invalid_chunking_config', '正则分隔符匹配到了空字符串，请修改表达式。')
            stats['boundary_count'] += 1
            yield start, match.start(), []
            start = match.start() if config['keep_separator'] else match.end()
        yield start, len(text), []
    except TimeoutError:
        raise AIError('invalid_chunking_config', '正则表达式执行超时，请简化表达式。') from None


def split_segments(segments, config=None, *, stats=None):
    """短问题保持完整；长问题重复标题并只在本问题内保留少量重叠。"""
    config = normalize_config(config)
    stats = stats if stats is not None else {}
    stats['boundary_count'] = 0
    chunks = []
    for segment in segments:
        text = segment['text']
        for section_start, section_end, headings in _configured_sections(text, config, stats):
            start, end = _content_bounds(text, section_start, section_end)
            prefix = '\n'.join(headings) + '\n\n' if headings else ''
            if len(prefix) >= config['chunk_size']:
                raise AIError('knowledge_capacity', '文档标题路径过长，请缩短标题后重试。')
            # 标题也计入长度预算；游标至少前进一个字符。
            budget = config['chunk_size'] - len(prefix)
            overlap = min(config['chunk_overlap'], budget // 2)
            while start < end:
                stop = min(start + budget, end)
                if stop < end:
                    floor = start + max(1, budget // 2)
                    for separator in ('\n\n', '\n', '。', '！', '？', '；', '. '):
                        boundary = text.rfind(separator, floor, stop)
                        if boundary >= floor:
                            stop = boundary + len(separator)
                            break
                raw = text[start:stop]
                value = raw.strip()
                if value:
                    offset = start + len(raw) - len(raw.lstrip())
                    chunks.append({'location': segment['location'] + ':' + str(offset), 'text': prefix + value})
                    if len(chunks) > 250:
                        raise AIError('knowledge_capacity', '文档分段超过250段，请拆分文件。')
                if stop >= end:
                    break
                start = max(start + 1, stop - overlap)
    if not chunks:
        raise AIError('empty_file', '文档没有可检索文字。')
    return chunks

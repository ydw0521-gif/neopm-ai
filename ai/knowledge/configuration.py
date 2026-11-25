"""知识库切分配置校验与文档版本指纹。"""
import hashlib
import json

import regex

from ai.errors import AIError
from ai.conf import option


ENGINE_REVISION = '4-docling-sdk'
DEFAULT_CONFIG = {'mode': 'auto', 'chunk_size': 700, 'chunk_overlap': 80}
FIELDS = {'mode', 'chunk_size', 'chunk_overlap', 'heading_level', 'separators', 'pattern', 'keep_separator'}
REGEX_TIMEOUT = 0.1


def invalid(message):
    raise AIError('invalid_chunking_config', message)


def compile_pattern(pattern):
    """使用可超时的正则引擎，避免复杂表达式长时间占用摄取或预览进程。"""
    try:
        expression = regex.compile(pattern, regex.MULTILINE)
        if expression.search('', timeout=REGEX_TIMEOUT) is not None:
            invalid('正则分隔符不能匹配空字符串。')
        return expression
    except (regex.error, OverflowError):
        invalid('正则表达式格式无效，请检查后重试。')
    except TimeoutError:
        invalid('正则表达式执行超时，请简化表达式。')


def normalize_config(value=None):
    """只保留当前模式的有效参数，避免无关表单值改变版本去重结果。"""
    value = {} if value is None else value
    if not isinstance(value, dict) or set(value) - FIELDS:
        invalid('切分规则必须是对象，且只能包含支持的配置项。')
    config = {**DEFAULT_CONFIG, **value}
    mode, size, overlap = (config[key] for key in ('mode', 'chunk_size', 'chunk_overlap'))
    if mode not in ('auto', 'markdown', 'delimiter', 'regex'):
        invalid('不支持的切分方式。')
    if type(size) is not int or not 100 <= size <= 4000:
        invalid('片段长度需为100–4000之间的整数。')
    if type(overlap) is not int or not 0 <= overlap <= min(500, size // 2):
        invalid('重叠长度需为0–500之间的整数，且不超过片段长度的一半。')
    result = {'mode': mode, 'chunk_size': size, 'chunk_overlap': overlap}
    if mode == 'markdown':
        level = config.get('heading_level', 2)
        if type(level) is not int or not 1 <= level <= 6:
            invalid('Markdown 标题层级需为1–6。')
        result['heading_level'] = level
    if mode in ('delimiter', 'regex'):
        keep = config.get('keep_separator', True)
        if type(keep) is not bool:
            invalid('保留分隔符需为布尔值。')
        result['keep_separator'] = keep
    if mode == 'delimiter':
        separators = config.get('separators')
        if not isinstance(separators, list) or not 1 <= len(separators) <= 10:
            invalid('请填写1–10个固定分隔符。')
        if any(not isinstance(item, str) or not 1 <= len(item) <= 100 for item in separators):
            invalid('每个分隔符需为1–100个字符，不能为空。')
        result['separators'] = sorted(set(separators))
    if mode == 'regex':
        pattern = config.get('pattern')
        if not isinstance(pattern, str) or not 1 <= len(pattern) <= 300:
            invalid('正则分隔符需为1–300个字符。')
        compile_pattern(pattern)
        result['pattern'] = pattern
    return result


def config_fingerprint(config):
    value = {'engine': ENGINE_REVISION, 'config': normalize_config(config),
             'parser': str(option('KNOWLEDGE_PARSER', 'basic')),
             'docling': '2.152.0', 'ocr': str(option('DOCLING_OCR', 'false')).lower() in ('true', '1', 'yes')}
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()

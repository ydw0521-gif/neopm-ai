"""仅规范可明确识别的合同 JSON 包装，不补写或推测提取结果。"""
import json
import re


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON key')
        result[key] = value
    return result


def reject_constant(value):
    raise ValueError('Non-JSON constant')


def parse_output(content):
    if not isinstance(content, str):
        raise ValueError('Expected JSON text')
    text = content.strip().lstrip('\ufeff').strip()
    fence = re.fullmatch(r'```(?:json)?[ \t]*\r?\n([\s\S]*?)\r?\n```', text, re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    decoder = json.JSONDecoder(object_pairs_hook=unique_object, parse_constant=reject_constant)
    try:
        return decoder.decode(text)
    except json.JSONDecodeError:
        # 已观察到完整结果后错误附带 ,"sources":[...]}。只能忽略这一种
        # 可完整解析的输入副本，不接受任意尾随说明、第二份结果或截断。
        output, end = decoder.raw_decode(text)
        suffix = text[end:].lstrip()
        if (not isinstance(output, dict) or not isinstance(output.get('fields'), dict)
                or not suffix.startswith(',')):
            raise ValueError('Unrecognized JSON envelope') from None
        extra = decoder.decode('{' + suffix[1:])
        if (set(extra) != {'sources'} or not isinstance(extra['sources'], list)
                or not all(isinstance(source, dict) for source in extra['sources'])):
            raise ValueError('Unrecognized JSON suffix')
        # 不将模型回传的资料用作引用依据；调用方继续使用任务保存的 sources。
        return output

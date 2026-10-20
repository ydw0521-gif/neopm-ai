"""首版精确向量检索；PostgreSQL 使用原生 pgvector，SQLite 仅供本地小库。"""
import json
import math
import re
from django.db import connection
from ai.conf import integer
from ai.errors import AIError
from ai.security import decrypt

# 参数化之前写死在检索里的取值；新建的知识库沿用，因此默认行为不变。
DEFAULTS = {'top_k': 6, 'semantic_threshold': 0.30, 'lexical_threshold': 0.35, 'semantic_weight': 0.70}
RETRIEVAL_FIELDS = tuple(DEFAULTS)


def validate_vectors(vectors, count, dimensions):
    if not isinstance(vectors, list) or len(vectors) != count:
        raise AIError('invalid_embedding', '向量响应数量不匹配。', 502)
    for vector in vectors:
        if (not isinstance(vector, list) or len(vector) != dimensions or
            any(type(value) not in (int, float) or not math.isfinite(value) or abs(value) > 10**12 for value in vector) or
            not any(vector)):
            raise AIError('invalid_embedding', '向量维度、数值或长度无效。', 502)
    return vectors


def store(chunk):
    if connection.vendor == 'postgresql':
        with connection.cursor() as cursor:
            cursor.execute('INSERT INTO ai_knowledge_vector (chunk_id, embedding) VALUES (%s, %s::vector)',
                           [str(chunk.pk), json.dumps(chunk.embedding)])


def candidates(queryset, vector):
    maximum = integer('KNOWLEDGE_MAX_SEARCH_CHUNKS', 10000)
    if queryset.count() > maximum:
        raise AIError('knowledge_capacity', '知识库检索范围超过首版容量，请缩小知识库范围。', 503)
    rows = list(queryset)
    if connection.vendor == 'postgresql' and rows:
        # 范围已由可信查询计算，查询内限制授权片段，禁止先全库 top-k 再删越权结果。
        with connection.cursor() as cursor:
            placeholders = ','.join(['%s'] * len(rows))
            cursor.execute('SELECT chunk_id, 1 - (embedding <=> %s::vector) FROM ai_knowledge_vector '
                           'WHERE chunk_id IN (' + placeholders + ')',
                           [json.dumps(vector)] + [str(row.pk) for row in rows])
            scores = {str(pk): float(score) for pk, score in cursor.fetchall()}
    else:
        norm = math.sqrt(sum(value * value for value in vector))
        scores = {str(row.pk): sum(a*b for a, b in zip(vector, row.embedding)) /
                  (norm * math.sqrt(sum(value*value for value in row.embedding))) for row in rows}
    return [(row, scores[str(row.pk)]) for row in rows if str(row.pk) in scores]


def lexical(query, text):
    """英文词及中文二元组，避免依赖 PostgreSQL 默认英文分词。"""
    def tokens(value):
        value = value.lower()
        result = set(re.findall(r'[a-z0-9_]+', value))
        for segment in re.findall(r'[\u4e00-\u9fff]+', value):
            result.update(segment[i:i+2] for i in range(max(1, len(segment)-1)))
        return result
    wanted, actual = tokens(query), tokens(text)
    return len(wanted & actual) / len(wanted) if wanted else 0


def ranked(queryset, vector, query, bases):
    """按各知识库自身的阈值过滤候选片段；bases 以库标识索引该库的检索参数。"""
    rows = candidates(queryset, vector)
    weighted = []
    for row, semantic in rows:
        params = bases[str(row.version.document.base_id)]
        keyword = lexical(query, decrypt(row.encrypted_text))
        # 无可靠命中时返回空，不把任意 top-k 都当成答案依据。
        if semantic >= params['semantic_threshold'] or keyword >= params['lexical_threshold']:
            weighted.append((row, params['semantic_weight'] * semantic + (1 - params['semantic_weight']) * keyword))
    return sorted(weighted, key=lambda item: item[1], reverse=True)

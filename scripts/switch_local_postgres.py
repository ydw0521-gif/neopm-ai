"""一次性迁移本机 AI SQLite 到已准备的专用 PostgreSQL；不调用外部模型。"""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import sqlite3
import sys


ROOT = Path(__file__).resolve().parent.parent
DIRECTORY = ROOT / '.local/postgres-migration'
MANIFEST = DIRECTORY / 'migration.json'
CONNECTION = DIRECTORY / 'connection.json'
EXCLUDES = ['contenttypes', 'auth.permission']


def parameters():
    result = json.loads(CONNECTION.read_text(encoding='utf-8'))
    assert (result['HOST'], str(result['PORT']), result['NAME'], result['USER']) == (
        '127.0.0.1', '5434', 'neopm_ai', 'neopm_ai'), 'Unexpected database target.'
    return result


def setup(database):
    sys.path.insert(0, str(ROOT))
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
    os.environ['AGNO_TELEMETRY'] = 'false'
    from django.conf import settings
    settings.DATABASES = {'default': database}
    settings.LOGGING = {}
    settings.OPS_LOG_ENABLED = False
    logging.disable(logging.CRITICAL)
    import django
    django.setup()


def export_fixture(path):
    from django.core.management import call_command
    call_command('dumpdata', exclude=EXCLUDES, use_natural_foreign_keys=True, use_base_manager=True,
                 output=str(path), verbosity=0, stdout=io.StringIO())


def signatures(path):
    from django.apps import apps
    grouped = defaultdict(list)
    for row in json.loads(path.read_text(encoding='utf-8')):
        model = apps.get_model(row['model'])
        for field in model._meta.many_to_many:
            if field.name in row['fields']:
                row['fields'][field.name] = sorted(row['fields'][field.name], key=lambda value: json.dumps(value, sort_keys=True))
        grouped[row['model']].append(row)
    result = {}
    for label, rows in grouped.items():
        rows.sort(key=lambda item: str(item['pk']))
        encoded = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        result[label] = {'count': len(rows), 'sha256': hashlib.sha256(encoded.encode()).hexdigest()}
    return result


def permissions_signature():
    from django.contrib.auth.models import Permission
    rows = list(Permission.objects.order_by('content_type__app_label', 'content_type__model', 'codename').values_list(
        'content_type__app_label', 'content_type__model', 'codename', 'name'))
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode()).hexdigest()


def restore_timestamps(snapshot):
    """Django JSON fixture 日期精度只有毫秒，从源快照恢复数据库原有的微秒。"""
    from django.apps import apps
    from django.db import connection, models, transaction
    quote = connection.ops.quote_name
    with sqlite3.connect('file:' + Path(snapshot).as_posix() + '?mode=ro', uri=True) as source, transaction.atomic():
        for model in apps.get_models():
            fields = [field for field in model._meta.local_fields if isinstance(field, models.DateTimeField)]
            if not fields:
                continue
            columns = [model._meta.pk.column] + [field.column for field in fields]
            select = 'SELECT ' + ','.join('"' + column + '"' for column in columns) + ' FROM "' + model._meta.db_table + '"'
            rows = source.execute(select).fetchall()
            values = []
            for row in rows:
                dates = [datetime.fromisoformat(value).replace(tzinfo=timezone.utc) if value is not None else None for value in row[1:]]
                values.append(dates + [row[0]])
            statement = ('UPDATE ' + quote(model._meta.db_table) + ' SET ' +
                         ','.join(quote(field.column) + '=%s' for field in fields) +
                         ' WHERE ' + quote(model._meta.pk.column) + '=%s')
            with connection.cursor() as cursor:
                cursor.executemany(statement, values)


def source():
    assert not MANIFEST.exists(), 'Source snapshot already exists; inspect current migration state.'
    stamp = datetime.now().strftime('%Y%m%dT%H%M%S')
    snapshot = DIRECTORY / ('source-' + stamp + '.sqlite3')
    with sqlite3.connect(str(ROOT / '.local/ai.sqlite3'), timeout=30) as original:
        for table in ('ai_knowledge_version', 'ai_analysis_task'):
            count = original.execute('SELECT COUNT(*) FROM ' + table + ' WHERE status IN (?,?,?,?)',
                                     ('queued', 'pending', 'running', 'cancelling')).fetchone()[0]
            assert not count, 'Active tasks must finish before migrating.'
        with sqlite3.connect(str(snapshot)) as backup:
            original.backup(backup)
    private = ROOT / '.local/settings.json'
    settings_backup = DIRECTORY / ('settings-' + stamp + '.json')
    settings_backup.write_bytes(private.read_bytes())
    setup({'ENGINE': 'config.sqlite_backend', 'NAME': snapshot, 'OPTIONS': {'timeout': 30}})
    fixture = DIRECTORY / 'source.json'
    export_fixture(fixture)
    state = {'snapshot': str(snapshot), 'settings_backup': str(settings_backup), 'source_fixture': str(fixture),
             'source': signatures(fixture), 'permissions': permissions_signature(), 'stage': 'exported'}
    MANIFEST.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'stage': state['stage'], 'models': len(state['source']),
                      'rows': sum(item['count'] for item in state['source'].values())}))


def target():
    from contextlib import ExitStack
    from unittest.mock import patch
    state = json.loads(MANIFEST.read_text(encoding='utf-8'))
    assert state['stage'] == 'exported', 'Import is permitted only once after source export.'
    setup(parameters())
    from django.apps import apps
    from django.core.management import call_command
    from django.db import connection, transaction
    assert connection.vendor == 'postgresql'
    with connection.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'")
        assert cursor.fetchone()[0] == 0, 'AI target database is not empty; refusing to overwrite it.'
    # 数据迁移期间禁止模型/Redis 网络调用；数据库连接由 libpq 直连本机。
    with ExitStack() as stack:
        stack.enter_context(patch('socket.socket.connect', side_effect=AssertionError('Network prohibited during migration')))
        stack.enter_context(patch('socket.create_connection', side_effect=AssertionError('Network prohibited during migration')))
        call_command('migrate', interactive=False, verbosity=0, stdout=io.StringIO())
        for model in apps.get_models():
            if model._meta.app_label == 'contenttypes' or model._meta.label_lower == 'auth.permission':
                continue
            assert not model._base_manager.exists(), 'Unexpected seeded application data in fresh target.'
        call_command('loaddata', state['source_fixture'], verbosity=0, stdout=io.StringIO())
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute('INSERT INTO ai_knowledge_vector (chunk_id,embedding) '
                           'SELECT id,embedding::text::vector FROM ai_knowledge_chunk')
            connection.check_constraints()
    state['stage'] = 'imported'
    MANIFEST.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
    verify(already_configured=True)


def verify(already_configured=False):
    state = json.loads(MANIFEST.read_text(encoding='utf-8'))
    assert state['stage'] in ('exported', 'imported'), 'Unexpected transfer state for verification.'
    if not already_configured:
        setup(parameters())
    from django.db import connection
    assert connection.vendor == 'postgresql'
    restore_timestamps(state['snapshot'])
    exported = DIRECTORY / 'target.json'
    export_fixture(exported)
    actual = signatures(exported)
    mismatches = sorted(label for label in set(actual) | set(state['source']) if actual.get(label) != state['source'].get(label))
    assert not mismatches, 'Model data differ after transfer: ' + ','.join(mismatches)
    assert permissions_signature() == state['permissions'], 'Permission definitions differ.'
    from ai.knowledge import index, services
    from ai.knowledge.models import KnowledgeChunk, KnowledgeDocument, KnowledgeVersion
    from ai.models import ModelConfiguration
    from ai.security import decrypt
    decrypted_credentials = sum(bool(decrypt(config.encrypted_api_key)) for config in ModelConfiguration.objects.exclude(encrypted_api_key=''))
    visible = services.visible(1)
    first = visible.first()
    if first:
        hits = index.candidates(visible.filter(version__embedding_id=first.version.embedding_id), first.embedding)
        assert any(chunk.pk == first.pk and abs(score - 1.0) < 1e-5 for chunk, score in hits)
    with connection.cursor() as cursor:
        cursor.execute('SELECT COUNT(*) FROM ai_knowledge_vector')
        vectors = cursor.fetchone()[0]
        cursor.execute("SELECT extversion FROM pg_extension WHERE extname='vector'")
        vector_version = cursor.fetchone()[0]
    assert vectors == KnowledgeChunk.objects.count()
    state.update(stage='verified', target=actual, vector_count=vectors, vector_version=vector_version,
                 credentials_decryptable=decrypted_credentials, published_documents=KnowledgeDocument.objects.filter(
                     published_version__isnull=False, is_deleted=False).count(),
                 knowledge_versions=KnowledgeVersion.objects.count())
    MANIFEST.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({key: state[key] for key in ('stage', 'vector_count', 'vector_version', 'credentials_decryptable',
                                                 'published_documents', 'knowledge_versions')}, ensure_ascii=False))
    print('All model counts, PKs, field values, encrypted credentials and permission definitions match; native vector retrieval passed.')


def activate():
    state = json.loads(MANIFEST.read_text(encoding='utf-8'))
    assert state['stage'] == 'verified', 'Data must be verified before activating PostgreSQL.'
    target = parameters()
    path = ROOT / '.local/settings.json'
    before = path.read_bytes()
    assert before == Path(state['settings_backup']).read_bytes(), 'Runtime settings changed during transfer; review first.'
    value = json.loads(before)
    for key in ('HOST', 'PORT', 'NAME', 'USER', 'PASSWORD'):
        value['DB_' + key] = target[key]
    value['DB_ENGINE'] = 'postgresql'
    temporary = path.with_suffix('.json.postgres.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)
    state['stage'] = 'activated'
    MANIFEST.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
    print('PostgreSQL runtime configuration activated; Django/Fernet keys retained; restart Web/Worker to load it.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=['source', 'target', 'verify', 'activate'])
    phase = parser.parse_args().phase
    globals()[phase]()


if __name__ == '__main__':
    main()

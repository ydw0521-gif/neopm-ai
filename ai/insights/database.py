"""Short-lived, read-only PostgreSQL connections. Never return driver errors or credentials."""
from contextlib import contextmanager
import datetime
import decimal
import json
import math
import psycopg2
from psycopg2 import sql
from ai.errors import AIError
from ai.security import decrypt


@contextmanager
def connect(source, password=None, timeout_seconds=10):
    connection = None
    try:
        connection = psycopg2.connect(host=source.host, port=source.port, dbname=source.database,
            user=source.username, password=password if password is not None else decrypt(source.encrypted_password),
            sslmode=source.sslmode, connect_timeout=5, application_name='neopm-insights',
            options=f'-c statement_timeout={int(timeout_seconds) * 1000} -c lock_timeout=1000 -c idle_in_transaction_session_timeout=15000 -c default_transaction_read_only=on')
        connection.set_session(readonly=True)
        with connection.cursor() as cursor:
            # All business tables are schema-qualified by the validator. Keep
            # function/operator resolution away from user-defined functions.
            cursor.execute('SET LOCAL search_path TO pg_catalog')
        yield connection
    except psycopg2.Error as error:
        if error.pgcode == '57014':
            raise AIError('query_timeout', f'查询超过{timeout_seconds}秒，请缩小时间或数据范围，或调整超时时间。', 504) from None
        raise AIError('data_connection_failed', '数据库连接或查询失败，请检查连接、只读账号、表结构和查询条件。') from None
    finally:
        if connection is not None:
            connection.rollback()
            connection.close()


def schemas(source, password=None):
    with connect(source, password) as connection, connection.cursor() as cursor:
        cursor.execute("SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg_%' AND nspname <> 'information_schema' AND has_schema_privilege(oid,'USAGE') ORDER BY nspname")
        return [row[0] for row in cursor.fetchall()]


def _tables(cursor, source, names=None):
    statement = """SELECT c.oid, c.relname, coalesce(obj_description(c.oid),'')
      FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
      WHERE n.nspname=%s AND c.relkind IN ('r','p') AND has_table_privilege(c.oid,'SELECT')"""
    params = [source.schema]
    if names is not None:
        statement += ' AND c.relname = ANY(%s)'
        params.append(names)
    cursor.execute(statement + ' ORDER BY c.relname', params)
    return cursor.fetchall()


def table_catalog(source):
    """List selectable tables without loading their columns or business rows."""
    with connect(source) as connection, connection.cursor() as cursor:
        return [{'name': name, 'description': comment[:1000]}
                for _, name, comment in _tables(cursor, source)]


def metadata(source, names=None):
    with connect(source) as connection, connection.cursor() as cursor:
        tables = _tables(cursor, source, names)
        if names is not None and {row[1] for row in tables} != set(names):
            raise AIError('invalid_metadata', '所选表不存在或没有读取权限，请刷新表列表。')
        if not tables:
            return []
        # Fetch catalog data in batches rather than two queries per table.
        oids = [row[0] for row in tables]
        cursor.execute("""SELECT a.attrelid, a.attname, format_type(a.atttypid,a.atttypmod),
          coalesce(col_description(a.attrelid,a.attnum),'') FROM pg_attribute a
          WHERE a.attrelid = ANY(%s::oid[]) AND a.attnum>0 AND NOT a.attisdropped
          ORDER BY a.attrelid, a.attnum""", [oids])
        columns_by_table = {}
        for oid, name, typ, comment in cursor.fetchall():
            columns_by_table.setdefault(oid, []).append((name, typ, comment))
        cursor.execute("""SELECT con.conrelid, pg_get_constraintdef(con.oid)
          FROM pg_constraint con WHERE con.conrelid = ANY(%s::oid[])
          AND con.contype IN ('p','f') ORDER BY con.conrelid, con.conname""", [oids])
        relations = {}
        for oid, definition in cursor.fetchall():
            relations.setdefault(oid, []).append(definition)
        old = {item['name']: item for item in source.metadata}
        result = []
        for oid, name, comment in tables:
            columns = columns_by_table.get(oid, [])
            previous = old.get(name, {})
            notes = {col['name']: col.get('description','') for col in previous.get('columns',[])}
            result.append({'name':name,'description':previous.get('description',comment)[:1000],
                'enabled':previous.get('enabled',True),'relations':relations.get(oid, []),
                'columns':[{'name':col,'type':typ,'description':notes.get(col,desc)[:500]} for col,typ,desc in columns]})
        return result


def cell(value):
    if value is None or isinstance(value, (bool,int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (datetime.datetime,datetime.date,datetime.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return str(value)  # Preserve currency precision.
    if isinstance(value, (bytes,memoryview)):
        return '[二进制数据]'
    text=str(value)
    return text if len(text)<=2000 else text[:2000]+'…[内容已截断]'


def execute(source, statement, maximum=200, max_columns=60, timeout_seconds=10):
    with connect(source, timeout_seconds=timeout_seconds) as connection, connection.cursor() as cursor:
        cursor.execute(statement)
        columns = [item.name for item in cursor.description]
        if len(columns)>max_columns:
            raise AIError('result_capacity',f'返回列超过{max_columns}列，请明确所需字段或调整最大返回列数。')
        rows, size, truncated = [], 0, False
        for row in cursor.fetchmany(maximum+1):
            if len(rows)>=maximum:
                truncated=True;break
            values=[cell(value) for value in row]
            if any(isinstance(value,str) and value.endswith('…[内容已截断]') for value in values):truncated=True
            size+=len(json.dumps(values,ensure_ascii=False).encode())
            if size>250000:
                truncated=True;break
            rows.append(values)
        return {'columns':columns,'rows':rows,'truncated':truncated,'row_count':len(rows)}

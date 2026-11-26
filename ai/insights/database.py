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
def connect(source, password=None):
    connection = None
    try:
        connection = psycopg2.connect(host=source.host, port=source.port, dbname=source.database,
            user=source.username, password=password if password is not None else decrypt(source.encrypted_password),
            sslmode=source.sslmode, connect_timeout=5, application_name='neopm-insights',
            options='-c statement_timeout=10000 -c lock_timeout=1000 -c idle_in_transaction_session_timeout=15000 -c default_transaction_read_only=on')
        connection.set_session(readonly=True)
        with connection.cursor() as cursor:
            # All business tables are schema-qualified by the validator. Keep
            # function/operator resolution away from user-defined functions.
            cursor.execute('SET LOCAL search_path TO pg_catalog')
        yield connection
    except psycopg2.Error as error:
        if error.pgcode == '57014':
            raise AIError('query_timeout', '查询超过10秒，请缩小时间或数据范围。', 504) from None
        raise AIError('data_connection_failed', '数据库连接或查询失败，请检查连接、只读账号、表结构和查询条件。') from None
    finally:
        if connection is not None:
            connection.rollback()
            connection.close()


def schemas(source, password=None):
    with connect(source, password) as connection, connection.cursor() as cursor:
        cursor.execute("SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg_%' AND nspname <> 'information_schema' AND has_schema_privilege(oid,'USAGE') ORDER BY nspname")
        return [row[0] for row in cursor.fetchall()]


def metadata(source):
    with connect(source) as connection, connection.cursor() as cursor:
        cursor.execute("""SELECT c.relname, coalesce(obj_description(c.oid),'')
          FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
          WHERE n.nspname=%s AND c.relkind IN ('r','p') AND has_table_privilege(c.oid,'SELECT')
          ORDER BY c.relname LIMIT 201""", [source.schema])
        tables = cursor.fetchall()
        if len(tables) > 200:
            raise AIError('metadata_capacity', '首版每个数据源最多200张表，请选择更小的 Schema。')
        old = {item['name']: item for item in source.metadata}
        result = []
        total = 0
        for name, comment in tables:
            cursor.execute("""SELECT a.attname, format_type(a.atttypid,a.atttypmod),
              coalesce(col_description(a.attrelid,a.attnum),'') FROM pg_attribute a
              JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace
              WHERE n.nspname=%s AND c.relname=%s AND a.attnum>0 AND NOT a.attisdropped ORDER BY a.attnum""", [source.schema, name])
            columns = cursor.fetchall(); total += len(columns)
            if total > 3000:
                raise AIError('metadata_capacity', '字段数量超过3000，请缩小数据源范围。')
            previous = old.get(name, {})
            notes = {col['name']: col.get('description','') for col in previous.get('columns',[])}
            cursor.execute("""SELECT pg_get_constraintdef(con.oid) FROM pg_constraint con
              JOIN pg_class c ON c.oid=con.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace
              WHERE n.nspname=%s AND c.relname=%s AND con.contype IN ('p','f')""", [source.schema,name])
            result.append({'name':name,'description':previous.get('description',comment)[:1000],
                'enabled':previous.get('enabled',True),'relations':[row[0] for row in cursor.fetchall()],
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


def execute(source, statement, maximum=200):
    with connect(source) as connection, connection.cursor() as cursor:
        cursor.execute(statement)
        columns = [item.name for item in cursor.description]
        if len(columns)>60:
            raise AIError('result_capacity','返回列超过60列，请明确所需字段。')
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

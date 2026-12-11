"""Conservative PostgreSQL AST validation. The database must also use a read-only role."""
import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope
from ai.errors import AIError

# Ordinary query functions need no registration, including SQLGlot's normalized
# function names. This denylist supplements, rather than replaces, the read-only
# role/transaction and pg_catalog-only search_path in database.connect(). Keep
# qualified functions forbidden so public/extension functions cannot bypass it.
BLOCKED_FUNCTIONS = {
    'SET_CONFIG', 'NEXTVAL', 'SETVAL',
    'DBLINK', 'LOREAD', 'LOWRITE', 'LO_OPEN', 'LO_CLOSE', 'LO_CREAT',
    'LO_CREATE', 'LO_UNLINK', 'LO_IMPORT', 'LO_EXPORT', 'LO_FROM_BYTEA',
    'LO_GET', 'LO_PUT', 'LO_LSEEK', 'LO_LSEEK64', 'LO_TELL', 'LO_TELL64',
    'LO_TRUNCATE', 'LO_TRUNCATE64',
    'PG_CANCEL_BACKEND', 'PG_TERMINATE_BACKEND', 'PG_RELOAD_CONF', 'PG_NOTIFY',
    'PG_ROTATE_LOGFILE', 'PG_PROMOTE', 'PG_SWITCH_WAL', 'PG_SWITCH_XLOG',
    'PG_CREATE_RESTORE_POINT', 'PG_EXPORT_SNAPSHOT',
    'PG_LOG_BACKEND_MEMORY_CONTEXTS', 'PG_LOG_STANDBY_SNAPSHOT',
}
BLOCKED_FUNCTION_PREFIXES = (
    'DBLINK_', 'PG_SLEEP', 'PG_ADVISORY_', 'PG_TRY_ADVISORY_',
    'PG_READ_', 'PG_WRITE_', 'PG_LS_', 'PG_STAT_FILE',
    'PG_FILE_', 'PG_LOGDIR_', 'PG_BACKUP_', 'PG_START_BACKUP', 'PG_STOP_BACKUP',
    'PG_WAL_REPLAY_', 'PG_XLOG_REPLAY_', 'PG_REPLICATION_',
    'PG_CREATE_', 'PG_DROP_', 'PG_COPY_', 'PG_SYNC_', 'PG_REPLSLOT_',
    'PG_LOGICAL_', 'PG_STAT_RESET', 'PG_REWIND_',
    # These execute SQL strings or read relations outside the AST table checks.
    'QUERY_TO_', 'TABLE_TO_', 'SCHEMA_TO_', 'DATABASE_TO_', 'CURSOR_TO_',
)
SAFE_TYPES = {'INT','BIGINT','SMALLINT','DECIMAL','FLOAT','DOUBLE','BOOLEAN','TEXT','VARCHAR','CHAR','DATE','TIMESTAMP','TIMESTAMPTZ','TIME','INTERVAL'}


def validate(statement, source, maximum=200):
    def reject():
        raise AIError('unsafe_sql', '查询包含未支持的语句、函数或表，请换一种方式提问。')
    if not isinstance(statement, str) or not 1 <= len(statement) <= 20000:
        reject()
    try:
        expressions = sqlglot.parse(statement, read='postgres')
        if len(expressions) != 1 or not isinstance(expressions[0], (exp.Select, exp.Union, exp.Intersect, exp.Except)):
            reject()
        root = expressions[0]
        # Data-modifying CTEs, SELECT INTO, locks, recursive queries and qualified
        # functions are excluded even when nested in a SELECT.
        forbidden = {'insert','update','delete','merge','create','drop','alter','command','copy','into','lock','transaction','grant','revoke','parameter','sessionparameter','placeholder'}
        nodes = list(root.walk())
        if len(nodes) > 2000:
            reject()
        for node in nodes:
            if node.key in forbidden or node.comments:
                reject()
            if isinstance(node, exp.With) and node.args.get('recursive'):
                reject()
            if isinstance(node, exp.Dot) and isinstance(node.expression, exp.Func):
                reject()
            # Match parsed function calls, never keywords in string literals.
            if isinstance(node, exp.Func) and not isinstance(node, (exp.And, exp.Or)):
                name = node.name.upper() if isinstance(node, exp.Anonymous) else node.sql_name()
                if name in BLOCKED_FUNCTIONS or name.startswith(BLOCKED_FUNCTION_PREFIXES):
                    reject()
            if isinstance(node, exp.DataType) and node.this.value not in SAFE_TYPES:
                reject()
        allowed = {item['name'] for item in source.metadata if item.get('enabled', True)}
        physical = set()
        for scope in traverse_scope(root):
            for _, (_, selected) in scope.selected_sources.items():
                if isinstance(selected, exp.Table):
                    if (not isinstance(selected.this, exp.Identifier) or selected.catalog or
                        selected.db and selected.db != source.schema or selected.name not in allowed):
                        reject()
                    physical.add(selected.name)
                    selected.set('db', exp.to_identifier(source.schema, quoted=True))
        if not physical:
            reject()
        # Force a top-level bound, including for UNION. Fetch one extra row to
        # report truncation, while preserving a smaller user-requested LIMIT.
        limit = root.args.get('limit')
        if limit:
            value = limit.expression
            if not isinstance(value, exp.Literal) or not value.is_int or int(value.this) < 0:
                reject()
            if int(value.this) > maximum + 1:
                root = root.limit(maximum + 1)
        else:
            root = root.limit(maximum + 1)
        return root.sql(dialect='postgres', identify=True), sorted(physical)
    except AIError:
        raise
    except Exception:
        reject()

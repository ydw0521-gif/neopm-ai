"""Conservative PostgreSQL AST validation. The database must also use a read-only role."""
import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope
from ai.errors import AIError

SAFE_FUNCTIONS = set('COUNT SUM AVG MIN MAX COALESCE NULLIF ABS ROUND CEIL FLOOR LOWER UPPER LENGTH CHAR_LENGTH CONCAT CONCAT_WS SUBSTRING TRIM LTRIM RTRIM REPLACE DATE_TRUNC TIMESTAMP_TRUNC EXTRACT CURRENT_DATE CURRENT_TIMESTAMP CURRENT_TIME NOW TO_CHAR TO_DATE TO_TIMESTAMP CAST TRY_CAST CASE IF ROW_NUMBER RANK DENSE_RANK LAG LEAD FIRST_VALUE LAST_VALUE GREATEST LEAST STDDEV STDDEV_POP STDDEV_SAMP VARIANCE VAR_POP VAR_SAMP ARRAY_AGG STRING_AGG GROUP_CONCAT ANONYMOUS'.split()) - {'ANONYMOUS'}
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
            # SQLGlot also models boolean connectors as Func nodes. They are
            # operators, not calls subject to the function allowlist.
            if isinstance(node, exp.Func) and not isinstance(node, (exp.And, exp.Or)):
                name = node.name.upper() if isinstance(node, exp.Anonymous) else node.sql_name()
                if name not in SAFE_FUNCTIONS:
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

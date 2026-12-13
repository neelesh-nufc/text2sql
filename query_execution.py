"""Validate model SQL, bind verified filters, and execute inside a read-only transaction."""
import os
import re
from contextlib import contextmanager

import psycopg
from dotenv import load_dotenv
from pglast import ast, parse_sql
from pglast.parser import ParseError
from pglast.stream import RawStream
from pglast.visitors import Visitor
from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import traverse_scope

from value_resolution import ROOT

MARKER = "__confirmed_filters__"
OPERATORS = {"=", "!=", "<", "<=", ">", ">=", "in", "not in", "between",
             "is null", "is not null", "contains", "starts with"}
FUNCTIONS = set("""
sum avg min max count round abs ceil floor coalesce nullif lower upper length concat
date_trunc date_part extract to_char string_agg row_number rank dense_rank lag lead
first_value last_value percent_rank ntile greatest least substring trim btrim
""".split())
TYPES = {"numeric", "decimal", "int2", "int4", "int8", "float4", "float8", "text",
         "varchar", "timestamp", "timestamptz", "date", "interval", "bool"}
NODES = set("""
RawStmt SelectStmt ResTarget RangeVar Alias JoinExpr ColumnRef String A_Star FuncCall
A_Expr BoolExpr BooleanTest NullTest A_Const Integer Float Boolean TypeCast TypeName
SortBy WindowDef WithClause CommonTableExpr RangeSubselect SubLink CaseExpr CaseWhen
CoalesceExpr MinMaxExpr SQLValueFunction GroupingSet GroupingFunc List RowExpr
""".split())


class Denied(ValueError):
    """SQL is outside the permitted read-only surface."""


class QueryError(ValueError):
    """A diagnostic safe to send to the generator."""


class Scope(Visitor):
    def __init__(self, tables):
        self.tables = tables
        self.ctes = set()

    def visit(self, ancestors, node):
        if type(node).__name__ not in NODES:
            raise Denied("Unsupported SQL operation.")

    def visit_SelectStmt(self, ancestors, node):
        if node.intoClause or node.lockingClause:
            raise Denied("Only read-only SELECT statements are allowed.")
        if node.withClause:
            self.ctes.update(cte.ctename for cte in node.withClause.ctes)

    def visit_RangeVar(self, ancestors, node):
        public = node.schemaname == "public" and node.relname in self.tables
        if node.catalogname or not (public or (not node.schemaname and node.relname in self.ctes)):
            raise QueryError("Use schema-qualified tables from the catalog, or declared CTEs.")

    def visit_FuncCall(self, ancestors, node):
        names = [part.sval for part in node.funcname]
        if names[:-1] not in ([], ["pg_catalog"]) or names[-1] not in FUNCTIONS:
            raise Denied("Function is outside the approved analytics functions.")

    def visit_ParamRef(self, ancestors, node):
        raise QueryError(f"Use WHERE {MARKER}. The application supplies parameters.")

    def visit_TypeName(self, ancestors, node):
        names = [part.sval for part in node.names or ()]
        if not names or names[:-1] not in ([], ["pg_catalog"]) or names[-1] not in TYPES:
            raise Denied("Unsupported cast.")

    def visit_A_Expr(self, ancestors, node):
        if len(node.name or ()) > 1:
            raise Denied("Qualified operators are unsupported.")

    def visit_SortBy(self, ancestors, node):
        if node.useOp:
            raise Denied("Custom sort operators are unsupported.")


def quote_name(name):
    return '"' + name.replace('"', '""') + '"'


def bind_filters(filters, logic, catalog):
    fields = {f"{c['table_name']}.{c['column_name']}" for c in catalog["columns"]}
    params, predicates = {}, []
    for number, item in enumerate(filters, 1):
        field, op, values = item["field"], item["operator"], item["values"]
        if field not in fields or op not in OPERATORS:
            raise Denied("Unapproved filter field or operator.")
        name = ".".join(quote_name(p) for p in field.split("."))
        slots = []
        for idx, value in enumerate(values):
            # The first value of the first filter becomes %(f1_0)s in SQL
            # and {"f1_0": "Brazil"} in the separate parameter dictionary.
            key = f"f{number}_{idx}"
            if op in {"contains", "starts with"}:
                value = str(value).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                value = ("%" if op == "contains" else "") + value + "%"
            params[key] = value
            slots.append(f"%({key})s")
        if op in {"is null", "is not null"}:
            clause = f"{name} {op}"
        elif op in {"in", "not in"} and slots:
            clause = f"{name} {op} ({', '.join(slots)})"
        elif op == "between" and len(slots) == 2:
            clause = f"{name} BETWEEN {slots[0]} AND {slots[1]}"
        elif len(slots) == 1 and op in {"contains", "starts with", "=", "!=", "<", "<=", ">", ">="}:
            sql_op = "ILIKE" if op in {"contains", "starts with"} else op
            clause = f"{name} {sql_op} {slots[0]}"
        else:
            raise QueryError("Filter has the wrong number of values.")
        predicates.append(f"({clause})")

    if not predicates:
        return "", params
    # For (1 OR 2) AND 3, substitute the three numbered predicates and keep
    # the parentheses so the third constraint applies to both alternatives.
    logic = logic.strip() or " AND ".join(str(i + 1) for i in range(len(predicates)))
    tokens = re.findall(r"\d+|AND|OR|[()]", logic.upper())
    if ("".join(tokens) != re.sub(r"\s+", "", logic.upper()) or
            sorted(int(t) for t in tokens if t.isdigit()) != list(range(1, len(predicates) + 1))):
        raise QueryError("Invalid filter grouping.")
    expression = " ".join(predicates[int(t)-1] if t.isdigit() else t for t in tokens)
    return expression, params


def prepare_query(draft, filters, logic, catalog):
    try:
        statements = parse_sql(draft)
    except ParseError as exc:
        raise QueryError("PostgreSQL could not parse the draft.") from exc
    if len(statements) != 1 or not isinstance(statements[0].stmt, ast.SelectStmt):
        raise Denied("Only one SELECT is allowed.")
    statement = statements[0].stmt
    Scope({c["table_name"] for c in catalog["columns"]})(statements)
    sql = RawStream()(statement)
    # Resolve relation aliases and CTE names in the scope where they are used.
    tables = {c["table_name"] for c in catalog["columns"]}
    try:
        scopes = list(traverse_scope(parse_one(sql, read="postgres")))
        for scope in scopes:
            for _, source in scope.selected_sources.values():
                if isinstance(source, exp.Table) and (source.db != "public" or source.name not in tables):
                    raise Denied("Query references a relation outside the catalog.")
        # The bound filter uses invoice.billing_country. The outer SELECT
        # therefore needs invoice visible by that name.
        for item in filters:
            table = item["field"].split(".")[0]
            entry = scopes[-1].selected_sources.get(table) if scopes else None
            if not entry or not isinstance(entry[1], exp.Table) or entry[1].name != table:
                raise QueryError("Keep every filtered table visible and unaliased in the outer SELECT.")
    except SqlglotError as exc:
        raise QueryError("Could not resolve the SQL relation scopes.") from exc
    predicate, params = bind_filters(filters, logic, catalog)
    # Replace the outer WHERE marker with the predicate that uses placeholders.
    # Psycopg binds values separately when the query runs.
    if predicate:
        if (not statement.whereClause or RawStream()(statement.whereClause) != MARKER
                or sql.count(MARKER) != 1):
            raise QueryError(f"Use WHERE {MARKER} on the outer SELECT.")
        if params:
            sql = sql.replace("%", "%%")
        sql = sql.replace(MARKER, predicate)
    elif MARKER in sql:
        raise QueryError("Remove the filter marker for a request without filters.")
    return sql, params


@contextmanager
def reader():
    load_dotenv(ROOT / ".env")
    url = os.getenv("READ_ONLY_DATABASE_URL") or os.environ["DATABASE_URL"]
    with psycopg.connect(url, connect_timeout=8) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute("SET LOCAL search_path TO pg_catalog, pg_temp")
        conn.execute("SET LOCAL statement_timeout = '8s'")
        conn.execute("SET LOCAL lock_timeout = '2s'")
        yield conn


def execute_query(sql, params):
    with reader() as conn:
        try:
            # Planning checks actual column binding, join visibility, and types.
            conn.execute("EXPLAIN " + sql, params or None)
            with conn.cursor(name="chat_results") as cursor:
                cursor.execute(sql, params or None)
                rows = cursor.fetchmany(201)
                columns = [col.name for col in cursor.description]
        except (psycopg.errors.UndefinedColumn, psycopg.errors.UndefinedTable,
                psycopg.errors.AmbiguousColumn, psycopg.errors.GroupingError,
                psycopg.errors.UndefinedFunction, psycopg.errors.SyntaxError,
                psycopg.errors.InvalidColumnReference) as exc:
            raise QueryError(f"PostgreSQL planning diagnostic: {type(exc).__name__}.") from exc

        # COUNT(*) for 2099 can return [(0,)] even when no invoices matched.
        # A SELECT 1 using the same FROM and WHERE checks for an input row.
        empty = not rows
        if len(rows) == 1 and all(v is None or v == 0 for v in rows[0]):
            # Use psycopg to render the already-bound values before rewriting the
            # projection. This preserves percent signs and parameter-like text.
            with psycopg.ClientCursor(conn) as cursor:
                probe = parse_sql(cursor.mogrify(sql, params or None))[0].stmt
            if probe.fromClause and not probe.groupClause and not probe.larg:
                template = parse_sql("SELECT 1 LIMIT 1")[0].stmt
                probe.targetList = template.targetList
                probe.sortClause = probe.limitOffset = probe.havingClause = None
                probe.distinctClause = None
                probe.limitCount = template.limitCount
                probe.limitOption = template.limitOption
                empty = conn.execute(RawStream()(probe)).fetchone() is None
    return {"status": "no_matches" if empty else "ok", "columns": columns,
            "rows": rows[:200], "truncated": len(rows) > 200}

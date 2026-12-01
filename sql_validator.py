from pglast import ast, parse_sql
from pglast.enums import A_Expr_Kind
from pglast.parser import ParseError
from pglast.visitors import Visitor

PLACEHOLDER = "%(filter_value)s"


class DraftChecks(Visitor):
    def __init__(self):
        self.parameter_positions = []

    def visit_ParamRef(self, ancestors, node):
        self.parameter_positions.append((node.number, node.location))

    def visit_SelectStmt(self, ancestors, node):
        if node.withClause or node.intoClause or node.lockingClause:
            raise ValueError("Use a SELECT without WITH, INTO, or row locks.")


def validate_draft(sql, params):
    if set(params) != {"filter_value"} or sql.count(PLACEHOLDER) != 1:
        raise ValueError("Expected exactly one filter_value parameter.")

    # Psycopg uses %(filter_value)s. The PostgreSQL parser expects $1.
    try:
        statements = parse_sql(sql.replace(PLACEHOLDER, "$1"))
    except ParseError as error:
        raise ValueError("The draft contains invalid PostgreSQL syntax.") from error

    if len(statements) != 1 or not isinstance(statements[0].stmt, ast.SelectStmt):
        raise ValueError("Expected a single SELECT statement.")

    checks = DraftChecks()
    checks(statements)
    if checks.parameter_positions != [(1, sql.index(PLACEHOLDER))]:
        raise ValueError("Expected the placeholder to be a SQL parameter.")
    return statements[0].stmt


def validate_filter(sql, params, state):
    statement = validate_draft(sql, params)
    match = state.get("value_match") or {}
    if match.get("status") != "resolved" or params["filter_value"] != match["value"]:
        raise ValueError("The parameter must match the confirmed value.")

    table, column = state["selected_field"].split(".", 1)
    sources = statement.fromClause or ()
    if len(sources) != 1 or not isinstance(sources[0], ast.RangeVar):
        raise ValueError("Expected one table for this query.")

    source = sources[0]
    if (source.schemaname, source.relname) != ("public", table):
        raise ValueError(f"Expected public.{table}.")
    if source.alias and source.alias.colnames:
        raise ValueError("Use the original table column names in the filter.")

    predicate = statement.whereClause
    if (
        not isinstance(predicate, ast.A_Expr)
        or predicate.kind != A_Expr_Kind.AEXPR_OP
        or [part.sval for part in predicate.name] != ["="]
        or not isinstance(predicate.lexpr, ast.ColumnRef)
        or not isinstance(predicate.rexpr, ast.ParamRef)
    ):
        raise ValueError("Expected WHERE <confirmed column> = %(filter_value)s.")

    qualifier = source.alias.aliasname if source.alias else table
    allowed_columns = {(column,), (qualifier, column)}
    if source.alias is None:
        allowed_columns.add(("public", table, column))

    column_parts = tuple(getattr(part, "sval", None) for part in predicate.lexpr.fields)
    if column_parts not in allowed_columns:
        raise ValueError(f"Expected the confirmed column {column}.")

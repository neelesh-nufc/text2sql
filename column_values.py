from difflib import get_close_matches 

from psycopg import sql 


def resolve_text_value(conn, catalog, table, column, raw_value):
    column_types = {
        (row['table_name'], row['column_name']): row['data_type']
        for row in catalog['columns']
    }

    if column_types.get((table, column)) not in {"text", "character varying", "character"}:
        raise ValueError(f"Choose a text column from the catalog: {table}.{column}")

    query = sql.SQL(
        "SELECT DISTINCT {column} from {table} where {column} is not NULL"
    ).format(
        column=sql.Identifier(column),
        table=sql.Identifier(catalog['schema'], table),
    )

    values = sorted(value for (value,) in conn.execute(query))
    term = raw_value.strip().casefold()

    exact = [value for value in values if value.casefold() == term]

    if len(exact) == 1:
        return {"status":"resolved", "value":exact[0]}

    choices = exact or get_close_matches(
        term, sorted({value.casefold() for value in values}), n = 3, cutoff=0.5
    )

    suggested = exact or [value for choice in choices for value in values if value.casefold() == choice]
    return {"status": "needs_confirmation", "choices": suggested}
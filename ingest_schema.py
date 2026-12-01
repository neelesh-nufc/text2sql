import json
import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

root = Path(__file__).resolve().parent
load_dotenv(root / ".env")

with psycopg.connect(
    os.environ["DATABASE_URL"], connect_timeout=10, row_factory=dict_row
) as conn:
    columns = conn.execute("""
        SELECT table_name, column_name, data_type, is_nullable
        FROM information_schema.columns
        WHERE table_schema = 'public'
        ORDER BY table_name, ordinal_position
    """).fetchall()

    foreign_keys = conn.execute("""
        SELECT t.relname AS table_name,
               pg_get_constraintdef(c.oid) AS definition
        FROM pg_constraint AS c
        JOIN pg_class AS t ON t.oid = c.conrelid
        JOIN pg_namespace AS s ON s.oid = t.relnamespace
        WHERE s.nspname = 'public' AND c.contype = 'f'
        ORDER BY t.relname, c.conname
    """).fetchall()

catalog = {"schema": "public", "columns": columns, "foreign_keys": foreign_keys}
output = root / "schema_catalog.json"
output.write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")

print(f"Saved {len(columns)} columns and {len(foreign_keys)} foreign keys.")
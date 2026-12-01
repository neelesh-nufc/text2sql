import os
from getpass import getpass

import psycopg


def main():
    database_url = os.getenv("DATABASE_URL") or getpass(
        "Paste your PostgreSQL connection string: "
    ).strip()

    if not database_url:
        print("No connection string provided.")
        return 1

    try:
        with psycopg.connect(database_url, connect_timeout=10) as conn:
            result = conn.execute("SELECT 1").fetchone()
    except (psycopg.Error, ValueError) as error:
        print(f"Connection check failed ({type(error).__name__}).")
        print("Check the connection string, database name, and network access.")
        return 1

    print(f"Connected to PostgreSQL. SELECT 1 returned {result[0]}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
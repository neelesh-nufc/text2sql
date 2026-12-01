import json 
import os 
from pathlib import Path 

import psycopg
from dotenv import load_dotenv 

from column_values import resolve_text_value
from langgraph.graph import END 
from langgraph.types import Command, interrupt


ROOT = Path(__file__).resolve().parent

def check_value(state):
    load_dotenv(ROOT/".env")
    catalog = json.loads((ROOT / "schema_catalog.json").read_text(encoding="utf-8"))
    table, column = state["selected_field"].split('.', 1)

    with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=10) as conn:
        match = resolve_text_value(conn, catalog, table, column, state["raw_value"])


    return {"value_match": match}

def route_value(state):
    if state["value_match"]["status"] == "resolved":
        return END
    return "ask_value"


def ask_value(state):
    choices = state["value_match"]["choices"]

    reply = interrupt({
        "question": f"What did you mean by {state['raw_value']!r}?",
        "choices": choices,
    })

    if not isinstance(reply, str) or not reply.strip():
        return Command(goto="ask_value")

    reply = reply.strip()
    if reply in choices:
        return Command(
            update={"value_match": {"status": "resolved", "value": reply}},
            goto=END,
        )

    return Command(update={"raw_value": reply}, goto="check_value")


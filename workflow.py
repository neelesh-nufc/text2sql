from typing import TypedDict
import json 
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver 
from langgraph.graph import END, START, StateGraph

from field_resolution import ask_which_field
from value_resolution import check_value, ask_value, route_value
from field_candidates import find_field_candidates


class FieldState(TypedDict, total=False):
    field_label: str
    raw_value: str
    field_candidates: dict[str, str]
    selected_field: str | None
    field_question: str | None
    value_match: dict | None


def find_fields(state):
    path = Path(__file__).with_name("schema_catalog.json")
    catalog = json.loads(path.read_text(encoding="utf-8"))
    label = state["field_label"]
    candidates = find_field_candidates(label, catalog)

    return {
        "field_candidates": candidates,
        "selected_field": next(iter(candidates)) if len(candidates) == 1 else None,
        "field_question": None if candidates else f"Which field did you mean by {label!r}?",
        "value_match": None,
    }


def route_fields(state):
    if state["selected_field"] is not None:
        return "check_value"
    if state["field_candidates"]:
        return "ask_field"
    return END



builder = StateGraph(FieldState)
builder.add_node("find_fields", find_fields)
builder.add_node("ask_field", ask_which_field)
builder.add_node("check_value", check_value)
builder.add_node("ask_value", ask_value)
builder.add_edge(START, "find_fields")
builder.add_conditional_edges(
    "find_fields", route_fields, ["check_value", "ask_field", END]
)
builder.add_conditional_edges("check_value", route_value, [END, "ask_value"])
builder.add_edge("ask_field", "check_value")


graph = builder.compile(checkpointer = InMemorySaver())

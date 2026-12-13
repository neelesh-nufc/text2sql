"""LangGraph workflow for complete, multi-turn Chinook analytics questions."""
import json
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import TypedDict

import psycopg
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from sql_generator import SQLDraft

from column_values import resolve_text_value
from field_candidates import find_field_candidates, TEXT_TYPES
from intent import extract_intent, QueryIntent
from query_execution import OPERATORS, Denied, QueryError, execute_query, prepare_query, reader
from schema_index import SchemaIndex


class State(TypedDict, total=False):
    question: str
    notes: list[str]
    previous: dict
    intent: dict
    context: list[str]
    filters: list[dict]
    position: int
    active: dict
    pending: dict
    draft: str
    diagnostic: str
    retries: int
    sql: str
    params: dict
    result: dict


@lru_cache(maxsize=1)
def current_index():
    return SchemaIndex()


def lookup(catalog, table, column, term):
    with reader() as conn:
        return resolve_text_value(conn, catalog, table, column, term)


def converted(value, dtype):
    if dtype in {"integer", "bigint", "smallint"}:
        return int(value)
    if dtype in {"numeric", "double precision", "real"}:
        number = Decimal(value)
        if not number.is_finite():
            raise ValueError("Use a finite number.")
        return number
    if dtype == "date":
        return date.fromisoformat(value)
    if dtype.startswith("timestamp"):
        return datetime.fromisoformat(value)
    return value


def build_graph(model, index, lookup_value=lookup, run_query=execute_query):
    catalog = index.catalog
    types = {f"{r['table_name']}.{r['column_name']}": r["data_type"] for r in catalog["columns"]}

    def understand(s):
        prior = s.get("previous", {})
        context = {"fields": list(types), "previous_question": prior.get("question"),
                   "previous_intent": prior.get("intent"), "user_clarifications": s["notes"]}
        intent = extract_intent(model, s["question"], json.dumps(context)).model_dump()
        if intent.get("unsupported_reason"):
            return {"intent": intent, "result": {"status": "unsupported", "message": intent["unsupported_reason"]}}
        if intent.get("clarification"):
            return {"intent": intent, "pending": {"kind": "meaning", "question": intent["clarification"]}}
        return {"intent": intent, "pending": {}, "result": {}}

    def retrieve(s):
        return {"context": index.retrieve(s["question"])}

    def resolve(s):
        # position is the current filter index. For BRZ in 2023, resolve country
        # first, then advance through the two date bounds.
        items = s["intent"]["filters"]
        if s["position"] >= len(items):
            return {"pending": {}}
        item = items[s["position"]]
        active = dict(s["active"])
        previous = s.get("previous", {})
        # A follow-up can reuse a confirmation when the extracted filter is
        # identical. "What about 2024?" can keep the confirmed Brazil filter.
        if not active:
            for original, confirmed in zip((previous.get("intent") or {}).get("filters", []),
                                           previous.get("filters", [])):
                if original == item:
                    return {"filters": [*s["filters"], confirmed], "position": s["position"] + 1,
                            "active": {}, "pending": {}}
        label = active.get("label", item["field"])
        candidates = find_field_candidates(label, catalog, text_only=False)
        if "field" not in active:
            if len(candidates) != 1:
                prompt = f"Which column do you mean by {label!r}?"
                return {"pending": {"kind": "field", "question": prompt, "choices": candidates}}
            active["field"] = next(iter(candidates))
        field = active["field"]
        table, column = field.split(".")
        op = item["operator"].strip().lower()
        op = {"==": "=", "equals": "=", "<>": "!=", "starts_with": "starts with"}.get(op, op)
        if op not in OPERATORS:
            return {"pending": {"kind": "meaning", "question": f"How should I compare {label!r} with the supplied value?"}}
        if op in {"is null", "is not null"}:
            raw = []
        elif op in {"in", "not in", "between"}:
            raw = item.get("values", [])
            if not raw or (op == "between" and len(raw) != 2):
                return {"pending": {"kind": "meaning", "question": f"Which values should I use for {label!r}?"}}
        else:
            raw = [item["raw_value"]]
        # active holds partial progress within one filter. For IN (Brazil, CAN),
        # keep Brazil in active while waiting for the user to confirm CAN.
        values = list(active.get("values", []))
        while len(values) < len(raw):
            term = active.pop("correction", raw[len(values)])
            try:
                value = converted(term, types[field])
            except (ValueError, InvalidOperation):
                return {"active": {**active, "values": values}, "pending": {
                    "kind": "value", "question": f"Enter a valid {types[field]} value for {field}.", "choices": []}}
            if types[field] in TEXT_TYPES and op in {"=", "!=", "in", "not in"}:
                match = lookup_value(catalog, table, column, term)
                if match["status"] != "resolved":
                    return {"active": {**active, "values": values}, "pending": {
                        "kind": "value", "question": f"Which value of {field} did you mean by {term!r}?",
                        "choices": match["choices"]}}
                value = match["value"]
            values.append(value)
        return {"filters": [*s["filters"], {"field": field, "operator": op, "values": values}],
                "position": s["position"] + 1, "active": {}, "pending": {}}

    def clarify(s):
        p = s["pending"]
        # The checkpoint pauses here. Command(resume="Brazil") on the same
        # thread supplies the reply and lets this node continue.
        reply = interrupt(p)
        while not isinstance(reply, str) or not reply.strip():
            reply = interrupt(p)
        reply = reply.strip()
        if p["kind"] == "meaning":
            return {"notes": [*s["notes"], reply], "filters": [], "position": 0, "active": {}}
        active = dict(s["active"])
        if p["kind"] == "field":
            if reply in p["choices"]:
                active["field"] = reply
            else:
                active["label"] = reply
        elif reply in p["choices"]:
            active["values"] = [*active.get("values", []), reply]
        else:
            active["correction"] = reply
        return {"active": active}

    def generate(s):
        # A confirmed invoice.billing_country filter makes invoice mandatory
        # in the schema context even if retrieval initially ranked it lower.
        required = [f["field"].split(".")[0] for f in s["filters"]]
        context = index.retrieve(s["question"], required) if required else s["context"]
        intent = QueryIntent.model_validate(s["intent"]).model_dump(exclude={"filters", "filter_logic"})
        # The SQL drafting prompt replaces the literal BRZ with [filter value].
        # The confirmed value Brazil stays in state for parameter binding.
        request = s["question"]
        for item in s["intent"]["filters"]:
            for term in sorted([item["raw_value"], *item["values"]], key=len, reverse=True):
                if term:
                    request = re.sub(re.escape(term), lambda _: "[filter value]", request, flags=re.I)
        prompt = {
            "request": request,
            "analysis_request": intent, "schema": context,
            "filters_applied_by_application": [{k: f[k] for k in ("field", "operator")} for f in s["filters"]],
            "previous_sql": s.get("draft", ""), "diagnostic": s.get("diagnostic", ""),
        }
        draft = model.with_structured_output(SQLDraft, method="json_schema").invoke([
            ("system", "Generate one PostgreSQL analytical SELECT. Schema-qualify physical tables as public. "
             "Use joins on documented keys. Use the requested metric, grouping, sorting and limit. "
             "When filters are supplied, include WHERE __confirmed_filters__ as the entire outer WHERE "
             "and keep all filtered tables visible under their original unaliased names there. "
             "The application compiles the boolean expression and binds values. Without filters omit "
             "the marker. Use HAVING for aggregate thresholds. Use standard built-in analytics functions."),
            ("human", json.dumps(prompt)),
        ])
        return {"draft": draft.sql}

    def validate(s):
        try:
            sql, params = prepare_query(s["draft"], s["filters"], s["intent"]["filter_logic"], catalog)
            return {"sql": sql, "params": params, "diagnostic": ""}
        except Denied as exc:
            return {"result": {"status": "denied", "message": str(exc)}}
        except QueryError as exc:
            return {"diagnostic": str(exc)}

    def execute(s):
        try:
            return {"result": run_query(s["sql"], s["params"])}
        except QueryError as exc:
            return {"diagnostic": str(exc)}
        except psycopg.Error as exc:
            return {"result": {"status": "error", "message": f"Database request failed ({type(exc).__name__})."}}

    def review_empty(s):
        reply = interrupt({"kind": "empty", "question": "No records matched. Which filter or part of your question would you like to change?",
                           "choices": ["Keep empty result"]})
        if reply == "Keep empty result":
            return {"pending": {}}
        # A reply like "Use 2023 instead" starts a new pass with the previous
        # question and filters available to intent extraction.
        previous = {key: s[key] for key in ("question", "intent", "filters")}
        return new_request(str(reply), previous)

    def repair(s):
        return {"retries": s["retries"] + 1}

    def fail(s):
        return {"result": {"status": "error", "message": s["diagnostic"]}}

    def after_resolve(s):
        if s["pending"]:
            return "clarify"
        return "resolve" if s["position"] < len(s["intent"]["filters"]) else "generate"

    def after_check(s):
        if s["result"]:
            return END
        # A missing SQL marker can trigger one new draft. A second repairable
        # error goes to fail. The result branch above handles policy denials.
        if s["diagnostic"]:
            return "repair" if s["retries"] == 0 else "fail"
        return "execute"

    graph = StateGraph(State)
    for node in (understand, retrieve, resolve, clarify, generate, validate, execute, review_empty, repair, fail):
        graph.add_node(node.__name__, node)
        
    graph.add_edge(START, "understand")
    graph.add_conditional_edges("understand", lambda s: END if s["result"] else "clarify" if s["pending"] else "retrieve",
                                [END, "clarify", "retrieve"])
    graph.add_edge("retrieve", "resolve")
    graph.add_conditional_edges("resolve", after_resolve, ["resolve", "clarify", "generate"])
    graph.add_conditional_edges("clarify", lambda s: "understand" if s["pending"]["kind"] == "meaning" else "resolve",
                                ["understand", "resolve"])
    graph.add_edge("generate", "validate")
    graph.add_conditional_edges("validate", after_check, [END, "repair", "fail", "execute"])
    graph.add_conditional_edges("execute", lambda s: "review_empty" if s["result"].get("status") == "no_matches" else after_check(s),
                                ["review_empty", END, "repair", "fail"])
    graph.add_conditional_edges("review_empty", lambda s: END if s["result"] else "understand", [END, "understand"])
    graph.add_edge("repair", "generate")
    graph.add_edge("fail", END)
    return graph.compile(checkpointer=InMemorySaver())


def new_request(question, previous=None):
    return {"question": question, "notes": [], "previous": previous or {}, "filters": [], "position": 0,
            "active": {}, "pending": {}, "draft": "", "diagnostic": "", "retries": 0,
            "result": {}, "sql": "", "params": {}}

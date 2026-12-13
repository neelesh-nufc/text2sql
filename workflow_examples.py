"""Run local examples that print LangGraph node updates and final state."""
import json
from pathlib import Path
from pprint import pprint
from unittest.mock import Mock, patch

from langgraph.types import Command

from analytics_graph import build_graph, new_request
from intent import QueryFilter, QueryIntent
from sql_generator import SQLDraft


CATALOG = json.loads(Path(__file__).with_name("schema_catalog.json").read_text())
COUNT_SQL = "SELECT COUNT(*) AS invoice_count FROM public.invoice"


def print_updates(graph, payload, config):
    # Each streamed chunk shows the state changes returned by one node.
    for update in graph.stream(payload, config, stream_mode="updates"):
        for node, changes in update.items():
            print(f"\n{node}")
            if node == "__interrupt__":
                pprint(changes[0].value)
            elif node == "understand":
                # Show the fields most useful for following the next steps.
                intent = changes["intent"]
                pprint({key: intent[key] for key in ("metric", "group_by", "filters")})
            else:
                pprint(changes)


def run_example(name, question, intent, drafts, result, replies=()):
    model = Mock()
    model.with_structured_output.return_value.invoke.side_effect = [
        SQLDraft(sql=draft) for draft in drafts
    ]
    index = Mock(catalog=CATALOG)
    index.retrieve.return_value = ["Table: invoice"]
    lookup_value = Mock(return_value={"status": "needs_confirmation", "choices": ["Brazil"]})
    run_query = Mock(return_value=result)

    # Keep graph routing and SQL validation real while using predictable inputs
    # for the model, schema search, and database.
    graph = build_graph(model, index, lookup_value=lookup_value, run_query=run_query)
    config = {"configurable": {"thread_id": name}}
    payload = new_request(question)

    print(f"\n=== {name} ===\nQuestion: {question}")
    print(f"START  position={payload['position']}  filters={payload['filters']}")
    with patch("analytics_graph.extract_intent", return_value=intent):
        print_updates(graph, payload, config)
        for reply in replies:
            print(f"\nUser replies: {reply}")
            # Reuse the thread ID so LangGraph can load the paused checkpoint.
            print_updates(graph, Command(resume=reply), config)

    snapshot = graph.get_state(config)
    assert not snapshot.next, f"Expected END, still waiting on {snapshot.next}"
    state = snapshot.values
    print("\nEND")
    pprint({key: state[key] for key in ("position", "filters", "retries", "params", "result")})
    return state


def main():
    count_intent = QueryIntent(metric="invoice count", group_by=[], filters=[], limit=None)
    count_result = {"status": "ok", "columns": ["invoice_count"], "rows": [(412,)]}
    run_example("Count invoices", "How many invoices?", count_intent, [COUNT_SQL], count_result)

    country_intent = QueryIntent(
        metric="invoice count",
        group_by=[],
        filters=[QueryFilter(field="country", operator="=", raw_value="BRZ")],
        limit=None,
    )
    confirmed = run_example(
        "Confirm column and value",
        "How many invoices are associated with country BRZ?",
        country_intent,
        [COUNT_SQL + " WHERE __confirmed_filters__"],
        {"status": "ok", "columns": ["invoice_count"], "rows": [(35,)]},
        replies=("invoice.billing_country", "Brazil"),
    )
    assert confirmed["params"] == {"f1_0": "Brazil"}

    repaired = run_example(
        "Retry a draft", "How many invoices?", count_intent,
        ["SELEC", COUNT_SQL], count_result,
    )
    assert repaired["retries"] == 1 and repaired["result"]["status"] == "ok"

    empty_intent = QueryIntent(
        metric="invoice count",
        group_by=[],
        filters=[QueryFilter(field="invoice.invoice_date", operator=">=", raw_value="2099-01-01")],
        limit=None,
    )
    empty = run_example(
        "Review an empty result", "How many invoices since 2099?", empty_intent,
        [COUNT_SQL + " WHERE __confirmed_filters__"],
        {"status": "no_matches", "columns": ["invoice_count"], "rows": [(0,)]},
        replies=("Keep empty result",),
    )
    assert empty["result"]["status"] == "no_matches"


if __name__ == "__main__":
    main()

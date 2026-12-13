import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from langgraph.types import Command

from analytics_graph import build_graph, new_request
from intent import QueryFilter, QueryIntent
from query_execution import Denied, prepare_query
from sql_generator import SQLDraft

CATALOG = json.loads(Path(__file__).with_name("schema_catalog.json").read_text())
COUNT = "SELECT COUNT(*) FROM public.invoice"
MARKED = COUNT + " WHERE __confirmed_filters__"


class AnalyticsTest(unittest.TestCase):
    def graph(self, intent, drafts, run=None, lookup=None):
        model = Mock()
        model.with_structured_output.return_value.invoke.side_effect = [
            SQLDraft(sql=sql) for sql in drafts
        ]
        index = Mock(catalog=CATALOG)
        index.retrieve.return_value = ["Table: invoice"]
        self.run_sql = run or Mock(return_value={"status": "ok"})
        mock = patch("analytics_graph.extract_intent", return_value=intent)
        mock.start()
        self.addCleanup(mock.stop)
        return build_graph(model, index, lookup_value=lookup or Mock(), run_query=self.run_sql)

    def test_retry_once_for_invalid_draft(self):
        intent = QueryIntent(metric="invoice count", group_by=[], filters=[], limit=None)
        graph = self.graph(intent, ["SELEC", COUNT])
        result = graph.invoke(new_request("How many invoices?"), {"configurable": {"thread_id": "retry"}})
        self.assertEqual(result["result"]["status"], "ok")
        self.assertEqual(result["retries"], 1)
        self.run_sql.assert_called_once()
        self.assertEqual(self.run_sql.call_args.args[1], {})

    def test_retry_budget_is_exhausted_after_second_failure(self):
        intent = QueryIntent(metric="invoice count", group_by=[], filters=[], limit=None)
        graph = self.graph(intent, ["SELEC", "SELEC"])
        result = graph.invoke(new_request("How many invoices?"), {"configurable": {"thread_id": "fail"}})
        self.assertEqual(result["result"]["status"], "error")
        self.assertEqual(result["retries"], 1)
        self.run_sql.assert_not_called()

    def test_two_filters_pause_and_resume(self):
        intent = QueryIntent(metric="invoice count", group_by=[], limit=None, filters=[
            QueryFilter(field="country", operator="=", raw_value="BRZ"),
            QueryFilter(field="invoice_date", operator=">=", raw_value="2023-01-01"),
        ])
        lookup = Mock(return_value={"status": "needs_confirmation", "choices": ["Brazil"]})
        graph = self.graph(intent, [MARKED], lookup=lookup)
        config = {"configurable": {"thread_id": "clarify"}}
        state = graph.invoke(new_request("How many invoices for BRZ since 2023?"), config)
        self.assertEqual(state["__interrupt__"][0].value["kind"], "field")
        state = graph.invoke(Command(resume="invoice.billing_country"), config)
        self.assertEqual(state["__interrupt__"][0].value["choices"], ["Brazil"])
        self.run_sql.assert_not_called()
        state = graph.invoke(Command(resume="Brazil"), config)
        self.assertEqual(state["result"]["status"], "ok")
        sql, params = self.run_sql.call_args.args
        self.assertIn(" AND ", sql)
        self.assertEqual(params["f1_0"], "Brazil")
        self.assertEqual(params["f2_0"].isoformat(), "2023-01-01T00:00:00")

    def test_empty_result_waits_for_user(self):
        intent = QueryIntent(metric="invoice count", group_by=[], filters=[], limit=None)
        graph = self.graph(intent, [COUNT], Mock(return_value={"status": "no_matches"}))
        config = {"configurable": {"thread_id": "empty"}}
        state = graph.invoke(new_request("Count invoices"), config)
        self.assertEqual(state["__interrupt__"][0].value["kind"], "empty")
        state = graph.invoke(Command(resume="Keep empty result"), config)
        self.assertEqual(state["result"]["status"], "no_matches")
        self.assertFalse(state.get("__interrupt__"))

    def test_rejects_non_select(self):
        with self.assertRaises(Denied):
            prepare_query("CREATE TABLE example (id integer)", [], "", CATALOG)

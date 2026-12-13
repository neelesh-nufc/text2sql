import json

from pydantic import BaseModel


class SQLDraft(BaseModel):
    sql: str


def generate_sql(model, index, question, intent, state):
    if "filters" in state and "sql" in state:
        if state.get("result", {}).get("status") in {"ok", "no_matches"}:
            return state["sql"], state["params"]
        raise ValueError("Finish the current analytics request before inspecting its query.")
    match = state.get("value_match") or {}
    if match.get("status") != "resolved":
        raise ValueError("Confirm the filter before generating SQL.")

    field = state["selected_field"]
    table, _ = field.split(".", 1)
    docs = index.invoke(question)

    if not any(doc.metadata["table"] == table for doc in docs):
        docs.extend(doc for doc in index.docs if doc.metadata["table"] == table)

    context = {
        "schema": "\n\n".join(doc.page_content for doc in docs),
        "intent": intent.model_dump(exclude={"filters"}),
        "filter_field": field,
    }

    draft = model.with_structured_output(SQLDraft, method="json_schema").invoke([
        (
            "system",
            "Write one PostgreSQL SELECT using the supplied schema and intent. "
            "Use the public schema. Apply the filter as an equality comparison "
            "on filter_field using the placeholder %(filter_value)s.",
        ),
        ("human", json.dumps(context)),
    ])

    return draft.sql, {"filter_value": match["value"]}
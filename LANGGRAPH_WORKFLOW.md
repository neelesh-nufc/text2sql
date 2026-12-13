# Chinook text-to-SQL workflow

Streamlit starts the workflow with a question. LangGraph carries the question, extracted intent, confirmed filters, SQL, and result in a shared state.

## Block diagram

```mermaid
flowchart TD
    S([START]) --> U["understand<br/>Extract intent from the question"]
    U -->|Intent ready| R["retrieve<br/>Search schema with BM25 and Chroma"]
    U -->|Meaning unclear| C["clarify<br/>Pause for a user reply"]
    U -->|Unsupported request| E([END])

    R --> F["resolve<br/>Check the current filter"]
    F -->|More filters| F
    F -->|Need a column, value, or meaning| C
    C -->|Meaning clarified| U
    C -->|Column or value clarified| F

    F -->|All filters ready or none| G["generate<br/>Draft SQL"]
    G --> V["validate<br/>Check SQL and bind filter values"]
    V -->|Valid| X["execute<br/>Run a read-only query"]
    V -->|Denied| E

    V -->|Repairable error| T{"Retry already used?"}
    X -->|Repairable error| T
    T -->|No| P["repair<br/>Increment retries"]
    P --> G
    T -->|Yes| H["fail<br/>Return the diagnostic"]
    H --> E

    X -->|Result or terminal error| E
    X -->|No matching records| N["review_empty<br/>Pause for a user reply"]
    N -->|Revise the question| U
    N -->|Keep empty result| E
```

## Where the code runs

| Step | Code | State change |
|---|---|---|
| Start | [app.py](app.py) calls `new_request()` and then `graph.invoke(payload, config)`. | Starts with `question`, empty `filters`, and `position = 0`. |
| Understand | [analytics_graph.py](analytics_graph.py) calls `extract_intent()` in [intent.py](intent.py). | Saves `intent`. If the model asks a question, saves it in `pending`. |
| Retrieve | The graph calls `SchemaIndex.retrieve()` in [schema_index.py](schema_index.py). | Saves the table descriptions in `context`. |
| Resolve | `resolve()` checks the column and value. `clarify()` pauses if the user needs to confirm something. | Appends a ready filter to `filters` and advances `position`. During a pause, `active` can hold partial progress. |
| Draft and validate | `generate()` drafts SQL. `prepare_query()` in [query_execution.py](query_execution.py) validates it and binds the filters. | Saves `draft`, then `sql` and `params` if validation succeeds. A repairable error saves a `diagnostic`. |
| Execute | `execute_query()` runs the SQL. `review_empty()` handles the no-match pause. | Saves `result`. A repairable error can send the workflow back through `generate()` once. |

`state["intent"]["filters"]` holds what the model extracted, such as `country = BRZ`. `state["filters"]` holds the resolved column and value, such as `invoice.billing_country = Brazil`. Each node returns its updates, and LangGraph merges them into the current state.

## Run the examples

From the directory containing `app.py`, run this with your project environment active:

```bash
python -B workflow_examples.py
```

[workflow_examples.py](workflow_examples.py) runs the same LangGraph nodes and SQL validation as Streamlit. It supplies fixed model replies, schema search results, and database responses so you can run it without an API key or a database connection. Each printed block shows the fields a node updated. The `END` block reads selected fields from the final checkpoint.

### 1. Count invoices

**Question:** How many invoices?

```text
START → understand → retrieve → resolve → generate → validate → execute → END
```

The intent has no filters, so `resolve` advances straight to `generate`. The final state has `position = 0`, `filters = []`, `params = {}`, and `result["rows"] = [[412]]` in this example.

### 2. Confirm a column and a value

**Question:** How many invoices are associated with country BRZ?

```text
understand → retrieve → resolve → clarify [column]
                                   ↓ resume with invoice.billing_country
                       resolve → clarify [value]
                                   ↓ resume with Brazil
                       resolve → generate → validate → execute → END
```

| Checkpoint | State to look for |
|---|---|
| Column pause | `pending["kind"] = "field"` and `position = 0`. The script resumes with `invoice.billing_country`. |
| Value pause | `pending["kind"] = "value"`. `active["field"]` holds the selected column. The script resumes with `Brazil`. |
| After resolution | `position = 1`. `filters[0]["values"]` is `["Brazil"]`. The extracted intent still contains `BRZ`. |
| After validation | `params = {"f1_0": "Brazil"}`. The SQL uses `%(f1_0)s` for the value. |

Both replies use `Command(resume=reply)` with the same `thread_id`, so LangGraph continues from its saved checkpoint.

### 3. Retry a SQL draft

**Question:** How many invoices?

```text
generate → validate → repair → generate → validate → execute → END
```

The first draft is `SELEC`, which fails PostgreSQL parsing. `validate` records the diagnostic, and `repair` changes `retries` from `0` to `1`. The second draft passes. Look for `retries = 1` and `result["status"] = "ok"` at the end.

### 4. Review an empty result

**Question:** How many invoices since 2099?

```text
resolve → generate → validate → execute → review_empty → END
```

The database response has `result["status"] = "no_matches"`. `review_empty` pauses and the script replies **Keep empty result**. In Streamlit, you can also type a revised question to loop back to `understand`.

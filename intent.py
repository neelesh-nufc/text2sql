from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel, Field


class QueryFilter(BaseModel):
    field: str
    operator: str
    raw_value: str
    values: list[str] = Field(default_factory=list)


class QueryIntent(BaseModel):
    metric: str | None
    group_by: list[str]
    filters: list[QueryFilter]
    limit: int | None
    ordering: str = ""
    filter_logic: str = ""
    clarification: str = ""
    unsupported_reason: str = ""


prompt = ChatPromptTemplate.from_messages([
    ("system",
     "Interpret an analytics question for the supplied Chinook music-store schema. "
     "Use conversation context for follow-ups. Return the complete revised intent. "
     "Set unsupported_reason for unavailable data or write requests. Ask a focused "
     "clarification for a meaning that changes the answer. Preserve ambiguous field labels such as name, city, or country. Keep an ambiguous country "
     "field as 'country' for local resolution. Use qualified table.column for clearly "
     "identified fields. Never expand a place abbreviation or correct a title. "
     "Extract all row filters, copying categorical raw_value verbatim. Numeric/date "
     "thresholds are valid without existing rows. Expand calendar years into "
     ">= January 1 and < next January 1 using ISO dates. Operators: =, !=, <, <=, >, "
     ">=, contains, starts with, in, not in, between, is null, is not null. For lists "
     "and ranges supply separate values. Express filter_logic using 1-based filter "
     "indices, AND, OR and parentheses. Omit filter_logic for a conjunction. "
     "Capture aggregation, ranking, HAVING conditions and other requested analysis in "
     "metric/group_by/ordering. Use empty lists for absent dimensions and filters. "
     "Schema and prior context: {context}"),
    ("human", "{question}"),
])


def extract_intent(model, question: str, context: str = "") -> QueryIntent:
    chain = prompt | model.with_structured_output(QueryIntent, method="json_schema")
    return chain.invoke({"question": question, "context": context})

from langchain_core.prompts import ChatPromptTemplate 
from pydantic import BaseModel 


class QueryFilter(BaseModel):
    field: str 
    operator: str
    raw_value: str 

class QueryIntent(BaseModel):
    metric: str| None
    group_by: list[str]
    filters: list[QueryFilter]
    limit: int|None 


prompt = ChatPromptTemplate.from_messages([
      (
        "system",
        "Extract the intent of a question about the Chinook database. "
        "Use business terms for metrics and fields. "
        "Copy filter values as written, including abbreviations and typos. "
        "Use empty lists or null for anything the user did not specify.",
    ),
    ("human", "{question}"),

])

def extract_intent(model, question: str) -> QueryIntent:
    chain = prompt | model.with_structured_output(QueryIntent)
    return chain.invoke({"question":question})
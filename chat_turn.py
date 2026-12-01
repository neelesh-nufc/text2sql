from langgraph.types import Command

from intent import extract_intent
from workflow import graph


def start_question(model, question, config):
    intent = extract_intent(model, question)

    if len(intent.filters) != 1 or intent.filters[0].operator != "=":
        raise ValueError("This first version supports one equality filter.")

    user_filter = intent.filters[0]
    result = graph.invoke(
        {"field_label": user_filter.field, "raw_value": user_filter.raw_value},
        config=config,
    )
    return intent, result


def reply_to_question(reply, config):
    return graph.invoke(Command(resume=reply), config=config)
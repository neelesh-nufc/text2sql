from langgraph.types import Command

from analytics_graph import build_graph, current_index, new_request
from intent import QueryIntent

# A notebook thread owns its graph so a later cell can resume a clarification.
_sessions = {}


def start_question(model, question, config):
    thread = config["configurable"]["thread_id"]
    if thread not in _sessions or _sessions[thread][0] is not model:
        _sessions[thread] = (model, build_graph(model, current_index()))
    graph = _sessions[thread][1]
    old = graph.get_state(config).values
    previous = {key: old[key] for key in ("question", "intent", "filters") if key in old}
    result = graph.invoke(new_request(question, previous), {"recursion_limit": 150, **config})
    return QueryIntent.model_validate(result["intent"]), result


def reply_to_question(reply, config):
    _, graph = _sessions[config["configurable"]["thread_id"]]
    return graph.invoke(Command(resume=reply), {"recursion_limit": 150, **config})

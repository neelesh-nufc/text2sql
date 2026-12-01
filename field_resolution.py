from langgraph.types import interrupt 

def ask_which_field(state):
    candidates = state["field_candidates"]

    while True:
        selected = interrupt({
            "question": f"What did you mean by {state['field_label']!r}?",
            "choices": candidates,
        })

        if selected in candidates:
            return {"selected_field": selected}
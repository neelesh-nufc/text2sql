"""Streamlit interface for the schema-grounded Chinook analytics graph."""
from uuid import uuid4
import os

import pandas as pd
import streamlit as st
from dotenv import load_dotenv
from langchain_groq import ChatGroq
from langgraph.types import Command

from analytics_graph import build_graph, current_index, new_request
from value_resolution import ROOT

st.set_page_config(page_title="Chinook analyst", page_icon="♫")
load_dotenv(ROOT / ".env")
st.title("Chinook analyst")

if not os.getenv("GROQ_API_KEY") or not (os.getenv("READ_ONLY_DATABASE_URL") or os.getenv("DATABASE_URL")):
    st.error("Configure GROQ_API_KEY and a PostgreSQL connection in .env to start.")
    st.stop()


@st.cache_resource
def resources():
    model = ChatGroq(model=os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"),
                     temperature=0, timeout=45, max_retries=1)
    return model, current_index()


def reset_chat():
    model, index = resources()
    st.session_state.graph = build_graph(model, index)
    st.session_state.history = []
    st.session_state.pending = None
    st.session_state.previous = {}


if "graph" not in st.session_state:
    with st.spinner("Opening schema index…"):
        reset_chat()

if st.sidebar.button("New conversation"):
    reset_chat()
    st.rerun()


def show(message):
    with st.chat_message(message["role"]):
        st.write(message["text"])
        result = message.get("result", {})
        if result.get("status") == "ok" and result.get("rows"):
            st.dataframe(pd.DataFrame(result["rows"], columns=result["columns"]), hide_index=True)
        if result.get("truncated"):
            st.caption("Showing the first 200 rows.")
        if message.get("sql"):
            with st.expander("SQL and parameters"):
                st.code(message["sql"], language="sql")
                st.json(message["params"])


for message in st.session_state.history:
    show(message)

reply = None
pending = st.session_state.pending
if pending:
    with st.chat_message("assistant"):
        st.write(pending["question"])
        choices = pending.get("choices", [])
        for index, choice in enumerate(choices):
            label = choices[choice] if isinstance(choices, dict) else choice
            if st.button(str(label), key=f"{st.session_state.thread}-{index}"):
                reply = choice

typed = st.chat_input("Type your clarification" if pending else "Ask about the music store")
reply = reply or typed
if reply:
    history = st.session_state.history
    if pending:
        history.append({"role": "assistant", "text": pending["question"]})
        # Clicking Brazil resumes the paused graph with the existing thread ID.
        payload = Command(resume=reply)
    else:
        st.session_state.thread = uuid4().hex
        payload = new_request(reply, st.session_state.previous)
    history.append({"role": "user", "text": reply})
    config = {"configurable": {"thread_id": st.session_state.thread}, "recursion_limit": 150}
    try:
        with st.spinner("Working on your question…"):
            state = st.session_state.graph.invoke(payload, config)
        pauses = state.get("__interrupt__")
        st.session_state.pending = pauses[0].value if pauses else None
        if not pauses:
            result = state["result"]
            if result["status"] in {"ok", "no_matches"}:
                st.session_state.previous = {"question": state["question"], "intent": state["intent"],
                                             "filters": state["filters"]}
            if result["status"] == "no_matches":
                text = "No matching records. You can change a filter or date range."
            elif result["status"] == "ok":
                text = state["intent"].get("metric") or "Query results"
            else:
                text = result["message"]
            history.append({"role": "assistant", "text": text, "result": result,
                            "sql": state.get("sql"), "params": state.get("params")})
    except Exception as exc:
        st.session_state.pending = None
        history.append({"role": "assistant", "text": f"Request failed ({type(exc).__name__}). Check the connection and try again."})
    st.rerun()

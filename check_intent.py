from pathlib import Path 
import os

from dotenv import load_dotenv
from langchain_groq import ChatGroq

from intent import extract_intent

load_dotenv(Path(__file__).with_name(".env"))
api_key = os.getenv("GROQ_API_KEY")


model = ChatGroq(
    model="openai/gpt-oss-120b",
    api_key=api_key,
    temperature=0
)

result = extract_intent(model, "What is the revenue for Ace of Spades in BRZ?")
print(result.model_dump_json(indent=2))
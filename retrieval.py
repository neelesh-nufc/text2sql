import json 
import re 
from collections import defaultdict
from pathlib import Path 

from langchain_community.retrievers import BM25Retriever

BUSINESS_TERMS = {
    "invoice": "Invoice revenue is SUM(total). Use billing_country for sales by country.",
    "invoice_line": "Track revenue is SUM(unit_price * quantity).",
}

def build_index():
    path = Path(__file__).with_name("schema_catalog.json")
    catalog = json.loads(path.read_text(encoding='utf-8'))
    tables = defaultdict(list)

    for row in catalog["columns"]:
        tables[row['table_name']].append(
            f'Column: {row['column_name']} ({row['data_type']})'
        )

    for row in catalog['foreign_keys']:
        tables[row['table_name']].append(row['definition'])

    return BM25Retriever.from_texts(
        texts=[
            "\n".join([f"Table: {table}", *details, BUSINESS_TERMS.get(table, "")])
            for table, details in tables.items()
        ],
        metadatas=[{"table": table} for table in tables],
        preprocess_func=lambda text: re.findall(r"[a-z0-9]+", text.lower()),
        k=2,
    )

if __name__ == "__main__":
    index = build_index()
    for doc in index.invoke("Which countries generated the most revenue?"):
        print(doc.page_content, '\n')
"""Persistent local schema embeddings and BM25 retrieval with foreign-key expansion."""
import hashlib
import json
import re
from collections import deque
from pathlib import Path

import chromadb
from sentence_transformers import SentenceTransformer

from retrieval import build_index

ROOT = Path(__file__).resolve().parent
EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"


class SchemaIndex:
    def __init__(self, directory=None):
        self.catalog = json.loads((ROOT / "schema_catalog.json").read_text())
        self.bm25 = build_index()
        self.docs = {doc.metadata["table"]: doc for doc in self.bm25.docs}
        self.links = {table: set() for table in self.docs}
        for fk in self.catalog["foreign_keys"]:
            target = re.search(r'REFERENCES (?:public\.)?"?(\w+)', fk["definition"])
            if target and target[1] in self.links:
                source = fk["table_name"]
                self.links[source].add(target[1])
                self.links[target[1]].add(source)

        content = [doc.page_content for doc in self.docs.values()]
        # Adding a column changes the schema text and selects a new collection.
        # Restarting with the same schema and model reuses the stored vectors.
        revision = hashlib.sha256(json.dumps([EMBEDDING_MODEL, content]).encode()).hexdigest()
        client = chromadb.PersistentClient(path=str(directory or ROOT / ".schema-index"))
        self.collection = client.get_or_create_collection("chinook-" + revision[:24], embedding_function=None)
        try:
            self.encoder = SentenceTransformer(EMBEDDING_MODEL, device="cpu", local_files_only=True)
        except OSError:
            self.encoder = SentenceTransformer(EMBEDDING_MODEL, device="cpu")
        if self.collection.count() != len(content):
            self.collection.upsert(ids=list(self.docs), documents=content,
                                   embeddings=self.embed(content))

    def embed(self, texts):
        return self.encoder.encode(texts, normalize_embeddings=True,
                                   show_progress_bar=False).tolist()

    def retrieve(self, question, required=()):
        keyword_results = [doc.metadata["table"] for doc in self.bm25.invoke(question)]
        semantic = self.collection.query(query_embeddings=self.embed([question]),
                                         n_results=min(4, len(self.docs)))["ids"][0]
        # Reciprocal rank fusion adds one vote per ranking. A table ranked first
        # by BM25 and second by embeddings gets 1/61 + 1/62.
        scores = {}
        for ranking in (keyword_results, semantic):
            for rank, table in enumerate(ranking, 1):
                scores[table] = scores.get(table, 0) + 1 / (60 + rank)
        tables = list(dict.fromkeys([*required, *sorted(scores, key=scores.get, reverse=True)[:4]]))
        # Search the foreign-key graph for bridge tables. When artist and track
        # need to connect directly, the path can run through album.
        selected = {tables[0]}
        for table in tables[1:]:
            queue = deque([[table]])
            seen = {table}
            while queue:
                path = queue.popleft()
                if path[-1] in selected:
                    selected.update(path)
                    break
                for neighbor in sorted(self.links[path[-1]] - seen):
                    seen.add(neighbor)
                    queue.append(path + [neighbor])
            selected.add(table)
        return [self.docs[name].page_content for name in sorted(selected)]


if __name__ == "__main__":
    index = SchemaIndex()
    print(f"Indexed {index.collection.count()} tables.")

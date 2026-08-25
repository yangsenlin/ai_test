"""Persistent vector memory with deterministic local embeddings."""

from __future__ import annotations

import hashlib
import math
import re
import uuid
from pathlib import Path
from typing import Any, Protocol

import chromadb
from chromadb.config import Settings


class MemoryStore(Protocol):
    def search(self, query: str, limit: int = 3) -> list[str]: ...

    def remember(self, text: str, metadata: dict[str, str | int | float | bool]) -> None: ...

    def close(self) -> None: ...


class HashEmbedding:
    """Small, dependency-free feature-hashing embedding for private local memory."""

    def __init__(self, dimensions: int = 384) -> None:
        self._dimensions = dimensions

    def embed(self, text: str) -> list[float]:
        vector = [0.0] * self._dimensions
        for token in re.findall(r"\w+", text.lower(), flags=re.UNICODE):
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            value = int.from_bytes(digest, byteorder="big", signed=False)
            index = value % self._dimensions
            sign = -1.0 if value & 1 else 1.0
            vector[index] += sign

        norm = math.sqrt(sum(item * item for item in vector))
        if norm == 0:
            return vector
        return [item / norm for item in vector]


class ChromaMemory:
    def __init__(self, path: Path, collection_name: str = "test_agent_memory") -> None:
        path.mkdir(parents=True, exist_ok=True)
        client = chromadb.PersistentClient(
            path=str(path),
            settings=Settings(anonymized_telemetry=False),
        )
        self._collection: Any = client.get_or_create_collection(
            name=collection_name,
            metadata={"hnsw:space": "cosine"},
        )
        self._client: Any = client
        self._embedding = HashEmbedding()

    def search(self, query: str, limit: int = 3) -> list[str]:
        if self._collection.count() == 0:
            return []
        result = self._collection.query(
            query_embeddings=[self._embedding.embed(query)],
            n_results=limit,
            include=["documents", "distances"],
        )
        documents = result.get("documents") or []
        if not documents:
            return []
        return [str(document) for document in documents[0] if document]

    def remember(
        self,
        text: str,
        metadata: dict[str, str | int | float | bool],
    ) -> None:
        self._collection.add(
            ids=[str(uuid.uuid4())],
            documents=[text],
            embeddings=[self._embedding.embed(text)],
            metadatas=[metadata],
        )

    def close(self) -> None:
        self._client.close()


class InMemoryStore:
    """Lightweight fallback and test double."""

    def __init__(self) -> None:
        self.entries: list[str] = []

    def search(self, query: str, limit: int = 3) -> list[str]:
        query_tokens = set(re.findall(r"\w+", query.lower()))
        ranked = sorted(
            self.entries,
            key=lambda entry: len(query_tokens & set(re.findall(r"\w+", entry.lower()))),
            reverse=True,
        )
        return ranked[:limit]

    def remember(
        self,
        text: str,
        metadata: dict[str, str | int | float | bool],
    ) -> None:
        del metadata
        self.entries.append(text)

    def close(self) -> None:
        return None

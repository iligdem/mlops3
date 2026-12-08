import httpx

from .config import settings


class EmbeddingClient:
    """Embeddings via an Ollama server. Batch call, deterministic model version."""

    def __init__(self, client: httpx.AsyncClient):
        self._client = client
        self.model = settings.embedding_model

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        resp = await self._client.post(
            f"{settings.embedding_base_url}/api/embed",
            json={"model": self.model, "input": texts},
            timeout=60,
        )
        resp.raise_for_status()
        data = resp.json()
        vectors = data.get("embeddings") or []
        if len(vectors) != len(texts):
            raise ValueError(f"embedding count mismatch: {len(vectors)} != {len(texts)}")
        return [list(map(float, v)) for v in vectors]

    async def embed_one(self, text: str) -> list[float]:
        return (await self.embed([text]))[0]

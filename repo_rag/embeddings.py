"""Optional embedding adapters for repository retrieval."""

import json
import urllib.request


class OpenAICompatibleEmbeddingProvider:
    def __init__(self, base_url, api_key, model, timeout=30):
        self.base_url = str(base_url).rstrip("/")
        self.api_key = str(api_key)
        self.model = str(model)
        self.timeout = int(timeout)

    @property
    def identity(self):
        return f"openai-compatible:{self.model}"

    def embed(self, texts):
        payload = json.dumps({"model": self.model, "input": list(texts)}).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + "/embeddings",
            data=payload,
            method="POST",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            body = json.loads(response.read().decode("utf-8"))
        rows = sorted(body.get("data", []), key=lambda row: int(row.get("index", 0)))
        if len(rows) != len(texts):
            raise RuntimeError("embedding provider returned an unexpected row count")
        return [list(map(float, row["embedding"])) for row in rows]


"""Standalone evaluation HTTP client; independent of frontend process identity."""

import os

import httpx


class BackendError(Exception):
    pass


class BackendClient:
    def __init__(self):
        self.base_url = os.environ.get("BACKEND_URL", "http://localhost:8000")
        token = os.environ.get("EVAL_API_TOKEN", "")
        self.headers = {"Authorization": "Bearer " + token} if token else {}

    def request(self, method, path, **kwargs):
        try:
            with httpx.Client(
                base_url=self.base_url, headers=self.headers, timeout=600, trust_env=False
            ) as client:
                response = client.request(method, path, **kwargs)
                response.raise_for_status()
                return response.json()
        except httpx.HTTPError, ValueError:
            raise BackendError(
                "Evaluation request failed. Check service readiness and EVAL_API_TOKEN."
            ) from None

    def documents(self):
        return self.request("GET", "/api/v1/documents")

    def upload(self, name, data, content_type):
        return self.request("POST", "/api/v1/documents", files={"file": (name, data, content_type)})

    def search(self, question, k):
        return self.request("POST", "/api/v1/search", json={"query": question, "top_k": k})

    def chat(self, question, model, k, temperature):
        return self.request(
            "POST",
            "/api/v1/chat",
            json={"message": question, "model": model, "top_k": k, "temperature": temperature},
        )

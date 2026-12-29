"""Server-mode CSRF, cookie identity and context isolation checks."""

from types import SimpleNamespace
from unittest.mock import patch

import gradio as gr
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api_client import BackendClient
from authentication import COOKIE, bind_identity, configure_auth
from identity import api_identity, api_token
from workspace import Session


def test_server_client_never_falls_back_to_operator_token(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("INTERNAL_API_TOKEN", "operator-never-for-browser")
    client = BackendClient()
    assert client.request_headers == {}
    with api_identity("alice"):
        assert client.request_headers == {"Authorization": "Bearer alice"}
    assert client.request_headers == {}


def test_callbacks_bind_state_and_reset_interleaved_generator_context():
    def callback(session):
        yield api_token.get()
        yield api_token.get()

    wrapped = bind_identity(callback)

    def request(who):
        return SimpleNamespace(cookies={COOKIE: who}, username=who)

    alice = Session()
    a = wrapped(request("alice"), alice)
    b = wrapped(request("bob"), Session())
    assert next(a) == "alice" and api_token.get() == ""
    assert next(b) == "bob" and next(a) == "alice" and api_token.get() == ""
    a.close()
    b.close()
    assert alice.auth_user_id == "alice"
    with pytest.raises(gr.Error):
        next(wrapped(request("bob"), alice))


def test_login_uses_matching_csrf_and_sets_http_only_cookie(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_COOKIE_SECURE", "false")
    app = FastAPI()
    with gr.Blocks() as demo:
        gr.Markdown("Synthetic workspace")
    configure_auth(app, demo)
    grant = {
        "access_token": "synthetic-session",
        "expires_at": "2099-01-01T00:00:00Z",
        "user_id": "alice",
    }
    with (
        TestClient(app) as client,
        patch.object(BackendClient, "request", return_value=grant) as backend,
    ):
        page = client.get("/login")
        csrf = client.cookies["localrag_csrf"]
        assert 'value="' + csrf + '"' in page.text
        data = {"username": "alice", "password": "synthetic", "csrf": csrf}
        assert client.post("/login", data=data).status_code == 403
        assert (
            client.post("/login", data=data, headers={"Origin": "https://evil.test"}).status_code
            == 403
        )
        response = client.post(
            "/login", data=data, headers={"Origin": "http://testserver"}, follow_redirects=False
        )
        assert response.status_code == 303
        assert (
            "HttpOnly" in response.headers["set-cookie"]
            and "SameSite=strict" in response.headers["set-cookie"]
        )
        assert "synthetic-session" not in response.text
        backend.assert_called_once()
        assert client.get("/gradio_api/file=/tmp/private-export.json").status_code == 403

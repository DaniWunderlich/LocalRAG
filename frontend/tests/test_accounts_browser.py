"""Real HTTP accounts + Gradio callbacks with synthetic disposable storage."""

import importlib
import os
import socket
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
import uvicorn
from playwright.sync_api import expect, sync_playwright

pytestmark = [
    pytest.mark.real_transport,
    pytest.mark.skipif(
        os.environ.get("LOCALRAG_UI_TESTS") != "1", reason="Opt-in Playwright acceptance"
    ),
]
PASSWORD = "synthetic-browser-password"


@pytest.fixture(scope="module")
def account_ui(tmp_path_factory):
    root = Path(__file__).parents[2]
    data = tmp_path_factory.mktemp("account-browser")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    log = (data / "backend.log").open("w", encoding="utf-8")
    environment = os.environ | {
        "TEST_PORT": str(port),
        "TEST_STORAGE": str(data / "storage"),
        "AUTH_ENABLED": "true",
    }
    process = subprocess.Popen(
        ["uv", "run", "--frozen", "python", "-m", "tests.serve_auth_fixture"],
        cwd=root / "backend",
        env=environment,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    api = httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=15)
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                if api.get("/health/live").is_success:
                    break
            except httpx.TransportError:
                pass
            time.sleep(0.1)
        else:
            pytest.fail((data / "backend.log").read_text(encoding="utf-8"))
        admin = api.post(
            "/api/v1/auth/login", json={"username": "admin", "password": PASSWORD}
        ).json()
        header = {"Authorization": "Bearer " + admin["access_token"]}
        for username in ["alice", "bobby"]:
            assert (
                api.post(
                    "/api/v1/auth/users",
                    headers=header,
                    json={"username": username, "password": PASSWORD},
                ).status_code
                == 201
            )
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setenv("AUTH_ENABLED", "true")
            monkeypatch.setenv("AUTH_COOKIE_SECURE", "false")
            monkeypatch.setenv("BACKEND_URL", str(api.base_url))
            monkeypatch.setenv("GRADIO_TEMP_DIR", str(data / "uploads"))
            import app as app_module

            app = importlib.reload(app_module).app
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
                thread = threading.Thread(
                    target=server.run, kwargs={"sockets": [sock]}, daemon=True
                )
                thread.start()
                deadline = time.monotonic() + 20
                while not server.started and thread.is_alive() and time.monotonic() < deadline:
                    time.sleep(0.05)
                assert server.started
                try:
                    yield f"http://127.0.0.1:{sock.getsockname()[1]}", api, data
                finally:
                    server.should_exit = True
                    thread.join(15)
    finally:
        api.close()
        if os.name == "nt":
            # uv and Windows venv launchers create child interpreters; terminate
            # only this fixture's complete process tree, not unrelated servers.
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        else:
            process.terminate()
        process.wait(timeout=15)
        log.close()


def test_login_upload_stream_export_account_and_two_user_isolation(account_ui):
    url, api, data = account_ui
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(locale="en-GB")
        page = context.new_page()
        page.set_default_timeout(20000)
        session_hashes = []
        page.on(
            "request",
            lambda request: (
                session_hashes.append(request.post_data_json.get("session_hash"))
                if urlsplit(request.url).path.endswith("/queue/join")
                else None
            ),
        )
        try:

            def login(username):
                page.goto(url)
                expect(page).to_have_url(url + "/login")
                page.locator('input[name="username"]').fill(username)
                page.locator('input[name="password"]').fill(PASSWORD)
                page.get_by_role("button", name="Sign in / Anmelden").click()
                expect(page.locator('#active-chat-marker [data-ready="true"]')).to_be_attached()

            login("alice")
            page.locator("#composer textarea").fill("Alice private question")
            page.locator("#composer textarea").press("Enter")
            expect(page.locator("#transcript")).to_contain_text(
                "A general answer from the local model."
            )
            alice = api.post(
                "/api/v1/auth/login", json={"username": "alice", "password": PASSWORD}
            ).json()
            header = {"Authorization": "Bearer " + alice["access_token"]}
            chats = api.get("/api/v1/conversations", headers=header).json()
            chat_id = next(
                item["conversation_id"]
                for item in chats
                if item["title"] == "Alice private question"
            )
            assert page.request.get(url + f"/account/export/{chat_id}?format=json").status == 200
            page.get_by_role("tab", name="Library", exact=True).click()
            upload = data / "synthetic.txt"
            upload.write_text("The release is on Friday.", encoding="utf-8")
            page.get_by_role("tabpanel").locator('input[type="file"]').first.set_input_files(upload)
            expect(page.get_by_role("tabpanel")).to_contain_text("synthetic.txt")
            page.get_by_role("button", name="Add to library", exact=True).click()
            expect(page.locator("#document-table")).to_contain_text("synthetic.txt")
            page.locator("#language").get_by_label("Deutsch", exact=True).check()
            expect(page.locator("html")).to_have_attribute("lang", "de")
            assert api.get("/api/v1/auth/preferences", headers=header).json()["language"] == "de"
            page.goto(url + "/account")
            expect(
                page.get_by_role("heading", name="Personal API tokens / Persönliche API-Tokens")
            ).to_be_visible()
            token_form = page.locator("form").filter(has=page.locator('input[value="token"]'))
            token_form.locator('input[name="name"]').fill("Browser token")
            token_form.get_by_role("button").click()
            token = page.locator("pre").inner_text()
            assert (
                api.get("/api/v1/auth/me", headers={"Authorization": "Bearer " + token}).json()[
                    "username"
                ]
                == "alice"
            )
            page.goto(url + "/logout")
            page.get_by_role("button", name="Sign out / Abmelden").click()
            login("bobby")
            expect(page.locator("#transcript")).not_to_contain_text("Alice private question")
            assert page.request.get(url + f"/account/export/{chat_id}?format=json").status == 404
            files = list((data / "uploads").rglob("synthetic.txt"))
            assert files
            assert page.request.get(url + "/gradio_api/file=" + files[0].as_posix()).status == 403
            assert page.request.get(url + "/gradio_api/file/" + files[0].as_posix()).status == 403
            assert (
                page.request.get(
                    url + "/gradio_api/queue/data?session_hash=" + session_hashes[0]
                ).status
                == 403
            )
            assert (
                page.request.get(url + "/gradio_api/heartbeat/" + session_hashes[0]).status == 403
            )
        finally:
            context.close()
            browser.close()

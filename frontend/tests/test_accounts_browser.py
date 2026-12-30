"""Real HTTP accounts + Gradio callbacks with synthetic disposable storage."""

import importlib
import json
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


def test_model_comparison_after_new_chat_uses_authenticated_http_without_creating_chat(account_ui):
    url, api, _ = account_ui
    alice = api.post("/api/v1/auth/login", json={"username": "alice", "password": PASSWORD}).json()
    header = {"Authorization": "Bearer " + alice["access_token"]}
    before = api.get("/api/v1/conversations", headers=header).json()
    assert (
        api.post(
            "/api/v1/models/compare",
            json={"message": "Explain", "models": ["chat:test", "chat:other"]},
        ).status_code
        == 401
    )
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(locale="en-GB")
        try:
            page.goto(url + "/login")
            page.locator('input[name="username"]').fill("alice")
            page.locator('input[name="password"]').fill(PASSWORD)
            page.get_by_role("button", name="Sign in / Anmelden").click()
            expect(page.locator('#active-chat-marker [data-ready="true"]')).to_be_attached()
            page.locator("#language").get_by_label("English", exact=True).check()
            page.get_by_role("tab", name="Assistants & tools", exact=True).click()
            expect(page.locator("#tools-notice textarea")).to_have_value("Tools ready.")
            page.get_by_text("Compare local models", exact=True).click()
            page.get_by_label("Comparison question", exact=True).fill("Explain the release")
            page.get_by_role("button", name="Compare models", exact=True).click()
            expect(page.get_by_label("Model answers and sources", exact=True)).to_have_value(
                json.dumps(
                    {
                        model: {"answer": "A general answer from the local model.", "sources": []}
                        for model in ["chat:test", "chat:other"]
                    },
                    indent=2,
                )
            )
            assert api.get("/api/v1/conversations", headers=header).json() == before
        finally:
            browser.close()


@pytest.mark.parametrize("language", ["en", "de"])
def test_library_knowledge_base_selection_rename_and_create_without_errors(account_ui, language):
    url, api, _ = account_ui
    alice = api.post("/api/v1/auth/login", json={"username": "alice", "password": PASSWORD}).json()
    header = {"Authorization": "Bearer " + alice["access_token"]}
    name = f"Selection regression {language}"
    existing = api.post(
        "/api/v1/knowledge-bases",
        headers=header,
        json={"name": name, "description": "Original description"},
    )
    assert existing.status_code == 201
    key = existing.json()["knowledge_base_id"]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(locale="en-GB")
        try:
            page.goto(url + "/login")
            page.locator('input[name="username"]').fill("alice")
            page.locator('input[name="password"]').fill(PASSWORD)
            page.get_by_role("button", name="Sign in / Anmelden").click()
            expect(page.locator('#active-chat-marker [data-ready="true"]')).to_be_attached()
            page.locator("#language").get_by_label(
                "Deutsch" if language == "de" else "English", exact=True
            ).check()
            page.get_by_role(
                "tab", name="Bibliothek" if language == "de" else "Library", exact=True
            ).click()
            page.locator("#kb-table").get_by_text(name, exact=True).last.click()
            editor = page.locator("#kb-panel").get_by_placeholder("Name…", exact=True)
            expect(editor).to_have_value(name)
            errors = page.locator(".wrap .error, .validation-error, .toast-body.error")
            expect(errors).to_have_count(0)
            editor.click()
            editor.fill(name + " renamed")
            description = page.get_by_label(
                "Beschreibung der Wissensdatenbank"
                if language == "de"
                else "Knowledge base description",
                exact=True,
            )
            expect(description).to_have_value("Original description")
            description.fill("Updated description")
            page.get_by_role(
                "button",
                name="Wissensdatenbank speichern" if language == "de" else "Save knowledge base",
                exact=True,
            ).click()
            expect(page.locator("#kb-table")).to_contain_text(name + " renamed")
            updated = api.get("/api/v1/knowledge-bases/" + key, headers=header).json()
            assert updated["name"] == name + " renamed"
            assert updated["description"] == "Updated description"
            editor.fill(name + " created")
            page.locator("#kb-panel").get_by_role(
                "button", name="Erstellen" if language == "de" else "Create", exact=True
            ).click()
            expect(page.locator("#kb-table")).to_contain_text(name + " created")
            expect(editor).to_have_value("")
            expect(errors).to_have_count(0)
        finally:
            browser.close()


def test_metadata_originals_and_full_source_settings_in_authenticated_browser(account_ui):
    url, api, data = account_ui
    admin = api.post("/api/v1/auth/login", json={"username": "admin", "password": PASSWORD}).json()
    alice = api.post("/api/v1/auth/login", json={"username": "alice", "password": PASSWORD}).json()
    header = {"Authorization": "Bearer " + alice["access_token"]}
    directory = data / "watched-source"
    directory.mkdir(exist_ok=True)
    (directory / "watched.txt").write_text("Friday is the release date.", encoding="utf-8")
    assert api.patch(
        "/api/v1/auth/users/" + alice["user"]["user_id"],
        headers={"Authorization": "Bearer " + admin["access_token"]},
        json={"source_roots": [str(directory)]},
    ).is_success
    doc = api.post(
        "/api/v1/documents",
        headers=header,
        files={"file": ("metadata-review.txt", b"Friday metadata acceptance", "text/plain")},
    ).json()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(locale="en-GB")
        page.set_default_timeout(15000)
        try:
            page.goto(url + "/login")
            page.locator('input[name="username"]').fill("alice")
            page.locator('input[name="password"]').fill(PASSWORD)
            page.get_by_role("button", name="Sign in / Anmelden").click()
            expect(page.locator('#active-chat-marker [data-ready="true"]')).to_be_attached()
            page.locator("#language").get_by_label("English", exact=True).check()
            page.get_by_role("tab", name="Library", exact=True).click()
            page.locator("#document-table").get_by_text(
                "metadata-review.txt", exact=True
            ).last.click()
            page.locator("#document-metadata-panel").get_by_text(
                "Document metadata", exact=True
            ).click()
            expect(page.locator("#document-metadata")).to_contain_text("embed:test")
            page.locator("#document-tags textarea").fill("Reviewed\nImportant")
            page.locator("#save-document-metadata").click()
            expect(page.locator("#document-metadata")).to_contain_text("Reviewed, Important")
            expect(page.locator("#document-tags textarea")).to_have_value("Reviewed\nImportant")
            assert page.request.get(url + "/account/document/" + doc["document_id"]).status == 200
            page.get_by_text("Metadata filters", exact=True).click()
            page.get_by_label("Tag", exact=True).fill("missing-tag")
            page.locator("#apply-document-filters").click()
            expect(page.locator("#document-table")).not_to_contain_text("metadata-review.txt")
            page.get_by_role("button", name="Reset filters", exact=True).click()
            expect(page.locator("#document-table")).to_contain_text("metadata-review.txt")
            page.get_by_role("tab", name="Sources", exact=True).click()
            panel = page.get_by_role("tabpanel")
            panel.get_by_label("Name", exact=True).fill("Acceptance source")
            panel.get_by_label("Directory path", exact=True).fill(str(directory))
            panel.get_by_label("Automatic synchronization", exact=True).check()
            panel.get_by_label("Sync interval (minutes)", exact=True).fill("17")
            panel.get_by_label("Include patterns (one per line)", exact=True).fill("*.txt")
            panel.get_by_label("Exclude patterns (one per line)", exact=True).fill("*.tmp")
            panel.get_by_role("button", name="Add source", exact=True).click()
            expect(page.locator("#source-table")).to_contain_text("Acceptance source")
            current = next(
                item
                for item in api.get("/api/v1/sources", headers=header).json()
                if item["name"] == "Acceptance source"
            )
            assert (
                current["auto_sync"]
                and current["sync_interval_minutes"] == 17
                and current["include_patterns"] == ["*.txt"]
            )
            page.locator("#source-table").get_by_text("Acceptance source", exact=True).last.click()
            expect(page.get_by_label("Selected source", exact=True)).to_have_value(
                "Acceptance source"
            )
            panel.get_by_label("Automatic synchronization", exact=True).uncheck()
            panel.get_by_label("Sync interval (minutes)", exact=True).fill("23")
            page.locator("#save-source-settings").click()
            page.get_by_role("button", name="Sync now", exact=True).click()
            expect(page.locator("#source-history")).to_contain_text("ok")
            current = api.get("/api/v1/sources/" + current["source_id"], headers=header).json()
            assert (
                not current["auto_sync"]
                and current["sync_interval_minutes"] == 23
                and current["document_count"] == 1
            )
            artifacts = Path(__file__).parents[2] / ".tmp" / "roadmap-ui"
            artifacts.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(artifacts / "source-settings.png"), full_page=True)
            page.set_viewport_size({"width": 390, "height": 844})
            assert page.locator("body").evaluate("element => element.scrollWidth <= innerWidth")
            page.screenshot(path=str(artifacts / "source-settings-mobile.png"), full_page=True)
        finally:
            browser.close()

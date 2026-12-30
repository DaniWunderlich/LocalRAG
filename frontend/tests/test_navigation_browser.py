"""Opt-in browser checks against an isolated in-memory backend, never user chats."""

import importlib
import json
import os
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
import uvicorn
from playwright.sync_api import expect, sync_playwright
from test_pages import BackendDouble, fake_backend

from api_client import BackendClient, BackendError

pytestmark = pytest.mark.skipif(
    os.environ.get("LOCALRAG_UI_TESTS") != "1",
    reason="Set LOCALRAG_UI_TESTS=1 and install Playwright Chromium for isolated UI checks.",
)


@pytest.mark.parametrize(
    "width,height,scale,mode",
    [
        (1440, 1000, 1, "Light"),
        (1048, 939, 1.25, "Dark"),
        (695, 776, 1, "Light"),
        (390, 540, 1, "Dark"),
    ],
)
def test_chat_settings_model_dropdown_stays_next_to_its_field(
    isolated_ui, width, height, scale, mode
):
    url, backend = isolated_ui
    backend.chats.clear()
    backend.documents.clear()
    names = [
        "gemma4-31b-hermes-16k:latest",
        "gemma4-31b-hermes:latest",
        "gemma4:12b-it-qat",
        *[f"local-model-{index}:latest" for index in range(20)],
    ]
    key = backend.create(names[0], 5, 0.2)["conversation_id"]
    models = {
        "models": names,
        "default_model": names[0],
        "defaults": {"top_k": 5, "temperature": 0.2, "max_upload_bytes": 20971520},
    }
    with (
        patch.object(BackendClient, "models", return_value=models),
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch()
        page = browser.new_page(
            viewport={"width": width, "height": height}, device_scale_factor=scale, locale="en-GB"
        )
        try:
            page.goto(url + "?chat=" + key)
            expect(page.locator('#active-chat-marker [data-ready="true"]')).to_be_attached()
            page.locator("#appearance").get_by_label(mode, exact=True).check()
            page.locator("#language").get_by_label("Deutsch", exact=True).check()
            page.locator("#composer textarea").fill("Preserve this unsent draft")
            page.locator("#composer-settings").click()
            dialog = page.locator("#chat-settings")
            expect(dialog).to_be_visible()
            model = dialog.get_by_label("Chat-Modell", exact=True)
            expect(model).to_have_value(names[0])
            if dialog.evaluate("element => element.scrollHeight > element.clientHeight"):
                dialog.evaluate("element => element.scrollTop = 24")
            model.click()
            menu = dialog.get_by_role("listbox")
            expect(menu).to_be_visible()
            expect(menu.locator("..")).to_have_css("opacity", "1")
            artifacts = Path(__file__).parents[2] / ".tmp" / "model-dropdown"
            artifacts.mkdir(parents=True, exist_ok=True)
            page.screenshot(
                path=str(artifacts / f"models-{width}-{height}-{mode}.png"), animations="disabled"
            )
            anchor, popup = model.bounding_box(), menu.bounding_box()
            assert anchor and popup
            gap = min(
                abs(popup["y"] - anchor["y"] - anchor["height"]),
                abs(anchor["y"] - popup["y"] - popup["height"]),
            )
            assert gap <= 16, {"anchor": anchor, "popup": popup, "gap": gap}
            assert abs(popup["x"] - anchor["x"]) <= 16
            assert popup["y"] >= 0 and popup["y"] + popup["height"] <= height
            menu.get_by_role("option", name=names[1], exact=True).click()
            expect(model).to_have_value(names[1])
            dialog.get_by_role("button", name="Änderungen speichern", exact=True).click()
            expect(dialog).to_be_hidden()
            assert backend.chats[key]["model"] == names[1]
            expect(page.locator("#composer textarea")).to_have_value("Preserve this unsent draft")
        finally:
            browser.close()


@pytest.mark.parametrize(
    "width,mode,language",
    [(1440, "Light", "de"), (1440, "Dark", "en"), (390, "Dark", "de"), (390, "Light", "en")],
)
def test_clear_chat_is_in_composer_and_preserves_saved_messages(isolated_ui, width, mode, language):
    url, backend = isolated_ui
    backend.chats.clear()
    backend.documents.clear()
    key = backend.create("chat:test", 5, 0.2)["conversation_id"]
    backend.send(key, "A saved question", "clear-view-test")
    original = list(backend.chats[key]["messages"])
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(
            viewport={"width": width, "height": 900},
            locale="de-DE" if language == "de" else "en-GB",
        )
        try:
            page.goto(url + "?chat=" + key)
            expect(page.locator("#transcript")).to_contain_text("A saved question")
            page.locator("#appearance").get_by_label(
                mode if language == "en" else {"Light": "Hell", "Dark": "Dunkel"}[mode], exact=True
            ).check()
            page.locator("#language").get_by_label(
                "Deutsch" if language == "de" else "English", exact=True
            ).check()
            page.locator("#composer textarea").fill("Keep this unsent draft")
            clear = page.locator("#composer-actions #composer-clear")
            expect(clear).to_be_visible()
            expect(clear).to_have_attribute(
                "aria-label", "Chat leeren" if language == "de" else "Clear chat"
            )
            assert page.locator("#transcript .user-row").first.evaluate(
                "element => getComputedStyle(element, '::before').content"
            ) == ('"DU"' if language == "de" else '"YOU"')
            controls = [
                page.locator(selector)
                for selector in (
                    "#composer-settings",
                    "#composer-library",
                    "#composer-clear",
                    '#composer [data-testid="upload-button"]',
                )
            ]
            boxes = [control.bounding_box() for control in controls]
            assert all(boxes)
            assert all(
                left["x"] + left["width"] <= right["x"] + 2
                for left, right in zip(boxes, boxes[1:], strict=False)
            )
            assert max(box["y"] for box in boxes) - min(box["y"] for box in boxes) < 3
            expect(
                page.locator(
                    '#transcript button[aria-label="Clear"], #transcript button[aria-label="Chat leeren"]'
                )
            ).to_be_hidden()
            artifacts = Path(__file__).parents[2] / ".tmp" / "ui-guidance"
            artifacts.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(artifacts / f"composer-{width}-{mode}-{language}.png"))
            clear.click()
            expect(page.locator("#transcript")).not_to_contain_text("A saved question")
            expect(page.locator("#composer textarea")).to_have_value("Keep this unsent draft")
            assert backend.chats[key]["messages"] == original
            page.reload()
            expect(page.locator("#transcript")).to_contain_text("A saved question")
        finally:
            browser.close()


@pytest.mark.parametrize("language", ["en", "de"])
def test_library_help_temperature_and_appearance_follow_selected_language(isolated_ui, language):
    from guidance import LIBRARY_HELP, TEMPERATURE_HELP
    from localization import translate

    url, _ = isolated_ui

    def tr(text):
        return translate(text, language)

    sections = [
        ("library-filters", "filters"),
        ("kb-panel", "knowledge_bases"),
        ("document-metadata-panel", "metadata"),
        ("doc-preview-panel", "preview"),
        ("library-search", "search"),
    ]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(locale="en-GB", viewport={"width": 1440, "height": 1000})
        try:
            page.goto(url)
            expect(page.locator('#active-chat-marker [data-ready="true"]')).to_be_attached()
            page.locator("#language").get_by_label(
                "Deutsch" if language == "de" else "English", exact=True
            ).check()
            page.get_by_role("tab", name=tr("Library"), exact=True).click()
            for section_id, help_key in sections:
                section = page.locator("#" + section_id)
                header = section.locator(".label-wrap").first
                help_text = section.locator("#" + section_id + "-help")
                if header.get_attribute("aria-expanded") == "true":
                    header.click()
                expect(help_text).to_be_hidden()
                header.hover()
                expect(header).to_have_attribute("title", tr(LIBRARY_HELP[help_key]))
                header.click()
                expect(help_text).to_be_visible()
                expect(help_text).to_have_text(tr(LIBRARY_HELP[help_key]))
                expect(header).to_have_attribute("title", "")
                expect(header).to_have_attribute("aria-describedby", help_text.get_attribute("id"))
            expect(page.locator("#kb-filter input")).to_have_value(tr("All knowledge bases"))
            page.get_by_label(tr("Imported since (YYYY-MM-DD)"), exact=True).fill("invalid date")
            page.locator("#apply-document-filters").click()
            expect(page.locator("#workspace-error textarea")).to_have_value(
                tr("Use dates in YYYY-MM-DD format.")
            )
            page.get_by_role("button", name=tr("Reset filters"), exact=True).click()
            expect(page.locator("#workspace-error")).to_be_hidden()
            expect(
                page.locator("#kb-panel").get_by_role("button", name=tr("Create"), exact=True)
            ).to_be_visible()
            page.get_by_role("tab", name=tr("Settings"), exact=True).click()
            appearance = page.locator("#appearance-help")
            expect(appearance).to_contain_text(
                "Sonne — Hell" if language == "de" else "Sun — Light"
            )
            expect(appearance).to_contain_text(
                "Bildschirm — System" if language == "de" else "Screen — System"
            )
            expect(page.locator("#default-temperature")).to_contain_text(tr(TEMPERATURE_HELP))
            if language == "de":
                artifacts = Path(__file__).parents[2] / ".tmp" / "ui-guidance"
                artifacts.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(artifacts / "settings-de.png"))
            page.get_by_role("tab", name="Chats", exact=True).click()
            page.locator("#composer-settings").click()
            expect(page.locator("#chat-temperature")).to_contain_text(tr(TEMPERATURE_HELP))
            page.locator("#close-chat-settings").click()
            page.get_by_role("tab", name=tr("Assistants & tools"), exact=True).click()
            expect(page.locator("#tools-notice textarea")).to_have_value(tr("Tools ready."))
            expect(page.locator("#assistant-temperature")).to_contain_text(tr(TEMPERATURE_HELP))
            page.get_by_text(tr("Retrieval overrides"), exact=True).click()
            hybrid = page.get_by_label(tr("Hybrid search"), exact=True)
            expect(hybrid).to_have_value(tr("inherit"))
            page.locator("#assistant-name textarea").fill("English profile name stays unchanged")
            hybrid.click()
            page.get_by_role("option", name=tr("on"), exact=True).click()
            page.locator("#language").get_by_label(
                "English" if language == "de" else "Deutsch", exact=True
            ).check()
            other = "en" if language == "de" else "de"
            expect(page.get_by_label(translate("Hybrid search", other), exact=True)).to_have_value(
                translate("on", other)
            )
            expect(page.locator("#assistant-name textarea")).to_have_value(
                "English profile name stays unchanged"
            )
        finally:
            browser.close()


def test_chat_navigation_remains_usable_during_another_chat_generation(isolated_ui):
    url, backend = isolated_ui
    backend.chats.clear()
    first = backend.create("chat:test", 5, 0.2)["conversation_id"]
    second = backend.create("chat:test", 5, 0.2)["conversation_id"]
    backend.update(first, title="Slow chat")
    backend.update(second, title="Other chat")
    started, finish = threading.Event(), threading.Event()

    def delayed(key, text, request_id):
        if key == first:
            started.set()
            assert finish.wait(15)
        return backend.send(key, text, request_id)

    with (
        patch.object(BackendClient, "send_message", side_effect=delayed),
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch()
        page = browser.new_page()
        try:
            page.goto(url + "?chat=" + first)
            expect(page.locator("#chat-title")).to_contain_text("Slow chat")
            page.locator("#composer textarea").fill("A slow question")
            page.locator("#composer textarea").press("Enter")
            assert started.wait(5)
            page.get_by_role("button", name="Other chat", exact=True).click()
            expect(page.locator("#chat-title")).to_contain_text("Other chat")
            page.locator("#composer textarea").fill("Keep this other draft")
            finish.set()
            page.get_by_role("button", name="Refresh", exact=True).click()
            expect(page.get_by_role("button", name="A slow question", exact=True)).to_be_visible()
            page.get_by_role("button", name="A slow question", exact=True).click()
            expect(page.locator("#transcript")).to_contain_text("The release is on Friday.")
            page.get_by_role("button", name="Other chat", exact=True).click()
            expect(page.locator("#composer textarea")).to_have_value("Keep this other draft")
            assert (
                len(backend.chats[first]["messages"]) == 2
                and backend.chats[second]["messages"] == []
            )
        finally:
            finish.set()
            browser.close()


def test_library_upload_hint_follows_backend_limit_in_both_languages(
    isolated_ui: tuple[str, BackendDouble],
) -> None:
    url, _ = isolated_ui
    models = {
        "models": ["chat:test"],
        "default_model": "chat:test",
        "defaults": {"top_k": 7, "temperature": 0.3, "max_upload_bytes": 32 * 1024 * 1024},
    }
    with (
        patch.object(BackendClient, "models", return_value=models),
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch()
        page = browser.new_page(locale="en-GB")
        try:
            page.goto(url)
            expect(page.locator('#active-chat-marker [data-ready="true"]')).to_be_attached()
            page.get_by_role("tab", name="Library", exact=True).click()
            hint = page.locator("#library-upload-hint")
            expect(hint).to_contain_text("Up to 32 MiB per file.")
            page.locator("#language").get_by_label("Deutsch", exact=True).check()
            expect(hint).to_contain_text("Bis zu 32 MiB pro Datei.")
        finally:
            browser.close()


def test_waiting_respects_reduced_motion_and_deliberate_focus_changes(
    isolated_ui: tuple[str, BackendDouble],
) -> None:
    url, backend = isolated_ui
    backend.chats.clear()
    backend.documents.clear()
    started, finish = threading.Event(), threading.Event()

    def delayed_send(key: str, text: str, request_id: str) -> dict[str, object]:
        started.set()
        assert finish.wait(timeout=15)
        return backend.send(key, text, request_id)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(locale="en-GB", reduced_motion="reduce")
        try:
            page.goto(url)
            expect(page.locator('#active-chat-marker [data-ready="true"]')).to_be_attached()
            with patch.object(BackendClient, "send_message", side_effect=delayed_send):
                composer = page.locator("#composer textarea")
                composer.fill("A slow response")
                composer.press("Enter")
                expect(page.locator("#submission-status")).to_be_visible()
                expect(page.locator(".thinking-dots i").first).to_have_css("animation-name", "none")
                expect(composer).to_be_focused()
                appearance = page.locator("#appearance").get_by_label("Dark", exact=True)
                appearance.check()
                expect(appearance).to_be_focused()
                assert started.wait(timeout=1)
                finish.set()
                expect(page.locator("#submission-status")).to_be_hidden()
                expect(composer).to_have_js_property("readOnly", False)
                expect(appearance).to_be_focused()
                expect(composer).not_to_be_focused()
        finally:
            finish.set()
            browser.close()


@pytest.mark.parametrize("send_method", ["button", "enter"])
def test_composer_sends_text_and_renders_answer(
    isolated_ui: tuple[str, BackendDouble], send_method: str
) -> None:
    """Send through the real component event, not just the controller's Python method."""
    url, backend = isolated_ui
    backend.chats.clear()
    backend.documents.clear()
    backend.submissions.clear()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(locale="en-GB")
        page.set_default_timeout(10000)
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            page.goto(url)
            expect(page.locator('#active-chat-marker [data-ready="true"]')).to_be_attached()
            composer = page.locator("#composer textarea")
            composer.fill("When is the release?")
            if send_method == "button":
                page.locator('#composer [data-testid="submit-button"]').click()
            else:
                composer.press("Enter")
            expect(page.locator("#transcript")).to_contain_text("The release is on Friday.")
            assert len(backend.submissions) == 1
            assert backend.submissions[0][1] == "When is the release?"
            expect(composer).to_have_value("")
            expect(composer).to_be_focused()
            page.keyboard.type("A follow-up draft")
            expect(composer).to_have_value("A follow-up draft")
            assert errors == []
        finally:
            browser.close()


def test_shift_enter_composition_and_repeated_enter_preserve_draft(
    isolated_ui: tuple[str, BackendDouble],
) -> None:
    url, backend = isolated_ui
    backend.chats.clear()
    backend.documents.clear()
    backend.submissions.clear()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(locale="en-GB")
        try:
            page.goto(url)
            expect(page.locator('#active-chat-marker [data-ready="true"]')).to_be_attached()
            composer = page.locator("#composer textarea")
            composer.press("Enter")
            assert backend.chats == {}
            composer.fill("First line")
            composer.press("Shift+Enter")
            composer.press_sequentially("Second line")
            expect(composer).to_have_value("First line\nSecond line")
            assert backend.submissions == []
            composer.evaluate("""element => {
                element.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', bubbles:true, isComposing:true}));
                element.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', bubbles:true, repeat:true}));
            }""")
            assert backend.submissions == []
            expect(composer).to_have_value("First line\nSecond line")
            composer.press("Enter")
            expect(page.locator("#transcript")).to_contain_text("The release is on Friday.")
            assert len(backend.submissions) == 1
            assert backend.submissions[0][1] == "First line\nSecond line"
        finally:
            browser.close()


@pytest.mark.parametrize(
    "width,scale,mode,send_method",
    [
        (1440, 1, "Light", "enter"),
        (1048, 1.25, "Dark", "button"),
        (390, 1, "Light", "button"),
        (390, 1, "Dark", "enter"),
    ],
)
def test_processing_status_and_retry_keep_the_question(
    isolated_ui: tuple[str, BackendDouble],
    width: int,
    scale: float,
    mode: str,
    send_method: str,
) -> None:
    url, backend = isolated_ui
    backend.chats.clear()
    backend.documents.clear()
    backend.submissions.clear()
    started, finish = threading.Event(), threading.Event()

    def delayed_send(key: str, text: str, request_id: str) -> dict[str, object]:
        started.set()
        assert finish.wait(timeout=15)
        return backend.send(key, text, request_id)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(
            locale="en-GB", viewport={"width": width, "height": 900}, device_scale_factor=scale
        )
        try:
            page.goto(url)
            expect(page.locator('#active-chat-marker [data-ready="true"]')).to_be_attached()
            expect(page.locator("#scope-notice")).to_contain_text("General chat:")
            page.locator("#appearance").get_by_label(mode, exact=True).check()
            composer = page.locator("#composer textarea")
            with patch.object(BackendClient, "send_message", side_effect=delayed_send):
                composer.fill("A slow response")
                if send_method == "enter":
                    composer.press("Enter")
                else:
                    page.locator('#composer [data-testid="submit-button"]').click()
                expect(page.locator("#submission-status")).to_be_visible()
                expect(page.locator("#submission-status").get_by_role("status")).to_contain_text(
                    "Creating a reply"
                )
                expect(page.locator(".thinking-dots i")).to_have_count(3)
                expect(composer).to_be_enabled()
                expect(composer).to_have_js_property("readOnly", True)
                expect(composer).to_be_focused()
                expect(page.locator("#transcript")).to_have_attribute("aria-busy", "true")
                expect(page.locator('#composer [data-testid="submit-button"]')).to_be_disabled()
                status_box = page.locator("#submission-status").bounding_box()
                composer_box = page.locator("#composer-shell").bounding_box()
                assert (
                    status_box
                    and composer_box
                    and status_box["y"] + status_box["height"] <= composer_box["y"]
                )
                artifacts = Path(__file__).parents[2] / ".tmp" / "reply-status-focus"
                artifacts.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(artifacts / f"waiting-{width}-{mode}.png"))
                assert started.wait(timeout=1)
                finish.set()
                expect(page.locator("#transcript")).to_contain_text("The release is on Friday.")
                expect(page.locator("#submission-status")).to_be_hidden()
                expect(composer).to_be_enabled()
                expect(composer).to_have_value("")
                expect(composer).to_have_js_property("readOnly", False)
                expect(composer).to_be_focused()
                page.keyboard.type("Next draft without clicking")
                expect(composer).to_have_value("Next draft without clicking")
            backend.fail_send = True
            composer.fill("Keep the failed question")
            composer.press("Enter")
            expect(page.locator("#pending-submission")).to_be_visible()
            expect(page.locator("#workspace-error textarea")).to_have_value(
                "Ollama is temporarily unavailable."
            )
            expect(page.locator("#submission-status")).to_be_hidden()
            expect(composer).to_have_value("Keep the failed question")
            expect(composer).to_be_focused()
            expect(composer).to_have_js_property("readOnly", True)
            request_id = backend.submissions[-1][2]
            backend.fail_send = False
            page.get_by_role("button", name="Retry submission", exact=True).click()
            expect(page.locator("#pending-submission")).to_be_hidden()
            expect(composer).to_be_enabled()
            expect(composer).to_have_value("")
            expect(composer).to_be_focused()
            assert backend.submissions[-1][2] == request_id
        finally:
            finish.set()
            backend.fail_send = False
            browser.close()


@pytest.mark.parametrize(
    "width,height,scale,mode",
    [
        (1440, 1000, 1, "Light"),
        (1440, 1000, 1, "Dark"),
        (1048, 985, 1.25, "Light"),
        (1048, 985, 1.25, "Dark"),
        (390, 844, 1, "Light"),
        (390, 844, 1, "Dark"),
    ],
)
def test_selection_borders_and_menu_do_not_change_sidebar_scrolling(
    isolated_ui: tuple[str, BackendDouble], width: int, height: int, scale: float, mode: str
) -> None:
    """Reproduce mouse focus, fractional scaling and clipped menus from the screenshot."""
    url, backend = isolated_ui
    backend.chats.clear()
    backend.documents.clear()
    key = backend.create("chat:test", 5, 0.2)["conversation_id"]
    backend.update(key, title="Selected conversation")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(
            viewport={"width": width, "height": height}, device_scale_factor=scale, locale="en-GB"
        )
        page.set_default_timeout(15000)
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            page.goto(f"{url}/?chat={key}")
            expect(page.locator("#chat-title")).to_contain_text("Selected conversation")
            page.locator("#appearance").get_by_label(mode, exact=True).check()
            appearance = page.locator(f'#appearance label:has(input[value="{mode}"])')
            expect(appearance).to_have_css("outline-style", "none")
            page.locator("#language").get_by_label("Deutsch", exact=True).check()
            expect(page.locator("html")).to_have_attribute("lang", "de")
            language = page.locator('#language label:has(input[value="de"])')
            expect(language).to_have_css("outline-style", "none")
            for control in [appearance, language, page.locator(".chat-row")]:
                borders = control.evaluate("""element => {
                    const css = getComputedStyle(element);
                    return ['Top','Right','Bottom','Left'].map(side =>
                        [css[`border${side}Width`], css[`border${side}Color`]]);
                }""")
                assert all(border == borders[0] for border in borders)
                assert borders[0][0] == "1px"
                expect(control).to_have_css("box-shadow", "none")
            # Keyboard users still receive a visible, unclipped focus indicator.
            page.locator("#composer textarea").focus()
            page.keyboard.press("Tab")
            language.locator("input").focus()
            focused = page.locator("#appearance input:focus-visible, #language input:focus-visible")
            expect(focused).to_have_count(1)
            expect(focused.locator("..")).to_have_css("outline-style", "solid")
            rail = page.locator("#conversation-rail")
            if width <= 900:
                rail.locator(".toggle-button").click()
            scroll_boxes = """() => [...document.querySelectorAll('#conversation-rail, #conversation-rail *')]
                .filter(element => /auto|scroll/.test(getComputedStyle(element).overflowY))
                .map(element => [element.clientHeight, element.scrollHeight, element.clientWidth, element.scrollWidth])"""
            before = page.evaluate(scroll_boxes)
            row = page.locator(".chat-row")
            row.locator("summary").click()
            menu = row.locator(".chat-menu-items")
            expect(menu).to_be_visible()
            assert menu.evaluate("element => element.matches(':popover-open')")
            assert page.evaluate(scroll_boxes) == before
            assert menu.evaluate("element => element.scrollHeight <= element.clientHeight")
            for action in menu.get_by_role("button").all():
                assert action.evaluate("""element => {
                    const b = element.getBoundingClientRect();
                    return b.left >= 0 && b.top >= 0 && b.right <= innerWidth && b.bottom <= innerHeight
                        && element.contains(document.elementFromPoint(b.left + b.width/2, b.top + b.height/2));
                }""")
            artifacts = Path(__file__).parents[2] / ".tmp" / "chat-menu-borders"
            artifacts.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(artifacts / f"menu-{width}-{mode}.png"))
            menu.get_by_role("button", name="Umbenennen", exact=True).click()
            expect(page.get_by_role("dialog")).to_be_visible()
            expect(menu).to_be_hidden()
            page.keyboard.press("Escape")
            expect(page.get_by_role("dialog")).to_be_hidden()
            # A long chat list may scroll, but opening its last menu must add no overflow.
            for index in range(30):
                item = backend.create("chat:test", 5, 0.2)
                backend.update(item["conversation_id"], title=f"Chat {index:02}")
            rail.get_by_role("button", name="Aktualisieren", exact=True).click()
            expect(page.locator(".chat-row")).to_have_count(31)
            last = page.locator(".chat-row").last
            last.locator("summary").scroll_into_view_if_needed()
            before = page.evaluate(scroll_boxes)
            last.locator("summary").click()
            menu = last.locator(".chat-menu-items")
            expect(menu).to_be_visible()
            assert page.evaluate(scroll_boxes) == before
            assert menu.evaluate("""element => {
                const b = element.getBoundingClientRect();
                return b.top >= 0 && b.bottom <= innerHeight;
            }""")
            page.keyboard.press("Escape")
            expect(menu).to_be_hidden()
            assert errors == []
        finally:
            browser.close()


@pytest.fixture(scope="module")
def isolated_ui() -> Iterator[tuple[str, BackendDouble]]:
    """Serve the actual application while replacing only its backend HTTP boundary."""
    with fake_backend() as backend:
        import app as app_module

        app = importlib.reload(app_module).app

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
            thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            deadline = time.monotonic() + 15
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert server.started
            try:
                yield f"http://127.0.0.1:{sock.getsockname()[1]}", backend
            finally:
                server.should_exit = True
                thread.join(timeout=15)


def test_assistant_application_regeneration_and_json_export(
    isolated_ui: tuple[str, BackendDouble],
) -> None:
    """Use native controls and actual download routing with isolated synthetic chats."""
    url, backend = isolated_ui
    backend.chats.clear()
    backend.documents.clear()
    backend.saved_profiles = {"assistants": {}, "prompts": {}}
    original = backend.create("chat:test", 5, 0.2)["conversation_id"]
    backend.send(original, "When is the release?", "question-1")
    other = backend.create("chat:test", 5, 0.2)["conversation_id"]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(locale="en-GB")
        page.set_default_timeout(10000)
        try:
            page.goto(url + "?chat=" + original)
            expect(page.locator('#active-chat-marker [data-ready="true"]')).to_be_attached()
            page.get_by_role("tab", name="Assistants & tools", exact=True).click()
            page.locator("#assistant-name textarea").fill("Research profile")
            page.locator("#assistant-prompt textarea").fill("Answer concisely in German.")
            page.locator("#save-assistant").click()
            expect(page.locator("#tools-notice textarea")).to_have_value("Saved.")
            assert len(backend.saved_profiles["assistants"]) == 1
            page.locator("#apply-assistant").click()
            expect(page.locator("#tools-notice textarea")).to_have_value("Saved.")
            expect(
                page.locator('#active-chat-marker [data-active-chat="' + original + '"]')
            ).to_be_attached()
            # Wait for the applied values to propagate through the serialized callback.
            page.get_by_text("Current chat preferences", exact=True).click()
            expect(page.get_by_label("System prompt", exact=True).last).to_have_value(
                "Answer concisely in German."
            )
            assert backend.chats[other].get("system_prompt", "") == ""
            page.get_by_text("Chat branches and export", exact=True).click()
            page.locator("#regenerate-chat").click()
            expect(page.locator('#active-chat-marker [data-message-count="2"]')).to_be_attached()
            expect(
                page.locator('#active-chat-marker [data-active-chat="' + original + '"]')
            ).not_to_be_attached()
            assert len(backend.chats) == 3
            assert backend.chats[original]["messages"][0]["content"] == "When is the release?"
            page.get_by_label("JSON", exact=True).check()
            page.locator("#export-chat").click()
            link = page.locator("#chat-export a").first
            expect(link).to_be_visible()
            exported = page.request.get(link.get_attribute("href"))
            assert exported.ok
            assert exported.json()["system_prompt"] == "Answer concisely in German."
            page.locator("#language").get_by_label("Deutsch", exact=True).check()
            expect(
                page.get_by_role("tab", name="Assistenten & Werkzeuge", exact=True)
            ).to_be_visible()
            expect(page.locator("#export-chat")).to_have_text("Chat exportieren")
        finally:
            browser.close()


def test_prompt_applied_to_new_chat_preserves_draft_and_analysis_scope(
    isolated_ui: tuple[str, BackendDouble],
) -> None:
    url, backend = isolated_ui
    backend.chats.clear()
    backend.documents.clear()
    backend.saved_profiles = {"assistants": {}, "prompts": {}}
    backend.save_profile(
        "prompts", {"name": "Careful reader", "description": "", "content": "Use short sentences."}
    )
    document = {
        "document_id": "library-doc",
        "filename": "Synthetic plan.txt",
        "status": "indexed",
        "size_bytes": 32,
        "chunk_count": 1,
    }
    result = {
        "answer": '{"documents": [{"filename": "Synthetic plan.txt", "findings": "Friday"}]}',
        "sources": [],
    }
    with (
        patch.object(BackendClient, "documents", return_value=[document]),
        patch.object(BackendClient, "analyse_documents", return_value=result) as analysis_call,
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch()
        page = browser.new_page(locale="en-GB")
        try:
            page.goto(url)
            expect(page.locator('#active-chat-marker [data-ready="true"]')).to_be_attached()
            page.locator("#composer textarea").fill("Keep this unsent question")
            page.get_by_role("tab", name="Assistants & tools", exact=True).click()
            page.get_by_text("Prompt templates", exact=True).click()
            expect(page.locator("#tools-notice textarea")).to_have_value("Tools ready.")
            prompt_selector = page.locator("#prompt-selector").get_by_role("combobox")
            prompt_selector.fill("Careful reader")
            prompt_selector.press("ArrowDown")
            prompt_selector.press("Enter")
            page.get_by_role("button", name="Apply prompt to chat", exact=True).click()
            expect(page.locator('#active-chat-marker [data-active-chat=""]')).not_to_be_attached()
            assert next(iter(backend.chats.values()))["system_prompt"] == "Use short sentences."
            page.get_by_text("Document analysis", exact=True).click()
            page.get_by_label("Synthetic plan.txt", exact=True).check()
            page.locator("#analyse-documents").click()
            expect(page.locator("#analysis-result textarea")).to_have_value(
                result["answer"] + "\n\n[]"
            )
            assert analysis_call.call_args.kwargs["document_ids"] == ["library-doc"]
            assert analysis_call.call_args.kwargs["conversation_id"] in backend.chats
            page.get_by_role("tab", name="Chats", exact=True).click()
            expect(page.locator("#composer textarea")).to_have_value("Keep this unsent question")
        finally:
            browser.close()


@pytest.mark.parametrize("language", ["en", "de"])
@pytest.mark.parametrize("failure", [False, True])
def test_model_comparison_after_new_chat_shows_progress_and_result_or_error(
    isolated_ui, language, failure
):
    url, backend = isolated_ui
    backend.chats.clear()
    backend.documents.clear()
    started, finish = threading.Event(), threading.Event()
    models = {
        "models": ["gemma4:test", "ministral-3:test"],
        "default_model": "gemma4:test",
        "defaults": {"top_k": 5, "temperature": 0.2, "max_upload_bytes": 20971520},
    }
    result = {
        "gemma4:test": {"answer": "First answer", "sources": []},
        "ministral-3:test": {"answer": "Second answer", "sources": []},
    }

    def delayed(key, question, selected):
        assert key is None and question == "Explain the release"
        assert selected == models["models"]
        started.set()
        assert finish.wait(15)
        if failure:
            raise BackendError("The local model is unavailable. Retry.")
        return result

    with (
        patch.object(BackendClient, "models", return_value=models),
        patch.object(BackendClient, "compare_models", side_effect=delayed),
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch()
        page = browser.new_page(locale="en-GB")
        try:
            page.goto(url)
            expect(page.locator('#active-chat-marker [data-ready="true"]')).to_be_attached()
            page.locator("#language").get_by_label(
                "Deutsch" if language == "de" else "English", exact=True
            ).check()
            page.locator("#composer textarea").fill("Keep this unsent draft")
            page.get_by_role(
                "tab",
                name="Assistenten & Werkzeuge" if language == "de" else "Assistants & tools",
                exact=True,
            ).click()
            expect(page.locator("#tools-notice textarea")).to_have_value(
                "Werkzeuge bereit." if language == "de" else "Tools ready."
            )
            page.get_by_text(
                "Lokale Modelle vergleichen" if language == "de" else "Compare local models",
                exact=True,
            ).click()
            page.get_by_label(
                "Frage für Modellvergleich" if language == "de" else "Comparison question",
                exact=True,
            ).fill("Explain the release")
            button = page.get_by_role(
                "button",
                name="Modelle vergleichen" if language == "de" else "Compare models",
                exact=True,
            )
            button.click()
            output = page.get_by_label(
                "Modellantworten und Quellen" if language == "de" else "Model answers and sources",
                exact=True,
            )
            expect(output).to_have_value(
                "Modelle werden verglichen…" if language == "de" else "Comparing models…"
            )
            assert started.wait(1)
            expect(button).to_be_disabled()
            finish.set()
            expect(output).to_have_value(
                "The local model is unavailable. Retry."
                if failure
                else json.dumps(result, indent=2, ensure_ascii=False)
            )
            expect(button).to_be_enabled()
            assert backend.chats == {}
            page.get_by_role("tab", name="Chats", exact=True).click()
            expect(page.locator("#composer textarea")).to_have_value("Keep this unsent draft")
        finally:
            finish.set()
            browser.close()


def test_model_comparison_keeps_transcript_and_search_finds_message_content(
    isolated_ui: tuple[str, BackendDouble],
) -> None:
    url, backend = isolated_ui
    backend.chats.clear()
    backend.documents.clear()
    original = backend.create("chat:test", 5, 0.2)["conversation_id"]
    backend.send(original, "Find the release date", "request-id")
    backend.update(original, title="Planning")
    original_messages = list(backend.chats[original]["messages"])
    models = {
        "models": ["chat:test", "chat:other"],
        "default_model": "chat:test",
        "defaults": {"top_k": 5, "temperature": 0.2, "max_upload_bytes": 20971520},
    }
    comparison = {
        "chat:test": {"answer": "First answer", "sources": []},
        "chat:other": {"answer": "Second answer", "sources": []},
    }
    with (
        patch.object(BackendClient, "models", return_value=models),
        patch.object(BackendClient, "compare_models", return_value=comparison) as compare_call,
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch()
        page = browser.new_page(locale="en-GB")
        try:
            page.goto(url + "?chat=" + original)
            expect(page.locator('#active-chat-marker [data-ready="true"]')).to_be_attached()
            page.get_by_role("tab", name="Assistants & tools", exact=True).click()
            expect(page.locator("#tools-notice textarea")).to_have_value("Tools ready.")
            page.get_by_text("Compare local models", exact=True).click()
            page.get_by_label("Comparison question", exact=True).fill("Explain the release")
            page.get_by_role("button", name="Compare models", exact=True).click()
            expect(page.get_by_label("Model answers and sources", exact=True)).to_have_value(
                json.dumps(comparison, indent=2, ensure_ascii=False)
            )
            assert compare_call.call_args.args == (
                original,
                "Explain the release",
                ["chat:test", "chat:other"],
            )
            assert backend.chats[original]["messages"] == original_messages
            rail = page.locator("#conversation-rail")
            if not rail.evaluate("element => element.classList.contains('open')"):
                rail.locator(".toggle-button").click()
            page.locator("#find-chat textarea").fill("Friday")
            expect(page.locator("#conversation-list button.chat-select")).to_have_text("Planning")
        finally:
            browser.close()


@pytest.mark.parametrize(
    "width,height,scale,mode",
    [
        (1440, 1000, 1, "Light"),
        (1440, 1000, 1, "Dark"),
        (1048, 939, 1.25, "Light"),
        (1048, 939, 1.25, "Dark"),
        (390, 844, 1, "Light"),
        (390, 844, 1, "Dark"),
    ],
)
def test_folder_dialog_is_compact_and_controls_do_not_overlap(
    isolated_ui: tuple[str, BackendDouble], width: int, height: int, scale: float, mode: str
) -> None:
    """Keep folder selection in normal dialog flow, including creating and reusing folders."""
    url, backend = isolated_ui
    backend.chats.clear()
    backend.documents.clear()
    key = backend.create("chat:test", 5, 0.2)["conversation_id"]
    backend.update(key, title="Strassensperrung Bülach")
    for folder in ["Arbeit", "Privat"]:
        item = backend.create("chat:test", 5, 0.2)
        backend.update(item["conversation_id"], title=f"Existing {folder}", folder=folder)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(
            viewport={"width": width, "height": height}, device_scale_factor=scale, locale="en-GB"
        )
        page.set_default_timeout(15000)
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            page.goto(f"{url}/?chat={key}")
            expect(page.locator("#chat-title")).to_contain_text("Strassensperrung Bülach")
            page.locator("#appearance").get_by_label(mode, exact=True).check()
            page.locator("#language").get_by_label("Deutsch", exact=True).check()
            expect(page.locator("html")).to_have_attribute("lang", "de")
            page.locator("#composer textarea").fill("Keep this draft")
            rail = page.locator("#conversation-rail")

            def open_move() -> None:
                if not rail.evaluate("element => element.classList.contains('open')"):
                    rail.locator(".toggle-button").click()
                row = page.locator(".chat-row").filter(has=page.locator(f'[data-chat="{key}"]'))
                row.locator("summary").click()
                row.get_by_role("button", name="In Ordner verschieben", exact=True).click()

            open_move()
            dialog = page.get_by_role("dialog")
            expect(dialog).to_be_visible()
            expect(dialog.locator("#chat-manager-title")).to_have_text("In Ordner verschieben")
            expect(dialog.locator("#chat-manager-context")).to_have_text("Strassensperrung Bülach")
            expect(dialog.locator("#manager-name")).to_be_hidden()
            expect(dialog.get_by_role("button", name="Chat löschen", exact=True)).to_have_count(0)
            expect(dialog.get_by_role("combobox")).to_have_count(0)
            dialog.get_by_label("Arbeit", exact=True).check()
            dialog.get_by_role("button", name="Chat verschieben", exact=True).click()
            expect(dialog).to_be_hidden()
            assert backend.chats[key]["folder"] == "Arbeit"
            assert backend.chats[key]["title"] == "Strassensperrung Bülach"
            open_move()
            expect(dialog.get_by_label("Arbeit", exact=True)).to_be_checked()
            dialog.get_by_label("Neuen Ordner erstellen", exact=True).check()
            expect(dialog.locator("#manager-new-folder textarea")).to_be_visible()
            artifacts = Path(__file__).parents[2] / ".tmp" / "folder-dialog"
            artifacts.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(artifacts / f"move-{width}-{mode}.png"))
            dialog.get_by_role("button", name="Chat verschieben", exact=True).click()
            expect(dialog.locator("#manager-notice")).to_contain_text("Gib einen Ordnernamen ein.")
            expect(page.locator("#workspace-error")).to_be_hidden()
            dialog.locator("#manager-new-folder textarea").fill("Dokumente")
            # The list, new-name field and action buttons occupy separate vertical regions.
            bounds = dialog.bounding_box()
            assert bounds and bounds["x"] >= 12 and bounds["y"] >= 12
            assert bounds["x"] + bounds["width"] <= width - 12
            assert bounds["y"] + bounds["height"] <= height - 12
            for selector in [
                "#manager-folder label",
                "#manager-new-folder textarea",
                "#manager-actions button",
            ]:
                for control in dialog.locator(selector).all():
                    assert control.evaluate("""element => {
                        const b = element.getBoundingClientRect();
                        return element.contains(document.elementFromPoint(b.left+b.width/2, b.top+b.height/2));
                    }""")
            assert dialog.evaluate(
                "element => element.scrollWidth <= element.clientWidth && element.scrollHeight <= element.clientHeight"
            )
            page.screenshot(path=str(artifacts / f"validation-{width}-{mode}.png"))
            dialog.get_by_role("button", name="Chat verschieben", exact=True).click()
            expect(dialog).to_be_hidden()
            assert backend.chats[key]["folder"] == "Dokumente"
            expect(page.locator("#composer textarea")).to_have_value("Keep this draft")
            open_move()
            expect(dialog.get_by_label("Dokumente", exact=True)).to_be_checked()
            dialog.get_by_label("Privat", exact=True).check()
            dialog.get_by_role("button", name="Abbrechen", exact=True).click()
            expect(dialog).to_be_hidden()
            assert backend.chats[key]["folder"] == "Dokumente"
            assert errors == []
        finally:
            browser.close()


@pytest.mark.parametrize(
    "width,mode", [(1440, "Light"), (1440, "Dark"), (390, "Light"), (390, "Dark")]
)
def test_icons_localization_and_sidebar_management(
    isolated_ui: tuple[str, BackendDouble], width: int, mode: str
) -> None:
    url, backend = isolated_ui
    backend.chats.clear()
    backend.documents.clear()
    for title in ["Open conversation", "Manage this conversation"]:
        item = backend.create("chat:test", 5, 0.2)
        backend.update(item["conversation_id"], title=title)
    first, target = list(backend.chats)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": 900}, locale="en-GB")
        page.set_default_timeout(15000)
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            page.goto(f"{url}/?chat={first}")
            expect(page.locator("#chat-title")).to_contain_text("Open conversation")
            page.locator("#appearance").get_by_label(mode, exact=True).check()
            page.locator("#composer textarea").fill("Preserve this draft")
            page.locator("#language").get_by_label("Deutsch", exact=True).check()
            expect(page.locator("html")).to_have_attribute("lang", "de")
            expect(page.locator("#composer textarea")).to_have_attribute(
                "placeholder", "Stelle eine Frage oder hänge Dokumente an"
            )
            expect(page.locator("#composer textarea")).to_have_value("Preserve this draft")
            expect(page.locator(f'#appearance input[value="{mode}"]')).to_be_checked()
            assert page.locator("body").evaluate(
                "element => element.classList.contains('dark')"
            ) == (mode == "Dark")
            rail = page.locator("#conversation-rail")
            if width <= 900:
                rail.locator(".toggle-button").click()
            expect(page.locator("#find-chat textarea")).to_have_css("border-top-width", "0px")
            expect(page.locator("#find-chat textarea")).to_have_css(
                "background-color", "rgba(0, 0, 0, 0)"
            )
            row = page.locator(".chat-row").filter(has_text="Manage this conversation")
            row.locator("summary").click()
            row.get_by_role("button", name="Umbenennen", exact=True).click()
            dialog = page.get_by_role("dialog")
            expect(dialog).to_be_visible()
            expect(rail).to_have_js_property("inert", True)
            dialog.locator("#manager-name textarea").fill("Projektplanung")
            dialog.get_by_role("button", name="Änderungen speichern", exact=True).click()
            expect(dialog).to_be_hidden()
            row = page.locator(".chat-row").filter(has_text="Projektplanung")
            row.locator("summary").click()
            row.get_by_role("button", name="In Ordner verschieben", exact=True).click()
            dialog.get_by_label("Neuen Ordner erstellen", exact=True).check()
            dialog.locator("#manager-new-folder textarea").fill("Arbeit")
            dialog.get_by_role("button", name="Chat verschieben", exact=True).click()
            expect(dialog).to_be_hidden()
            expect(page.locator(".chat-folder > summary")).to_contain_text("Arbeit")
            expect(page.locator(f'#appearance input[value="{mode}"]')).to_be_checked()
            assert backend.chats[target]["folder"] == "Arbeit"
            assert backend.chats[target]["title"] == "Projektplanung"
            expect(page.locator("#chat-title")).to_contain_text("Open conversation")
            expect(page.locator("#composer textarea")).to_have_value("Preserve this draft")
            # Reload proves browser preferences and backend folder assignments restore together.
            if width == 1440:
                row = page.locator(".chat-row").filter(has_text="Projektplanung")
                row.locator("summary").click()
                row.get_by_role("button", name="In Ordner verschieben", exact=True).click()
                dialog.get_by_label("Ohne Ordner", exact=True).check()
                dialog.get_by_role("button", name="Chat verschieben", exact=True).click()
                expect(dialog).to_be_hidden()
                expect(page.locator(".chat-folder")).to_have_count(0)
                assert backend.chats[target]["folder"] == ""
                row.locator("summary").click()
                row.get_by_role("button", name="In Ordner verschieben", exact=True).click()
                dialog.get_by_label("Neuen Ordner erstellen", exact=True).check()
                dialog.locator("#manager-new-folder textarea").fill("Arbeit")
                dialog.get_by_role("button", name="Chat verschieben", exact=True).click()
                expect(dialog).to_be_hidden()
            artifacts = Path(__file__).parents[2] / ".tmp" / "chat-management"
            artifacts.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(artifacts / f"folders-de-{width}-{mode}.png"))
            page.reload()
            expect(page.locator("html")).to_have_attribute("lang", "de")
            expect(page.locator(".chat-folder > summary")).to_contain_text("Arbeit")
            if width <= 900:
                rail.locator(".toggle-button").click()
            row = page.locator(".chat-row").filter(has_text="Projektplanung")
            row.locator("summary").click()
            row.get_by_role("button", name="Chat löschen", exact=True).click()
            expect(dialog).to_be_visible()
            dialog.get_by_role("button", name="Chat löschen", exact=True).click()
            expect(dialog.locator("#manager-notice")).to_contain_text("Bestätige")
            assert target in backend.chats
            dialog.get_by_label("Diesen Chat und seine privaten Dateien löschen").check()
            dialog.get_by_role("button", name="Chat löschen", exact=True).click()
            expect(dialog).to_be_hidden()
            expect(page.locator(".chat-folder")).to_have_count(0)
            assert target not in backend.chats and first in backend.chats
            if width <= 900:
                rail.locator(".toggle-button").click()
            page.locator("#language").get_by_label("English", exact=True).check()
            expect(page.locator("html")).to_have_attribute("lang", "en")
            expect(page.locator("#new-chat")).to_have_text("New chat")
            assert page.locator("body").evaluate("element => element.scrollWidth <= innerWidth")
            # Native HTML selection still restores each chat's own draft.
            page.locator("#composer textarea").fill("Draft in the first chat")
            if width <= 900:
                rail.locator(".toggle-button").click()
            page.locator("#new-chat").click()
            expect(page.locator("#chat-title")).to_contain_text("New chat")
            page.locator("#composer textarea").fill("Draft in the new chat")
            if width <= 900:
                rail.locator(".toggle-button").click()
            page.get_by_role("button", name="Open conversation", exact=True).click()
            expect(page.locator("#chat-title")).to_contain_text("Open conversation")
            expect(page.locator("#composer textarea")).to_have_value("Draft in the first chat")
            page.screenshot(path=str(artifacts / f"workspace-{width}-{mode}.png"))
            assert errors == []
        finally:
            browser.close()

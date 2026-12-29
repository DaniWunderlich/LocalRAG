"""Native Gradio components for the local conversation and document workspace."""

import json
from collections.abc import Callable, Iterator
from html import escape
from pathlib import Path
from typing import Any

import gradio as gr

from api_client import BackendError
from chat_tools import build_chat_tools
from configuration import upload_size_label
from guidance import APPEARANCE_HELP, LIBRARY_HELP, LIBRARY_SECTION_IDS, TEMPERATURE_HELP
from identity import server_mode
from localization import GERMAN, translate
from navigation import RAIL_JS, chat_navigation
from workspace import (
    FILE_TYPES,
    Draft,
    Session,
    Workspace,
    document_rows,
    source_details,
    transcript,
)

ASSETS = Path(__file__).parent / "assets"
ROOT = Path(__file__).parent


def reading_theme() -> gr.themes.Base:
    """Use local system fonts and the established paper, ink and evergreen palette."""
    return gr.themes.Base(
        font=["Segoe UI", "system-ui", "sans-serif"],
        font_mono=["Cascadia Code", "Consolas", "monospace"],
    ).set(
        body_background_fill="#faf9f6",
        body_background_fill_dark="#171c19",
        body_text_color="#232c28",
        body_text_color_dark="#ebeee9",
        body_text_color_subdued="#59645d",
        body_text_color_subdued_dark="#b2beb4",
        block_background_fill="#faf9f6",
        block_background_fill_dark="#171c19",
        background_fill_primary="#ffffff",
        background_fill_primary_dark="#202722",
        background_fill_secondary="#eeede7",
        background_fill_secondary_dark="#252d28",
        block_border_color="#d4d9d1",
        block_border_color_dark="#46544b",
        border_color_primary="#d4d9d1",
        border_color_primary_dark="#46544b",
        input_background_fill="#ffffff",
        input_background_fill_dark="#252d28",
        input_border_color="#d4d9d1",
        input_border_color_dark="#46544b",
        input_border_color_focus="#d4d9d1",
        input_border_color_focus_dark="#46544b",
        input_placeholder_color="#59645d",
        input_placeholder_color_dark="#b2beb4",
        input_shadow="none",
        input_shadow_focus="none",
        input_shadow_dark="none",
        input_shadow_focus_dark="none",
        button_primary_background_fill="#245b49",
        button_primary_background_fill_dark="#8fc7af",
        button_primary_background_fill_hover="#1d4c3c",
        button_primary_background_fill_hover_dark="#a5d4be",
        button_primary_text_color="#ffffff",
        button_primary_text_color_dark="#17231c",
        button_primary_border_color="#245b49",
        button_primary_border_color_dark="#8fc7af",
        button_secondary_background_fill="#ffffff",
        button_secondary_background_fill_dark="#252d28",
        button_secondary_text_color="#232c28",
        button_secondary_text_color_dark="#ebeee9",
        button_secondary_border_color="#d4d9d1",
        button_secondary_border_color_dark="#46544b",
        shadow_drop="none",
        shadow_drop_lg="none",
        button_primary_shadow="none",
        button_secondary_shadow="none",
        link_text_color="#245b49",
        link_text_color_dark="#8fc7af",
    )


def create_workspace(workspace: Workspace | None = None) -> gr.Blocks:
    """Build callbacks around an HTTP client and an independent state per browser."""
    controller = workspace or Workspace()
    demo = gr.Blocks(
        title="Local RAG", analytics_enabled=False, fill_height=True, delete_cache=(3600, 86400)
    )
    with demo:
        state = gr.State(Session())
        requested_chat = gr.Textbox(visible=False)
        with gr.Sidebar(label="Conversations", open=False, elem_id="conversation-rail", width=280):
            gr.HTML(
                '<div class="wordmark">LOCAL RAG</div><p class="muted">Your documents. Your conversations.</p>'
            )
            new_chat = gr.Button(
                "New chat", variant="primary", icon=ASSETS / "add.svg", elem_id="new-chat"
            )
            find_chat = gr.Textbox(
                label="Find a chat",
                max_length=200,
                placeholder="Find a chat",
                show_label=False,
                container=False,
                elem_id="find-chat",
            )
            chats = gr.HTML(
                "",
                elem_id="conversation-list",
                js_on_load=RAIL_JS,
            )
            refresh = gr.Button("Refresh", size="sm")
            service_notice = gr.Markdown(elem_id="service-notice")
        with gr.Row(elem_id="workspace-header"):
            gr.HTML(
                '<a href="#conversation-workspace" class="skip-link">Skip to conversation</a><span class="wordmark">LOCAL RAG</span>'
            )
            appearance_control = gr.Radio(
                [("☀", "Light"), ("☾", "Dark"), ("▣", "System")],
                value="System",
                label="Appearance",
                show_label=False,
                container=False,
                elem_id="appearance",
                interactive=False,
            )
            language_control = gr.Radio(
                [("🇩🇪", "de"), ("🇬🇧", "en")],
                value="en",
                label="Language",
                show_label=False,
                container=False,
                elem_id="language",
                min_width=90,
            )
        error = gr.Textbox(
            label="Workspace notice", interactive=False, visible=False, elem_id="workspace-error"
        )
        marker = gr.HTML('<span data-active-chat=""></span>', elem_id="active-chat-marker")
        with gr.Tabs(elem_id="workspace-tabs") as tabs:
            with gr.Tab("Chats", id="chats"), gr.Column(elem_id="conversation-workspace"):
                title = gr.Markdown("# New chat", elem_id="chat-title")
                with gr.Accordion("Chat documents", open=False, visible=False) as attachment_panel:
                    attachment_table = gr.Dataframe(
                        headers=["Filename", "Size", "Excerpts", "Status", "Error"],
                        datatype=["str", "str", "number", "str", "str"],
                        type="array",
                        interactive=False,
                        max_height=180,
                        elem_id="attachment-table",
                    )
                    attachment_selection = gr.Textbox(
                        label="Selected attachment", interactive=False
                    )
                    detach_confirm = gr.Checkbox(label="Remove this attachment from the chat")
                    detach = gr.Button("Remove attachment", size="sm")
                    retry_attachment = gr.Button("Retry attachment indexing", size="sm")
                    cancel_attachment = gr.Button("Cancel attachment indexing", size="sm")
                chat = gr.Chatbot(
                    label="Conversation",
                    show_label=False,
                    layout="panel",
                    height="100%",
                    buttons=["copy"],
                    feedback_options=[],
                    allow_file_downloads=False,
                    allow_tags=False,
                    autoscroll=True,
                    elem_id="transcript",
                    placeholder="Ask a question to start. Attach documents for answers based on your files.",
                )
                with gr.Column(visible=False, elem_id="pending-submission") as pending_panel:
                    gr.Markdown(
                        "The unfinished submission stays with this chat. Retry it using the same request ID, or discard it."
                    )
                    with gr.Row():
                        retry = gr.Button(
                            "Retry submission", variant="primary", elem_id="retry-submission"
                        )
                        discard = gr.Button("Discard draft")
                submission_status = gr.HTML(
                    visible=False, elem_id="submission-status", js_on_load=None
                )
                stop_generating = gr.Button(
                    "Stop generating",
                    visible=False,
                    elem_id="stop-generating",
                    size="sm",
                    variant="stop",
                )
                with gr.Column(elem_id="composer-shell"):
                    composer = gr.MultimodalTextbox(
                        label="Message",
                        show_label=False,
                        placeholder="Ask a question, or attach documents",
                        file_types=FILE_TYPES,
                        file_count="multiple",
                        sources=["upload"],
                        lines=2,
                        max_lines=8,
                        max_plain_text_length=8000,
                        interactive=True,
                        elem_id="composer",
                    )
                    with gr.Row(elem_id="composer-actions"):
                        settings = gr.Button(
                            "Chat model and settings",
                            icon=ASSETS / "settings.svg",
                            min_width=40,
                            scale=0,
                            elem_id="composer-settings",
                            elem_classes="icon-button",
                        )
                        library = gr.Button(
                            "Include shared library",
                            icon=ASSETS / "library.svg",
                            min_width=40,
                            scale=0,
                            elem_id="composer-library",
                            elem_classes="icon-button",
                        )
                        clear_chat = gr.Button(
                            "Clear chat",
                            icon=ASSETS / "trash.svg",
                            min_width=40,
                            scale=0,
                            elem_id="composer-clear",
                            elem_classes="icon-button",
                        )
                    # Register both states on the live component before callback updates.
                    library_icons = {
                        False: library.icon,
                        True: library.serve_static_file(ASSETS / "library-check.svg"),
                    }
                    for icon in library_icons.values():
                        if icon:
                            library.keep_in_cache.add(icon["path"])
                    gr.HTML(
                        '<button id="jump-to-latest" type="button" aria-label="Jump to latest message" title="Jump to latest message" hidden><svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 5v14m-6-6 6 6 6-6" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg></button>',
                        elem_id="jump-control",
                    )
                scope_notice = gr.Markdown(visible=False, elem_id="scope-notice")
            with gr.Tab("Library", id="library"):
                gr.Markdown(
                    "# Document library\nDocuments here can be included in any chat. Chat attachments stay with their conversation."
                )
                library_upload = gr.File(
                    label="Add documents",
                    file_count="multiple",
                    file_types=FILE_TYPES,
                    type="filepath",
                )
                upload = gr.Button("Add to library", variant="primary")
                library_hint = gr.Markdown(elem_id="library-upload-hint")
                library_statistics = gr.Markdown(elem_id="library-statistics")
                with gr.Accordion(
                    "Metadata filters",
                    open=False,
                    elem_id="library-filters",
                    elem_classes="library-section",
                ):
                    gr.Markdown(
                        LIBRARY_HELP["filters"],
                        elem_id="library-filters-help",
                        elem_classes="library-section-help",
                    )
                    with gr.Row():
                        filter_type = gr.Dropdown(
                            label="File type",
                            choices=[("All types", "")],
                            value="",
                            interactive=True,
                        )
                        filter_status = gr.Dropdown(
                            label="Indexing status",
                            choices=[
                                ("All statuses", ""),
                                *[
                                    (value, value)
                                    for value in (
                                        "queued",
                                        "processing",
                                        "indexed",
                                        "failed",
                                        "cancelled",
                                    )
                                ],
                            ],
                            value="",
                            interactive=True,
                        )
                        filter_tag = gr.Textbox(label="Tag")
                        filter_source = gr.Dropdown(
                            label="Document source",
                            choices=[("All sources", "")],
                            value="",
                            interactive=True,
                        )
                    with gr.Row():
                        filter_since = gr.Textbox(label="Imported since (YYYY-MM-DD)")
                        filter_until = gr.Textbox(label="Imported until (YYYY-MM-DD)")
                        filter_min = gr.Number(label="Minimum size (KiB)", value=0, minimum=0)
                        filter_max = gr.Number(label="Maximum size (KiB)", value=None, minimum=0)
                    apply_filters = gr.Button("Apply filters", elem_id="apply-document-filters")
                    reset_filters = gr.Button("Reset filters")
                with gr.Accordion(
                    "Knowledge bases", open=True, elem_id="kb-panel", elem_classes="library-section"
                ):
                    gr.Markdown(
                        LIBRARY_HELP["knowledge_bases"],
                        elem_id="kb-panel-help",
                        elem_classes="library-section-help",
                    )
                    kb_filter = gr.Dropdown(
                        label="Filter by knowledge base",
                        choices=[],
                        value=None,
                        allow_custom_value=False,
                        interactive=True,
                        elem_id="kb-filter",
                    )
                    kb_table = gr.Dataframe(
                        headers=["Name", "Documents"],
                        datatype=["str", "number"],
                        type="array",
                        interactive=False,
                        max_height=160,
                        elem_id="kb-table",
                    )
                    kb_selection = gr.Textbox(label="Selected knowledge base", interactive=False)
                    with gr.Row():
                        kb_new_name = gr.Textbox(
                            label="New knowledge base name",
                            placeholder="Name…",
                            max_length=120,
                            show_label=False,
                            scale=4,
                        )
                        kb_create = gr.Button("Create", size="sm", scale=1)
                    kb_delete_confirm = gr.Checkbox(
                        label="Delete this knowledge base (documents stay in library)"
                    )
                    kb_delete = gr.Button("Delete knowledge base", size="sm", variant="stop")
                    kb_description = gr.Textbox(
                        label="Knowledge base description", lines=2, max_length=500
                    )
                    kb_save = gr.Button("Save knowledge base", size="sm")
                find_document = gr.Textbox(
                    label="Find a document", placeholder="Find a document", show_label=False
                )
                document_table = gr.Dataframe(
                    headers=["Filename", "Size", "Excerpts", "Status", "Error"],
                    datatype=["str", "str", "number", "str", "str"],
                    type="array",
                    interactive=False,
                    elem_id="document-table",
                )
                document_selection = gr.Textbox(label="Selected document", interactive=False)
                with gr.Accordion(
                    "Document metadata",
                    open=False,
                    elem_id="document-metadata-panel",
                    elem_classes="library-section",
                ):
                    gr.Markdown(
                        LIBRARY_HELP["metadata"],
                        elem_id="document-metadata-panel-help",
                        elem_classes="library-section-help",
                    )
                    document_metadata = gr.Dataframe(
                        headers=["Property", "Value"],
                        datatype=["str", "str"],
                        type="array",
                        interactive=False,
                        elem_id="document-metadata",
                    )
                    document_tags = gr.Textbox(
                        label="Tags (one per line)", lines=3, elem_id="document-tags"
                    )
                    document_kbs = gr.Dropdown(
                        label="Manual knowledge base assignments",
                        choices=[],
                        multiselect=True,
                        interactive=True,
                        elem_id="document-kb-assignments",
                    )
                    save_document_metadata = gr.Button(
                        "Save document metadata", elem_id="save-document-metadata"
                    )
                    original_link = gr.Markdown(elem_id="document-original")
                with gr.Row():
                    retry_document_confirm = gr.Checkbox(label="Retry indexing")
                    retry_document_btn = gr.Button("Retry indexing", size="sm")
                    cancel_document_confirm = gr.Checkbox(label="Cancel indexing")
                    cancel_document_btn = gr.Button("Cancel indexing", size="sm", variant="stop")
                delete_document_confirm = gr.Checkbox(
                    label="Delete the selected original and its index"
                )
                delete_document = gr.Button("Delete document", size="sm")
                with gr.Accordion(
                    "Document preview",
                    open=False,
                    elem_id="doc-preview-panel",
                    elem_classes="library-section",
                ):
                    gr.Markdown(
                        LIBRARY_HELP["preview"],
                        elem_id="doc-preview-panel-help",
                        elem_classes="library-section-help",
                    )
                    preview_btn = gr.Button("Show document preview", size="sm")
                    chunks_btn = gr.Button("Show indexed chunks", size="sm")
                    preview_text = gr.Textbox(
                        label="Extracted text",
                        lines=12,
                        interactive=False,
                        elem_id="doc-preview-text",
                    )
                with gr.Accordion(
                    "Search library",
                    open=False,
                    elem_id="library-search",
                    elem_classes="library-section",
                ):
                    gr.Markdown(
                        LIBRARY_HELP["search"],
                        elem_id="library-search-help",
                        elem_classes="library-section-help",
                    )
                    query = gr.Textbox(label="Question or search terms", max_length=8000)
                    search = gr.Button("Find excerpts")
                    search_results = gr.HTML()
            with gr.Tab("Settings", id="settings"):
                if server_mode():
                    gr.Markdown("[Account, users and sharing](/account) · [Sign out](/logout)")
                gr.Markdown(
                    "# Settings\nEach saved chat keeps its own model, document scope and generation settings."
                )
                gr.Markdown(APPEARANCE_HELP, elem_id="appearance-help")
                show_sources = gr.Checkbox(label="Show source excerpts", value=True)
                gr.Markdown("## New chat defaults")
                default_model = gr.Dropdown(label="Chat model", choices=[], interactive=True)
                default_top_k = gr.Slider(1, 20, step=1, value=5, label="Maximum source excerpts")
                default_temperature = gr.Slider(
                    0,
                    1,
                    step=0.05,
                    value=0.2,
                    label="Temperature",
                    info=TEMPERATURE_HELP,
                    elem_id="default-temperature",
                )
                save_defaults = gr.Button("Save defaults")
                gr.Markdown(
                    "These defaults and reading preferences apply to this browser session. The embedding model is managed by the backend to keep the document index compatible."
                )
            with gr.Tab("Assistants & tools", id="tools") as tools_tab:
                tool_events, refresh_tools = build_chat_tools(controller, state, composer)
            with gr.Tab("Sources", id="sources"):
                gr.Markdown(
                    "# Document sources\nWatch local directories and sync them automatically into the library."
                )
                source_table = gr.Dataframe(
                    headers=["Name", "Path", "Docs", "Auto-sync", "Last sync", "Status"],
                    datatype=["str", "str", "number", "bool", "str", "str"],
                    type="array",
                    interactive=False,
                    elem_id="source-table",
                )
                source_selection = gr.Textbox(label="Selected source", interactive=False)
                with gr.Row():
                    sync_now_btn = gr.Button("Sync now", size="sm", variant="primary")
                    delete_source_confirm = gr.Checkbox(label="Delete this source")
                    delete_source_btn = gr.Button("Delete source", size="sm", variant="stop")
                sync_result = gr.Markdown(elem_id="sync-result")
                gr.Markdown("### Source settings")
                gr.Markdown(
                    "Select a source to edit its settings, or enter details and choose Add source. Changes apply on the next sync."
                )
                with gr.Row():
                    source_new_name = gr.Textbox(label="Name", placeholder="My docs", scale=2)
                    source_new_path = gr.Textbox(
                        label="Directory path", placeholder="/home/user/docs", scale=4
                    )
                    source_add_btn = gr.Button("Add source", size="sm", variant="primary", scale=1)
                source_kbs = gr.Dropdown(
                    label="Source knowledge bases",
                    choices=[],
                    multiselect=True,
                    interactive=True,
                    elem_id="source-kbs",
                )
                with gr.Row():
                    source_enabled = gr.Checkbox(label="Source enabled", value=True)
                    source_auto = gr.Checkbox(label="Automatic synchronization", value=False)
                    source_interval = gr.Number(
                        label="Sync interval (minutes)",
                        value=60,
                        minimum=1,
                        maximum=10080,
                        precision=0,
                    )
                    source_deleted = gr.Dropdown(
                        label="When a source file is deleted",
                        choices=[
                            ("Remove unreferenced documents", "remove"),
                            ("Keep documents", "keep"),
                        ],
                        value="remove",
                        interactive=True,
                    )
                with gr.Row():
                    source_include = gr.Textbox(
                        label="Include patterns (one per line)", value="*", lines=3
                    )
                    source_exclude = gr.Textbox(label="Exclude patterns (one per line)", lines=3)
                source_save = gr.Button("Save source settings", elem_id="save-source-settings")
                source_history_refresh = gr.Button("Refresh synchronization history")
                source_history = gr.Dataframe(
                    headers=[
                        "Finished",
                        "Status",
                        "Added",
                        "Changed",
                        "Deleted",
                        "Failed",
                        "Error",
                    ],
                    datatype=["str", "str", "number", "number", "number", "number", "str"],
                    type="array",
                    interactive=False,
                    elem_id="source-history",
                )
        with gr.Column(visible=False, elem_id="chat-settings") as settings_panel:
            gr.Markdown("## Chat model and settings", elem_id="chat-settings-title")
            chat_model = gr.Dropdown(label="Chat model", choices=[], interactive=True)
            chat_name = gr.Textbox(label="Chat name", max_length=120)
            top_k = gr.Slider(1, 20, step=1, value=5, label="Maximum source excerpts")
            temperature = gr.Slider(
                0,
                1,
                step=0.05,
                value=0.2,
                label="Temperature",
                info=TEMPERATURE_HELP,
                elem_id="chat-temperature",
            )
            chat_kb_selector = gr.CheckboxGroup(
                label="Knowledge bases to search",
                choices=[],
                value=[],
                interactive=True,
                elem_id="chat-kb-selector",
            )
            with gr.Row():
                save = gr.Button("Save changes", variant="primary")
                close = gr.Button("Close", elem_id="close-chat-settings")
            gr.Markdown("Deleting a chat also removes private files that no other chat uses.")
            delete_confirm = gr.Checkbox(label="Delete this chat and its private files")
            delete_chat = gr.Button("Delete chat", variant="stop")

        with gr.Column(visible=False, elem_id="chat-manager") as manager_panel:
            manager_title = gr.Markdown("## Manage chat", elem_id="chat-manager-title")
            manager_context = gr.Markdown(elem_id="chat-manager-context")
            manager_notice = gr.Markdown(visible=False, elem_id="manager-notice")
            with gr.Column(elem_id="manager-rename") as manager_rename:
                manager_name = gr.Textbox(label="Chat name", max_length=120, elem_id="manager-name")
            with gr.Column(elem_id="manager-move") as manager_move:
                manager_folder = gr.Radio(
                    label="Destination folder",
                    choices=[],
                    interactive=True,
                    elem_id="manager-folder",
                )
                manager_new_folder = gr.Textbox(
                    label="New folder name",
                    placeholder="Enter a folder name",
                    max_length=80,
                    visible=False,
                    elem_id="manager-new-folder",
                )
            with gr.Column(elem_id="manager-removal") as manager_removal:
                gr.Markdown("Deleting a chat also removes private files that no other chat uses.")
                manager_confirm = gr.Checkbox(label="Delete this chat and its private files")
            with gr.Row(elem_id="manager-actions"):
                manager_save = gr.Button("Save changes", variant="primary")
                manager_delete = gr.Button("Delete chat", variant="stop", visible=False)
                manager_close = gr.Button("Cancel", elem_id="close-chat-manager")

        # Capture original component strings once; locale changes update native labels too.
        localized: dict[Any, dict[str, Any]] = {}
        for component in list(demo.blocks.values()):
            fields: dict[str, Any] = {}
            for attribute in ("label", "placeholder", "value", "headers", "info", "choices"):
                if attribute == "value" and not isinstance(
                    component, (gr.Button, gr.Markdown, gr.HTML)
                ):
                    continue
                value = getattr(component, attribute, None)
                if attribute == "choices":
                    if isinstance(value, list) and any(
                        isinstance(choice, (list, tuple)) and choice[0] in GERMAN
                        for choice in value
                    ):
                        fields[attribute] = value
                    continue
                if (isinstance(value, str) and value in GERMAN) or (
                    attribute == "headers" and isinstance(value, list)
                ):
                    fields[attribute] = value
            if fields:
                localized[component] = fields

        def locale_updates(session: Session) -> dict[Any, Any]:
            updates = {}
            for component, fields in localized.items():
                properties: dict[str, Any] = {
                    key: [(translate(label, session.language), code) for label, code in value]
                    if key == "choices"
                    else [translate(item, session.language) for item in value]
                    if isinstance(value, list)
                    else translate(value, session.language)
                    for key, value in fields.items()
                }
                updates[component] = gr.update(**properties)
            return updates

        def render(session: Session, restore_composer: bool = False) -> dict[Any, Any]:
            """Update only native components, with durable values read from the backend."""
            conversation = session.conversation or {}
            model = conversation.get("model", session.model)
            names = session.models + ([model] if model and model not in session.models else [])
            pending = session.key in session.pending

            def tr(value: str) -> str:
                return translate(value, session.language)

            values: dict[Any, Any] = locale_updates(session)
            dynamic: dict[Any, Any] = {
                state: session,
                manager_notice: gr.update(value=tr(session.error), visible=bool(session.error)),
                manager_title: "## "
                + tr(
                    {"rename": "Rename chat", "move": "Move to folder", "delete": "Delete chat"}[
                        session.managed_action
                    ]
                ),
                manager_rename: gr.update(visible=session.managed_action == "rename"),
                manager_move: gr.update(visible=session.managed_action == "move"),
                manager_removal: gr.update(visible=session.managed_action == "delete"),
                manager_save: gr.update(
                    value=tr("Move chat" if session.managed_action == "move" else "Save changes"),
                    visible=session.managed_action != "delete",
                ),
                manager_delete: gr.update(visible=session.managed_action == "delete"),
                submission_status: gr.update(value="", visible=False),
                scope_notice: gr.update(
                    value=tr(
                        "General chat: ask any question, or attach documents for document answers."
                    ),
                    visible=not session.attachments
                    and not (session.use_library and session.documents),
                ),
                chats: chat_navigation(session),
                title: "# " + escape(conversation.get("title") or tr("New chat")),
                chat: transcript(session),
                library: gr.update(
                    value=tr("Exclude shared library")
                    if session.use_library
                    else tr("Include shared library"),
                    icon=library_icons[session.use_library],
                    variant="primary" if session.use_library else "secondary",
                ),
                error: gr.update(value=tr(session.error), visible=bool(session.error)),
                service_notice: tr(session.service_notice),
                marker: '<span data-ready="'
                + str(session.initialised).lower()
                + '" data-active-chat="'
                + escape(session.active_id or "", quote=True)
                + '" data-language="'
                + session.language
                + '" data-library-help="'
                + escape(
                    json.dumps(
                        {
                            key: tr(LIBRARY_HELP[help_key])
                            for key, help_key in LIBRARY_SECTION_IDS.items()
                        },
                        ensure_ascii=False,
                    ),
                    quote=True,
                )
                + '" data-message-count="'
                + str(len(conversation.get("messages", [])))
                + '" data-pending-submission="'
                + str(pending).lower()
                + '"></span>',
                attachment_panel: gr.update(visible=bool(session.attachments)),
                attachment_table: document_rows(session.attachments, session.language),
                attachment_selection: next(
                    (
                        item["filename"]
                        for item in session.attachments
                        if item["document_id"] == session.selected_attachment
                    ),
                    "",
                ),
                document_table: document_rows(
                    controller.visible_documents(session), session.language
                ),
                document_selection: next(
                    (
                        item["filename"]
                        for item in session.documents
                        if item["document_id"] == session.selected_document
                    ),
                    "",
                ),
                library_hint: tr(
                    "Up to {limit} per file. PDF, Office, text, HTML, CSV and images. Local OCR is bundled in the backend image."
                ).format(limit=upload_size_label(session.max_upload_bytes)),
                pending_panel: gr.update(visible=pending),
                stop_generating: gr.update(visible=pending),
                chat_model: gr.update(choices=names, value=model or None),
                chat_name: gr.update(
                    value=conversation.get("title", ""), visible=bool(conversation)
                ),
                top_k: conversation.get("top_k", session.top_k),
                temperature: conversation.get("temperature", session.temperature),
                default_model: gr.update(choices=session.models, value=session.model or None),
                default_top_k: session.top_k,
                default_temperature: session.temperature,
                delete_chat: gr.update(interactive=bool(session.active_id)),
                delete_confirm: False,
            }
            # KB components
            selected = next(
                (
                    item
                    for item in session.documents
                    if item["document_id"] == session.selected_document
                ),
                None,
            )
            writable = not server_mode() or (
                selected and selected.get("owner_id") == session.auth_user_id
            )
            manual_kbs = [
                (kb["name"], kb["knowledge_base_id"])
                for kb in session.kbs
                if kb.get("can_edit", True)
            ]
            visible = controller.visible_documents(session)
            dynamic[library_statistics] = (
                f"{len(visible)} / {len(session.documents)} {tr('Documents')} · {sum(item['size_bytes'] for item in visible) / 1048576:.2f} MiB · {sum(item['chunk_count'] for item in visible)} {tr('Chunks')}"
            )
            dynamic[filter_type] = gr.update(
                choices=[
                    (tr("All types"), ""),
                    *[
                        (value, value)
                        for value in sorted(
                            {item.get("content_type", "unknown") for item in session.documents}
                        )
                    ],
                ]
            )
            dynamic[filter_source] = gr.update(
                choices=[
                    (tr("All sources"), ""),
                    *[(item["name"], item["source_id"]) for item in session.sources],
                ]
            )
            dynamic[document_tags] = gr.update(
                value="\n".join(selected.get("tags", [])) if selected else "",
                interactive=bool(writable and selected),
            )
            dynamic[document_kbs] = gr.update(
                choices=manual_kbs,
                value=[
                    key
                    for key in (
                        (
                            selected.get("manual_knowledge_base_ids")
                            if selected.get("manual_knowledge_base_ids") is not None
                            else selected.get("knowledge_base_ids", [])
                        )
                        if selected
                        else []
                    )
                    if key in {key for _, key in manual_kbs}
                ],
                interactive=bool(writable and selected),
            )
            dynamic[save_document_metadata] = gr.update(interactive=bool(writable and selected))
            fields = [
                ("Filename", "filename"),
                ("File type", "content_type"),
                ("Size (bytes)", "size_bytes"),
                ("Created", "created_at"),
                ("Modified", "modified_at"),
                ("Imported", "uploaded_at"),
                ("Indexed", "indexed_at"),
                ("Content hash", "sha256"),
                ("Embedding model", "embedding_model"),
                ("Parser", "parser_provider"),
                ("Version", "version"),
                ("Progress", "progress"),
                ("Stage", "stage"),
            ]
            dynamic[document_metadata] = (
                [
                    [
                        tr(label),
                        tr(str(selected.get(key)))
                        if key == "stage"
                        else str(selected.get(key) if selected.get(key) is not None else "—"),
                    ]
                    for label, key in fields
                ]
                if selected
                else []
            )
            dynamic[original_link] = (
                f"[{tr('Open original')}]({'/account/document/' if server_mode() else '/document/'}{selected['document_id']})"
                if selected
                else ""
            )
            if selected:
                names = {source["source_id"]: source["name"] for source in session.sources}
                kb_names = {kb["knowledge_base_id"]: kb["name"] for kb in session.kbs}
                dynamic[document_metadata].extend(
                    [
                        [tr("Tags"), ", ".join(selected.get("tags", [])) or "—"],
                        [
                            tr("Knowledge bases"),
                            ", ".join(
                                kb_names.get(key, "—")
                                for key in selected.get("knowledge_base_ids", [])
                            ),
                        ],
                        [
                            tr("Document source"),
                            ", ".join(
                                names.get(key, tr("Shared source"))
                                for key in selected.get("source_ids", [])
                            )
                            or tr("Upload or legacy import"),
                        ],
                    ]
                )
            dynamic[source_kbs] = gr.update(choices=manual_kbs)
            dynamic[source_save] = gr.update(
                interactive=bool(session.selected_source),
                variant="primary" if session.selected_source else "secondary",
            )
            dynamic[source_add_btn] = gr.update(
                variant="secondary" if session.selected_source else "primary"
            )
            kb_choices = [(kb["name"], kb["knowledge_base_id"]) for kb in session.kbs]
            filter_choices = [(tr("All knowledge bases"), "")] + kb_choices
            conv_kb_ids: list[str] = (
                [str(k) for k in conversation.get("knowledge_base_ids", [])] if conversation else []
            )
            dynamic[kb_table] = [[kb["name"], kb.get("document_count", 0)] for kb in session.kbs]
            dynamic[kb_selection] = next(
                (
                    kb["name"]
                    for kb in session.kbs
                    if kb["knowledge_base_id"] == session.selected_kb_id
                ),
                "",
            )
            dynamic[kb_filter] = gr.update(
                choices=filter_choices,
                value=session.kb_filter or "",
            )
            dynamic[kb_delete_confirm] = False
            dynamic[chat_kb_selector] = gr.update(
                choices=kb_choices,
                value=conv_kb_ids,
                visible=bool(conversation and conversation.get("use_library")),
            )
            # Sources table
            dynamic[source_table] = [
                [
                    s["name"],
                    s["path"],
                    s.get("document_count", 0),
                    s.get("auto_sync", False),
                    (s.get("last_synced_at") or "")[:16].replace("T", " "),
                    translate(s.get("last_sync_status", "never"), session.language),
                ]
                for s in session.sources
            ]
            # Merge localized properties with dynamic values so labels survive updates.
            for component, value in dynamic.items():
                if component in values and isinstance(value, dict):
                    values[component].update(value)
                elif component in values:
                    values[component]["value"] = value
                else:
                    values[component] = value
            if restore_composer:
                values[composer] = gr.update(
                    placeholder=tr("Ask a question, or attach documents"),
                    value=session.drafts.get(session.key, Draft()).payload(),
                    interactive=conversation.get("status", "active") == "active",
                )
            return values

        def perform(
            session: Session,
            payload: dict[str, Any] | None,
            action: Callable[[], None],
            restore: bool = False,
        ) -> dict[Any, Any]:
            """Retain drafts and show actionable transport failures instead of tracebacks."""
            session.remember(payload)
            session.error = ""
            try:
                action()
            except BackendError as failure:
                session.error = str(failure)
            except OSError:
                session.error = "The temporary upload is unavailable. Attach the file again."
            return render(session, restore)

        def initialise(
            session: Session, requested: str, mode: str, language: str
        ) -> dict[Any, Any]:
            """Restore the addressable chat when the page establishes its Gradio session."""
            session.language = language if language in {"de", "en"} else "en"
            result = perform(session, None, lambda: controller.initialise(session, requested), True)
            result[language_control] = gr.update(value=session.language)
            result[appearance_control] = gr.Radio(
                value=mode if mode in {"Light", "Dark", "System"} else "System", interactive=True
            )
            return result

        def create_chat(session: Session, payload: dict[str, Any] | None) -> dict[Any, Any]:
            result = perform(session, payload, lambda: controller.new(session, payload), True)
            result.update(
                {
                    tabs: gr.Tabs(selected="chats"),
                    settings_panel: gr.update(visible=False),
                    detach_confirm: False,
                }
            )
            return result

        def select_chat(
            session: Session, payload: dict[str, Any] | None, event: gr.EventData
        ) -> dict[Any, Any]:
            selected = str(event.chat_id)
            if event.action != "select":
                session.remember(payload)
                item = next(
                    (item for item in session.summaries if item["conversation_id"] == selected),
                    None,
                )
                if item is None:
                    session.error = (
                        "This chat is no longer available. Refresh the conversation list."
                    )
                    return render(session)
                session.managed_id = selected
                session.error = ""
                session.managed_action = (
                    event.action if event.action in {"rename", "move", "delete"} else "rename"
                )
                session.managed_folders = sorted(
                    {item["folder"] for item in session.summaries if item.get("folder")},
                    key=str.casefold,
                )
                result = render(session)
                result.update(
                    {
                        manager_panel: gr.update(visible=True),
                        manager_context: escape(item["title"]),
                        manager_name: gr.update(value=item["title"]),
                        manager_folder: gr.update(
                            choices=[
                                (translate("No folder", session.language), "none"),
                                *(
                                    (folder, f"folder:{index}")
                                    for index, folder in enumerate(session.managed_folders)
                                ),
                                (translate("Create new folder", session.language), "new"),
                            ],
                            value=f"folder:{session.managed_folders.index(item['folder'])}"
                            if item.get("folder")
                            else "none",
                        ),
                        manager_new_folder: gr.update(value="", visible=False),
                        manager_confirm: False,
                        manager_notice: gr.update(value="", visible=False),
                    }
                )
                return result
            result = perform(
                session,
                payload,
                lambda: controller.select(session, selected, payload) if selected else None,
                True,
            )
            result.update(
                {
                    tabs: gr.Tabs(selected="chats"),
                    settings_panel: gr.update(visible=False),
                    detach_confirm: False,
                }
            )
            return result

        def working(session: Session, status: str = "") -> dict[Any, Any]:
            status_map = {
                "uploading": translate("Uploading…", session.language),
                "indexing": translate("Indexing attachments…", session.language),
                "retrieving": translate("Retrieving context…", session.language),
                "generating": translate("Generating…", session.language),
            }
            text = escape(
                status_map.get(status) or translate("Creating a reply…", session.language)
            )
            return {
                submission_status: gr.update(
                    value='<div class="response-pending" data-submitting="true" role="status" aria-live="polite" aria-atomic="true"><span class="thinking-dots" aria-hidden="true"><i></i><i></i><i></i></span><span>'
                    + text
                    + "</span></div>",
                    visible=True,
                ),
                stop_generating: gr.update(visible=True),
                error: gr.update(visible=False),
            }

        def _streaming_chat_messages(session: Session, partial: str) -> list[dict[str, str]]:
            """Return the saved messages plus an in-progress assistant turn."""
            saved = transcript(session)
            if partial:
                saved = [*saved, {"role": "assistant", "content": partial}]
            return saved

        def submit(session: Session, payload: dict[str, Any] | None) -> Iterator[dict[Any, Any]]:
            session.remember(payload)
            has_content = bool(
                payload and (str(payload.get("text") or "").strip() or payload.get("files"))
            )
            if has_content:
                yield working(session)
            session.error = ""
            target = session.active_id
            try:
                for update_type, data in controller.submit_stream(session, payload):
                    if target is None:
                        target = session.active_id
                    if target != session.active_id:
                        continue
                    if update_type == "status":
                        yield {
                            **working(session, str(data)),
                            state: session,
                            attachment_panel: gr.update(visible=bool(session.attachments)),
                            attachment_table: document_rows(session.attachments, session.language),
                        }
                    elif update_type == "token":
                        partial = str(data)
                        yield {
                            state: session,
                            chat: _streaming_chat_messages(session, partial),
                            submission_status: gr.update(visible=True),
                            stop_generating: gr.update(visible=True),
                        }
                    elif update_type == "done":
                        break
            except BackendError as failure:
                if target == session.active_id:
                    session.error = str(failure)
            except OSError:
                session.error = "The temporary upload is unavailable. Attach the file again."
            yield render(session, target == session.active_id)

        def retry_submission(
            session: Session, payload: dict[str, Any] | None
        ) -> Iterator[dict[Any, Any]]:
            if session.key in session.pending:
                yield working(session)
            yield {
                **perform(session, payload, lambda: controller.retry(session), True),
                stop_generating: gr.update(visible=False),
            }

        def open_settings(session: Session, payload: dict[str, Any] | None) -> dict[Any, Any]:
            session.remember(payload)
            result = render(session)
            result[settings_panel] = gr.update(visible=True)
            return result

        def save_settings(
            session: Session,
            payload: dict[str, Any] | None,
            name: str,
            model: str | None,
            count: float,
            heat: float,
            kb_ids: list[str] | None,
        ) -> dict[Any, Any]:
            def apply() -> None:
                controller.save_settings(session, name, model, int(count), heat)
                # Persist the selected KBs separately
                if session.active_id and kb_ids is not None:
                    session.conversation = controller.client.update_conversation(
                        session.active_id,
                        knowledge_base_ids=[str(k) for k in kb_ids],
                    )

            result = perform(session, payload, apply)
            result[settings_panel] = gr.update(visible=bool(session.error))
            return result

        def remove_chat(
            session: Session, payload: dict[str, Any] | None, confirmed: bool
        ) -> dict[Any, Any]:
            result = perform(
                session, payload, lambda: controller.delete_chat(session, confirmed), True
            )
            result[settings_panel] = gr.update(visible=bool(session.error))
            return result

        def filter_chats(session: Session, text: str) -> dict[Any, Any]:
            session.chat_query = text
            try:
                session.chat_matches = (
                    {
                        item["conversation_id"]
                        for item in controller.client.search_conversations(text)
                    }
                    if text.strip()
                    else None
                )
            except BackendError as failure:
                session.error = str(failure)
                return render(session)
            result = render(session)
            return {state: session, chats: result[chats]}

        def filter_documents(session: Session, text: str) -> dict[Any, Any]:
            session.library_query = text
            session.selected_document = None
            return {
                state: session,
                document_table: document_rows(
                    controller.visible_documents(session), session.language
                ),
                document_selection: "",
                delete_document_confirm: False,
            }

        def filter_by_kb(session: Session, kb_id: str) -> dict[Any, Any]:
            session.kb_filter = kb_id or ""
            return {
                state: session,
                document_table: document_rows(
                    controller.visible_documents(session), session.language
                ),
                document_selection: "",
                delete_document_confirm: False,
            }

        def select_kb(session: Session, event: gr.SelectData) -> dict[Any, Any]:
            index = event.index[0] if isinstance(event.index, (list, tuple)) else event.index
            if isinstance(index, int) and 0 <= index < len(session.kbs):
                selected = session.kbs[index]
                session.selected_kb_id = selected["knowledge_base_id"]
                return {
                    state: session,
                    kb_selection: selected["name"],
                    kb_new_name: selected["name"],
                    kb_description: selected.get("description", ""),
                    kb_delete_confirm: False,
                }
            return {state: session}

        def create_kb(session: Session, name: str) -> dict[Any, Any]:
            result = perform(session, None, lambda: controller.create_kb(session, name, ""))
            result[kb_new_name] = ""
            return result

        def remove_kb(session: Session, confirmed: bool) -> dict[Any, Any]:
            return perform(
                session,
                None,
                lambda: controller.delete_kb(session, session.selected_kb_id or "", confirmed),
            )

        def save_kb(session: Session, name: str, description: str):
            def action():
                if session.selected_kb_id not in {kb["knowledge_base_id"] for kb in session.kbs}:
                    raise BackendError("Select a knowledge base first.")
                controller.client.update_knowledge_base(
                    session.selected_kb_id, name=name.strip(), description=description.strip()
                )
                controller.refresh(session)

            return perform(session, None, action)

        def save_metadata(session: Session, tags: str, kb_ids: list[str]):
            def action():
                if not session.selected_document:
                    raise BackendError("Select a document first.")
                controller.client.update_document(
                    session.selected_document,
                    tags=[line.strip() for line in tags.splitlines() if line.strip()],
                    knowledge_base_ids=kb_ids or [],
                )
                controller.refresh(session)

            return perform(session, None, action)

        def metadata_filters(session, kind, status, tag, source, since, until, minimum, maximum):
            def action():
                from datetime import date

                for value in (since, until):
                    if value:
                        try:
                            date.fromisoformat(value)
                        except ValueError:
                            raise BackendError("Use dates in YYYY-MM-DD format.") from None
                if since and until and since > until:
                    raise BackendError("The start date must not follow the end date.")
                session.metadata_filters = dict(
                    content_type=kind,
                    status=status,
                    tag=tag.strip(),
                    source_id=source,
                    since=since,
                    until=until,
                    min_bytes=int((minimum or 0) * 1024),
                    max_bytes=int(maximum * 1024) if maximum is not None else None,
                )
                session.selected_document = None

            return perform(session, None, action)

        def clear_metadata_filters(session):
            session.metadata_filters = {}
            session.selected_document = None
            session.error = ""
            return {
                **render(session),
                filter_type: "",
                filter_status: "",
                filter_tag: "",
                filter_source: "",
                filter_since: "",
                filter_until: "",
                filter_min: 0,
                filter_max: None,
            }

        def select_document(session: Session, event: gr.SelectData) -> dict[Any, Any]:
            index = event.index[0] if isinstance(event.index, (list, tuple)) else event.index
            rows = controller.visible_documents(session)
            if isinstance(index, int) and 0 <= index < len(rows):
                session.selected_document = rows[index]["document_id"]
                return render(session)
            return {state: session}

        def select_attachment(session: Session, event: gr.SelectData) -> dict[Any, Any]:
            index = event.index[0] if isinstance(event.index, (list, tuple)) else event.index
            if isinstance(index, int) and 0 <= index < len(session.attachments):
                session.selected_attachment = session.attachments[index]["document_id"]
                return {
                    state: session,
                    attachment_selection: session.attachments[index]["filename"],
                    detach_confirm: False,
                }
            return {state: session}

        def upload_documents(
            session: Session, payload: dict[str, Any] | None, files: list[str] | None
        ) -> dict[Any, Any]:
            result = perform(session, payload, lambda: controller.upload_library(session, files))
            if not session.error:
                result[library_upload] = None
            return result

        def remove_document(
            session: Session, payload: dict[str, Any] | None, confirmed: bool
        ) -> dict[Any, Any]:
            result = perform(
                session, payload, lambda: controller.delete_document(session, confirmed)
            )
            result[delete_document_confirm] = False
            return result

        def remove_attachment(
            session: Session, payload: dict[str, Any] | None, confirmed: bool
        ) -> dict[Any, Any]:
            result = perform(session, payload, lambda: controller.detach(session, confirmed))
            result[detach_confirm] = False
            return result

        def search_library(session: Session, text: str) -> dict[Any, Any]:
            try:
                sources = controller.client.search(text, session.top_k) if text.strip() else []
                return {
                    search_results: source_details(sources, session.show_sources, session.language)
                    or translate("No shared-library excerpts were found.", session.language)
                }
            except BackendError as failure:
                return {error: gr.Textbox(value=str(failure), visible=True)}

        def save_preferences(session: Session) -> None:
            if server_mode():
                try:
                    controller.client.request(
                        "PUT",
                        "/api/v1/auth/preferences",
                        json={
                            "model": session.model,
                            "top_k": session.top_k,
                            "temperature": session.temperature,
                            "show_sources": session.show_sources,
                            "language": session.language,
                        },
                    )
                except BackendError as failure:
                    session.error = str(failure)

        def defaults(
            session: Session, model: str | None, count: float, heat: float, excerpts: bool
        ) -> dict[Any, Any]:
            session.model, session.top_k, session.temperature, session.show_sources = (
                model or "",
                int(count),
                heat,
                excerpts,
            )
            save_preferences(session)
            return render(session)

        outputs = [
            state,
            chats,
            title,
            chat,
            library,
            error,
            service_notice,
            marker,
            attachment_panel,
            attachment_table,
            attachment_selection,
            document_table,
            document_selection,
            pending_panel,
            chat_model,
            chat_name,
            top_k,
            temperature,
            default_model,
            default_top_k,
            default_temperature,
            delete_chat,
            delete_confirm,
            composer,
            tabs,
            settings_panel,
            detach_confirm,
            delete_document_confirm,
            library_upload,
            library_hint,
            search_results,
            appearance_control,
            language_control,
            manager_panel,
            manager_title,
            manager_name,
            manager_folder,
            manager_confirm,
            manager_notice,
            manager_context,
            manager_rename,
            manager_move,
            manager_removal,
            manager_save,
            manager_delete,
            manager_new_folder,
            submission_status,
            scope_notice,
            stop_generating,
            kb_table,
            kb_selection,
            kb_new_name,
            kb_filter,
            kb_delete_confirm,
            chat_kb_selector,
            retry_document_confirm,
            cancel_document_confirm,
            preview_text,
            library_statistics,
            filter_type,
            filter_status,
            filter_tag,
            filter_source,
            filter_since,
            filter_until,
            filter_min,
            filter_max,
            document_metadata,
            document_tags,
            document_kbs,
            original_link,
            save_document_metadata,
            kb_description,
            source_kbs,
            source_enabled,
            source_auto,
            source_interval,
            source_deleted,
            source_include,
            source_exclude,
            source_history,
            source_save,
            source_add_btn,
            source_new_name,
            source_new_path,
            source_table,
            source_selection,
            sync_result,
            delete_source_confirm,
        ]
        outputs = list(dict.fromkeys([*outputs, *localized]))
        options: dict[str, Any] = {
            "outputs": outputs,
            "api_visibility": "private",
            "concurrency_id": "workspace",
            "concurrency_limit": 1,
            "show_progress": "minimal",
        }
        generation_options = {**options, "concurrency_id": "generation", "concurrency_limit": 4}
        refresh_tools(tools_tab)
        for event in tool_events:
            event.then(lambda session: render(session, True), inputs=state, **options)
        demo.load(
            initialise,
            inputs=[state, requested_chat, appearance_control, language_control],
            js='(state) => {let mode="System",lang="en";try {mode=(localStorage.getItem("localrag-appearance")||"system");mode=mode.charAt(0).toUpperCase()+mode.slice(1);lang=localStorage.getItem("localrag-language")||(navigator.language.startsWith("de")?"de":"en")}catch{}return [state,new URL(window.location.href).searchParams.get("chat")||"",mode,lang]}',
            **options,
        )
        appearance_control.input(
            fn=None,
            inputs=appearance_control,
            outputs=None,
            queue=False,
            js="mode => {window.__localRagSetAppearance?.(mode);}",
            api_visibility="private",
        )
        new_chat.click(create_chat, inputs=[state, composer], **options)
        chats.click(select_chat, inputs=[state, composer], **options)

        def change_language(
            session: Session, payload: dict[str, Any] | None, language: str
        ) -> dict[Any, Any]:
            session.remember(payload)
            session.language = language if language in {"de", "en"} else "en"
            save_preferences(session)
            return render(session)

        language_control.input(
            change_language,
            inputs=[state, composer, language_control],
            js='(state,payload,language) => {try{localStorage.setItem("localrag-language",language)}catch{} return [state,payload,language]}',
            **options,
        )

        def save_managed(
            session: Session,
            payload: dict[str, Any] | None,
            name: str,
            folder: str | None,
            new_folder: str,
        ) -> dict[Any, Any]:
            def apply() -> None:
                item = next(
                    (
                        item
                        for item in session.summaries
                        if item["conversation_id"] == session.managed_id
                    ),
                    None,
                )
                if item is None:
                    raise BackendError(
                        "This chat is no longer available. Refresh the conversation list."
                    )
                if session.managed_action == "rename":
                    controller.manage_chat(session, name, item.get("folder", ""))
                    return
                if folder == "new":
                    destination = new_folder.strip()
                    if not destination:
                        raise BackendError("Enter a folder name.")
                elif folder == "none":
                    destination = ""
                else:
                    choices = {
                        f"folder:{index}": value
                        for index, value in enumerate(session.managed_folders)
                    }
                    if folder not in choices:
                        raise BackendError("Choose a destination folder.")
                    destination = choices[str(folder)]
                controller.manage_chat(session, item["title"], destination)

            result = perform(session, payload, apply)
            result[manager_panel] = gr.update(visible=bool(session.error))
            result[error] = gr.update(visible=False)
            return result

        def delete_managed(
            session: Session, payload: dict[str, Any] | None, confirmed: bool
        ) -> dict[Any, Any]:
            was_active = session.managed_id == session.active_id
            result = perform(
                session,
                payload,
                lambda: controller.delete_managed_chat(session, confirmed),
                was_active,
            )
            result[manager_panel] = gr.update(visible=bool(session.error))
            result[error] = gr.update(visible=False)
            return result

        manager_save.click(
            save_managed,
            inputs=[state, composer, manager_name, manager_folder, manager_new_folder],
            **options,
        )
        manager_folder.input(
            lambda choice: gr.update(visible=choice == "new"),
            inputs=manager_folder,
            outputs=manager_new_folder,
            queue=False,
            api_visibility="private",
        )
        manager_delete.click(delete_managed, inputs=[state, composer, manager_confirm], **options)

        def close_manager(session: Session) -> dict[Any, Any]:
            session.error = ""
            session.managed_id = None
            return {state: session, manager_panel: gr.update(visible=False)}

        manager_close.click(
            close_manager,
            inputs=state,
            outputs=[state, manager_panel],
            queue=False,
            api_visibility="private",
        )
        submit_event = composer.submit(
            submit, inputs=[state, composer], trigger_mode="once", **generation_options
        )
        stop_generating.click(None, cancels=[submit_event], api_visibility="private")
        clear_chat.click(
            fn=None,
            inputs=[],
            outputs=[chat],
            js="() => [[]]",
            queue=False,
            api_visibility="private",
        )
        settings.click(open_settings, inputs=[state, composer], **options)
        close.click(
            lambda: gr.update(visible=False),
            outputs=settings_panel,
            queue=False,
            api_visibility="private",
        )
        library.click(
            lambda session, payload: perform(
                session, payload, lambda: controller.toggle_library(session)
            ),
            inputs=[state, composer],
            **options,
        )
        save.click(
            save_settings,
            inputs=[state, composer, chat_name, chat_model, top_k, temperature, chat_kb_selector],
            **options,
        )
        delete_chat.click(remove_chat, inputs=[state, composer, delete_confirm], **options)
        retry.click(
            retry_submission,
            inputs=[state, composer],
            **generation_options,
        )
        discard.click(
            lambda session, payload: perform(
                session, payload, lambda: controller.discard(session), True
            ),
            inputs=[state, composer],
            **options,
        )
        refresh.click(
            lambda session, payload: perform(
                session, payload, lambda: controller.initialise(session)
            ),
            inputs=[state, composer],
            **options,
        )
        find_chat.input(filter_chats, inputs=[state, find_chat], **options)
        find_document.input(filter_documents, inputs=[state, find_document], **options)
        kb_filter.input(filter_by_kb, inputs=[state, kb_filter], **options)
        kb_table.select(select_kb, inputs=[state], **options)
        kb_create.click(create_kb, inputs=[state, kb_new_name], **options)
        kb_save.click(save_kb, inputs=[state, kb_new_name, kb_description], **options)
        save_document_metadata.click(
            save_metadata, inputs=[state, document_tags, document_kbs], **options
        )
        apply_filters.click(
            metadata_filters,
            inputs=[
                state,
                filter_type,
                filter_status,
                filter_tag,
                filter_source,
                filter_since,
                filter_until,
                filter_min,
                filter_max,
            ],
            **options,
        )
        reset_filters.click(clear_metadata_filters, inputs=state, **options)
        kb_delete.click(remove_kb, inputs=[state, kb_delete_confirm], **options)
        document_table.select(select_document, inputs=[state], **options)
        attachment_table.select(select_attachment, inputs=[state], **options)
        upload.click(upload_documents, inputs=[state, composer, library_upload], **options)
        delete_document.click(
            remove_document, inputs=[state, composer, delete_document_confirm], **options
        )

        def retry_doc(session: Session, confirmed: bool) -> dict[Any, Any]:
            result = perform(session, None, lambda: controller.retry_document(session, confirmed))
            result[retry_document_confirm] = False
            return result

        def cancel_doc(session: Session, confirmed: bool) -> dict[Any, Any]:
            result = perform(
                session, None, lambda: controller.cancel_document_indexing(session, confirmed)
            )
            result[cancel_document_confirm] = False
            return result

        def show_preview(session: Session) -> dict[Any, Any]:
            if not session.selected_document:
                return {preview_text: "Select a document first.", state: session}
            try:
                data = controller.client.document_text(str(session.selected_document))
                text = "\n\n---\n\n".join(
                    f"[Page {p.get('page', '')} | {p.get('section', '')}]\n{p['text']}"
                    if p.get("page") or p.get("section")
                    else p["text"]
                    for p in data.get("pages", [])
                )
                return {preview_text: text or "No text extracted.", state: session}
            except BackendError as exc:
                return {preview_text: str(exc), state: session}

        retry_document_btn.click(retry_doc, inputs=[state, retry_document_confirm], **options)
        cancel_document_btn.click(cancel_doc, inputs=[state, cancel_document_confirm], **options)

        def attachment_job(session, retry):
            def action():
                if session.selected_attachment not in {
                    item["document_id"] for item in session.attachments
                }:
                    raise BackendError("Select a chat attachment first.")
                if retry:
                    controller.client.retry_document(session.selected_attachment)
                else:
                    controller.client.cancel_indexing(session.selected_attachment)
                controller.refresh(session)

            return perform(session, None, action)

        retry_attachment.click(
            lambda session: attachment_job(session, True), inputs=state, **options
        )
        cancel_attachment.click(
            lambda session: attachment_job(session, False), inputs=state, **options
        )

        def show_chunks(session):
            try:
                if not session.selected_document:
                    raise BackendError("Select a document first.")
                chunks = controller.client.document_chunks(session.selected_document)
                return {
                    state: session,
                    preview_text: "\n\n".join(
                        f"{translate('Chunk', session.language)} {item['chunk_index'] + 1} · {translate('page', session.language)} {item.get('page') or '—'}\n{item['text']}"
                        for item in chunks
                    ),
                }
            except BackendError as exc:
                return {state: session, preview_text: str(exc)}

        chunks_btn.click(
            show_chunks, inputs=state, outputs=[state, preview_text], api_visibility="private"
        )
        preview_btn.click(
            show_preview,
            inputs=state,
            outputs=[preview_text, state],
            api_visibility="private",
        )
        detach.click(remove_attachment, inputs=[state, composer, detach_confirm], **options)
        search.click(search_library, inputs=[state, query], **options)
        save_defaults.click(
            defaults,
            inputs=[state, default_model, default_top_k, default_temperature, show_sources],
            **options,
        )
        show_sources.input(
            defaults,
            inputs=[state, default_model, default_top_k, default_temperature, show_sources],
            **options,
        )

        # ── Source callbacks ──────────────────────────────────────────────────

        def select_source(session: Session, event: gr.SelectData) -> dict[Any, Any]:
            index = event.index[0] if isinstance(event.index, (list, tuple)) else event.index
            if isinstance(index, int) and 0 <= index < len(session.sources):
                src = session.sources[index]
                session.selected_source = src["source_id"]
                return {
                    state: session,
                    source_selection: src["name"],
                    sync_result: "",
                    delete_source_confirm: False,
                    source_new_name: src["name"],
                    source_new_path: src["path"],
                    source_kbs: src.get("knowledge_base_ids", []),
                    source_enabled: src.get("enabled", True),
                    source_auto: src.get("auto_sync", False),
                    source_interval: src.get("sync_interval_minutes", 60),
                    source_deleted: src.get("on_delete", "remove"),
                    source_include: "\n".join(src.get("include_patterns", ["*"])),
                    source_exclude: "\n".join(src.get("exclude_patterns", [])),
                    source_history: history_rows(session, src["source_id"]),
                }
            return {state: session}

        def history_rows(session, source_id):
            try:
                return [
                    [
                        item.get("finished_at", "")[:19],
                        translate(item["status"], session.language),
                        item.get("added", 0),
                        item.get("changed", 0),
                        item.get("deleted", 0),
                        item.get("failed", 0),
                        item.get("error") or "",
                    ]
                    for item in controller.client.source_history(source_id)
                ]
            except BackendError as failure:
                session.error = str(failure)
                return []

        def source_action(create):
            def action(
                session, name, path, kb_ids, enabled, auto_sync, minutes, include, exclude, deleted
            ):
                def save():
                    if minutes is None or not 1 <= minutes <= 10080:
                        raise BackendError("Enter a sync interval between 1 and 10080 minutes.")
                    fields = dict(
                        name=name.strip(),
                        path=path.strip(),
                        knowledge_base_ids=kb_ids or [],
                        enabled=enabled,
                        auto_sync=auto_sync,
                        sync_interval_minutes=int(minutes),
                        include_patterns=[
                            line.strip() for line in include.splitlines() if line.strip()
                        ],
                        exclude_patterns=[
                            line.strip() for line in exclude.splitlines() if line.strip()
                        ],
                        on_delete=deleted,
                    )
                    if create:
                        result = controller.client.create_source(**fields)
                        session.selected_source = result["source_id"]
                    else:
                        if session.selected_source not in {
                            source["source_id"] for source in session.sources
                        }:
                            raise BackendError("Select a source first.")
                        controller.client.update_source(session.selected_source, **fields)
                    controller.refresh(session)

                result = perform(session, None, save)
                if not session.error and session.selected_source:
                    current = next(
                        (
                            source
                            for source in session.sources
                            if source["source_id"] == session.selected_source
                        ),
                        None,
                    )
                    if current:
                        result[source_kbs] = gr.update(
                            choices=[
                                (kb["name"], kb["knowledge_base_id"])
                                for kb in session.kbs
                                if kb.get("can_edit", True)
                            ],
                            value=current.get("knowledge_base_ids", []),
                        )
                        result[source_history] = history_rows(session, session.selected_source)
                return result

            return action

        def do_sync(session: Session) -> dict[Any, Any]:
            sid = session.selected_source
            if not sid:
                return {
                    state: session,
                    sync_result: translate("Select a source first.", session.language),
                }
            session.error = ""
            try:
                event = controller.sync_source(session, sid)
                msg = translate(
                    "Sync completed: {added} added, {changed} changed, {deleted} deleted, {skipped} skipped.",
                    session.language,
                ).format(
                    **{key: event.get(key, 0) for key in ("added", "changed", "deleted", "skipped")}
                )
                if event.get("failed", 0):
                    msg += translate(" {failed} failed.", session.language).format(
                        failed=event["failed"]
                    )
                result = render(session)
                result[sync_result] = msg
                result[source_history] = history_rows(session, sid)
                return result
            except BackendError as exc:
                session.error = str(exc)
                result = render(session)
                result[sync_result] = str(exc)
                return result

        def do_delete_source(session: Session, confirmed: bool) -> dict[Any, Any]:
            sid = session.selected_source
            result = perform(
                session, None, lambda: controller.delete_source(session, sid, confirmed)
            )
            result[delete_source_confirm] = False
            result[sync_result] = ""
            if not session.error:
                session.selected_source = ""
                result[source_selection] = ""
                result[source_save] = gr.update(interactive=False, variant="secondary")
                result[source_add_btn] = gr.update(variant="primary")
                result[source_history] = []
            return result

        source_table.select(select_source, inputs=[state], **options)
        source_add_btn.click(
            source_action(True),
            inputs=[
                state,
                source_new_name,
                source_new_path,
                source_kbs,
                source_enabled,
                source_auto,
                source_interval,
                source_include,
                source_exclude,
                source_deleted,
            ],
            **options,
        )
        source_save.click(
            source_action(False),
            inputs=[
                state,
                source_new_name,
                source_new_path,
                source_kbs,
                source_enabled,
                source_auto,
                source_interval,
                source_include,
                source_exclude,
                source_deleted,
            ],
            **options,
        )
        source_history_refresh.click(
            lambda session: {
                state: session,
                source_history: history_rows(session, session.selected_source)
                if session.selected_source
                else [],
            },
            inputs=state,
            **options,
        )
        sync_now_btn.click(
            do_sync,
            inputs=state,
            **{**options, "concurrency_id": "source-sync", "concurrency_limit": 2},
        )
        delete_source_btn.click(do_delete_source, inputs=[state, delete_source_confirm], **options)

    demo.queue(max_size=32, default_concurrency_limit=1)
    return demo

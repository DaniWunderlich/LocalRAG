"""Native Gradio controls for explicit profile, analysis and transcript actions."""

import json
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import gradio as gr

from api_client import BackendError
from guidance import TEMPERATURE_HELP
from identity import server_mode
from localization import translate
from workspace import Session, Workspace, read_draft


def build_chat_tools(
    controller: Workspace, state: gr.State, composer: gr.MultimodalTextbox
) -> tuple[list[Any], Any]:
    gr.Markdown(
        "Profiles are copied into the current chat. Editing a profile leaves saved chats unchanged."
    )
    notice = gr.Textbox(label="Tools notice", interactive=False, elem_id="tools-notice")
    refresh = gr.Button("Refresh tools")
    with gr.Accordion("Assistants", open=True):
        assistant = gr.Dropdown(
            label="Saved assistant", choices=[], interactive=True, elem_id="assistant-selector"
        )
        name = gr.Textbox(label="Assistant name", max_length=120, elem_id="assistant-name")
        description = gr.Textbox(label="Description", max_length=500)
        system_prompt = gr.Textbox(
            label="System prompt", lines=4, max_length=12000, elem_id="assistant-prompt"
        )
        model = gr.Dropdown(label="Chat model", choices=[], interactive=True)
        kbs = gr.CheckboxGroup(label="Knowledge bases to search", choices=[], interactive=True)
        with gr.Row():
            temperature = gr.Slider(
                0,
                1,
                step=0.05,
                value=0.2,
                label="Temperature",
                info=TEMPERATURE_HELP,
                elem_id="assistant-temperature",
            )
            top_k = gr.Slider(1, 20, step=1, value=5, label="Maximum source excerpts")
        language = gr.Textbox(
            label="Response language", max_length=80, placeholder="Auto, Deutsch, English…"
        )
        with gr.Accordion("Retrieval overrides", open=False):
            gr.Markdown(
                "Inherit uses the backend default. Hybrid searches all allowed chunks with BM25; the optional reranker sorts the merged candidates."
            )
            hybrid = gr.Dropdown(
                label="Hybrid search", choices=["inherit", "on", "off"], value="inherit"
            )
            rewrite = gr.Dropdown(
                label="Query rewriting", choices=["inherit", "on", "off"], value="inherit"
            )
            reranker = gr.Dropdown(
                label="Reranker", choices=["inherit", "none", "bm25"], value="inherit"
            )
            min_score = gr.Number(
                label="Minimum score (empty inherits)", value=None, minimum=0, maximum=1
            )
            bm25_weight = gr.Number(
                label="BM25 weight (empty inherits)", value=None, minimum=0, maximum=1
            )
        with gr.Row():
            save_assistant = gr.Button(
                "Save assistant", variant="primary", elem_id="save-assistant"
            )
            apply_assistant = gr.Button("Apply assistant to chat", elem_id="apply-assistant")
        delete_assistant_confirm = gr.Checkbox(label="Confirm profile deletion")
        delete_assistant = gr.Button("Delete assistant", variant="stop")
    with gr.Accordion("Prompt templates", open=False):
        prompt = gr.Dropdown(
            label="Saved prompt", choices=[], interactive=True, elem_id="prompt-selector"
        )
        prompt_name = gr.Textbox(label="Prompt name", max_length=120)
        prompt_description = gr.Textbox(label="Description", max_length=500)
        prompt_content = gr.Textbox(label="Prompt content", lines=4, max_length=12000)
        with gr.Row():
            save_prompt = gr.Button("Save prompt")
            apply_prompt = gr.Button("Apply prompt to chat")
        delete_prompt_confirm = gr.Checkbox(label="Confirm profile deletion")
        delete_prompt = gr.Button("Delete prompt", variant="stop")
    with gr.Accordion("Current chat preferences", open=False):
        chat_prompt = gr.Textbox(label="System prompt", lines=4, max_length=12000)
        chat_language = gr.Textbox(label="Response language", max_length=80)
        save_chat_preferences = gr.Button("Save chat preferences")
    with gr.Accordion("Chat branches and export", open=False):
        gr.Markdown("Editing and regenerating create a new branch. The original chat is preserved.")
        message = gr.Dropdown(
            label="Message to branch from", choices=[], interactive=True, elem_id="branch-message"
        )
        edited = gr.Textbox(
            label="Edited user message", lines=3, max_length=8000, elem_id="edited-message"
        )
        branch_model = gr.Dropdown(label="Branch model", choices=[], interactive=True)
        with gr.Row():
            fork = gr.Button("Fork chat", elem_id="fork-chat")
            regenerate = gr.Button("Regenerate in new branch", elem_id="regenerate-chat")
            edit = gr.Button("Edit in new branch", elem_id="edit-chat")
        export_format = gr.Radio(
            [("Markdown", "markdown"), ("JSON", "json")], value="markdown", label="Export format"
        )
        export = gr.Button("Export chat", elem_id="export-chat")
        download = (
            gr.HTML(label="Chat export", elem_id="chat-export")
            if server_mode()
            else gr.File(label="Chat export", interactive=False, elem_id="chat-export")
        )
    with gr.Accordion("Compare local models", open=False):
        gr.Markdown(
            "Without a saved chat, compare general answers. With a chat selected, use its history, document scope and settings."
        )
        comparison_question = gr.Textbox(label="Comparison question", max_length=8000)
        with gr.Row():
            first_model = gr.Dropdown(label="First model", choices=[], interactive=True)
            second_model = gr.Dropdown(label="Second model", choices=[], interactive=True)
        compare = gr.Button("Compare models")
        comparison = gr.Textbox(label="Model answers and sources", lines=12, interactive=False)
    with gr.Accordion("Document analysis", open=False):
        documents = gr.CheckboxGroup(
            label="Documents to analyse", choices=[], interactive=True, elem_id="analysis-documents"
        )
        task = gr.Dropdown(
            choices=[("Summarize", "summarize"), ("Compare", "compare"), ("Extract", "extract")],
            value="summarize",
            label="Analysis task",
        )
        output_format = gr.Dropdown(
            choices=[("Markdown", "markdown"), ("Table", "table"), ("JSON", "json")],
            value="markdown",
            label="Analysis format",
        )
        instructions = gr.Textbox(label="Analysis instructions", max_length=4000)
        analysis_model = gr.Dropdown(label="Analysis model", choices=[], interactive=True)
        analyse = gr.Button("Analyse documents", elem_id="analyse-documents")
        analysis = gr.Textbox(
            label="Analysis and sources", lines=14, interactive=False, elem_id="analysis-result"
        )

    form = [
        name,
        description,
        system_prompt,
        model,
        kbs,
        temperature,
        top_k,
        language,
        hybrid,
        rewrite,
        reranker,
        min_score,
        bm25_weight,
    ]
    outputs = [
        state,
        notice,
        assistant,
        prompt,
        *form,
        prompt_name,
        prompt_description,
        prompt_content,
        chat_prompt,
        chat_language,
        message,
        edited,
        branch_model,
        first_model,
        second_model,
        documents,
        analysis_model,
        download,
        compare,
        comparison,
        analysis,
        delete_assistant_confirm,
        delete_prompt_confirm,
        task,
        output_format,
    ]
    options = {
        "outputs": outputs,
        "api_visibility": "private",
        "concurrency_id": "tools",
        "concurrency_limit": 2,
        "show_progress": "minimal",
    }

    def tr(session: Session, value: str) -> str:
        return translate(value, session.language)

    def choices(session: Session, aid: str = "", pid: str = "") -> dict[Any, Any]:
        conv = session.conversation or {}
        models = list(
            dict.fromkeys([*session.models, *([conv["model"]] if conv.get("model") else [])])
        )
        default = conv.get("model") or session.model or None
        available = {
            item["document_id"]: item
            for item in [*session.documents, *session.attachments]
            if item["status"] == "indexed"
        }
        return {
            state: session,
            assistant: gr.update(
                choices=[(tr(session, "New profile"), "")]
                + [(p["name"], p["profile_id"]) for p in session.assistants],
                value=aid or "",
            ),
            prompt: gr.update(
                choices=[(tr(session, "New profile"), "")]
                + [(p["name"], p["profile_id"]) for p in session.prompts],
                value=pid or "",
            ),
            model: gr.update(choices=models, value=default),
            kbs: gr.update(
                choices=[(p["name"], p["knowledge_base_id"]) for p in session.kbs], value=[]
            ),
            chat_prompt: conv.get("system_prompt", ""),
            chat_language: conv.get("response_language", ""),
            message: gr.update(
                choices=[
                    (
                        f"{i + 1}. {tr(session, m['role'].title())}: {m['content'][:70]}",
                        m["message_id"],
                    )
                    for i, m in enumerate(conv.get("messages", []))
                ],
                value=None,
            ),
            branch_model: gr.update(choices=models, value=default),
            first_model: gr.update(choices=models, value=default),
            second_model: gr.update(
                choices=models, value=next((m for m in models if m != default), None)
            ),
            documents: gr.update(
                choices=[(p["filename"], key) for key, p in available.items()], value=[]
            ),
            analysis_model: gr.update(choices=models, value=default),
            task: gr.update(
                choices=[
                    (tr(session, label), value)
                    for label, value in [
                        ("Summarize", "summarize"),
                        ("Compare", "compare"),
                        ("Extract", "extract"),
                    ]
                ]
            ),
            output_format: gr.update(
                choices=[
                    (tr(session, label), value)
                    for label, value in [
                        ("Markdown", "markdown"),
                        ("Table", "table"),
                        ("JSON", "json"),
                    ]
                ]
            ),
        }

    def guarded(session: Session, action: Any) -> dict[Any, Any]:
        session.error = ""
        try:
            result = action()
            return {state: session, notice: tr(session, "Saved."), **(result or {})}
        except (BackendError, OSError) as exc:
            session.error = (
                str(exc)
                if isinstance(exc, BackendError)
                else "The export file could not be written. Retry."
            )
            return {state: session, notice: tr(session, session.error)}

    def load_tools(session: Session) -> dict[Any, Any]:
        def action() -> dict[Any, Any]:
            controller.refresh(session)
            session.assistants = controller.client.profiles("assistants")
            session.prompts = controller.client.profiles("prompts")
            return {
                **choices(session),
                notice: tr(session, "Tools ready."),
                download: None,
                comparison: "",
                analysis: "",
                edited: "",
            }

        return guarded(session, action)

    def load_assistant(session: Session, profile_id: str) -> dict[Any, Any]:
        record = next((p for p in session.assistants if p["profile_id"] == profile_id), {})
        retrieval = record.get("retrieval", {})

        def toggle(key: str) -> str:
            value = retrieval.get(key)
            return "inherit" if value is None else "on" if value else "off"

        return dict(
            zip(
                form,
                [
                    record.get("name", ""),
                    record.get("description", ""),
                    record.get("system_prompt", ""),
                    gr.update(
                        choices=list(
                            dict.fromkeys(
                                [
                                    *session.models,
                                    *([record["model"]] if record.get("model") else []),
                                ]
                            )
                        ),
                        value=record.get("model") or session.model or None,
                    ),
                    record.get("knowledge_base_ids", []),
                    record.get("temperature", 0.2),
                    record.get("top_k", 5),
                    record.get("response_language", ""),
                    toggle("hybrid_search"),
                    toggle("query_rewrite"),
                    retrieval.get("rag_reranker") or "inherit",
                    retrieval.get("rag_min_score"),
                    retrieval.get("hybrid_bm25_weight"),
                ],
                strict=True,
            )
        )

    def store_assistant(session: Session, profile_id: str, *values: Any) -> dict[Any, Any]:
        def action() -> dict[Any, Any]:
            n, desc, text, mdl, kb_ids, heat, count, lang, hyb, rew, rank, score, weight = values
            data = {
                "name": n,
                "description": desc,
                "system_prompt": text,
                "model": mdl or "",
                "knowledge_base_ids": kb_ids or [],
                "temperature": heat,
                "top_k": int(count),
                "response_language": lang,
                "retrieval": {
                    "hybrid_search": None if hyb == "inherit" else hyb == "on",
                    "query_rewrite": None if rew == "inherit" else rew == "on",
                    "rag_reranker": None if rank == "inherit" else rank,
                    "rag_min_score": score,
                    "hybrid_bm25_weight": weight,
                },
            }
            record = controller.client.save_profile("assistants", data, profile_id or "")
            session.assistants = controller.client.profiles("assistants")
            updates = choices(session, record["profile_id"])
            updates.update(load_assistant(session, record["profile_id"]))
            return updates

        return guarded(session, action)

    def load_prompt(session: Session, profile_id: str) -> dict[Any, Any]:
        record = next((p for p in session.prompts if p["profile_id"] == profile_id), {})
        return {
            prompt_name: record.get("name", ""),
            prompt_description: record.get("description", ""),
            prompt_content: record.get("content", ""),
        }

    def store_prompt(
        session: Session, profile_id: str, n: str, desc: str, text: str
    ) -> dict[Any, Any]:
        def action() -> dict[Any, Any]:
            record = controller.client.save_profile(
                "prompts", {"name": n, "description": desc, "content": text}, profile_id or ""
            )
            session.prompts = controller.client.profiles("prompts")
            return choices(session, pid=record["profile_id"])

        return guarded(session, action)

    def remove_profile(kind: str) -> Any:
        def callback(session: Session, profile_id: str, confirmed: bool) -> dict[Any, Any]:
            def action() -> dict[Any, Any]:
                if not confirmed or not profile_id:
                    raise BackendError("Select a profile and confirm deletion.")
                controller.client.delete_profile(kind, profile_id)
                setattr(session, kind, controller.client.profiles(kind))
                result = choices(session)
                result[
                    delete_assistant_confirm if kind == "assistants" else delete_prompt_confirm
                ] = False
                return result

            return guarded(session, action)

        return callback

    def use_profile(kind: str) -> Any:
        def callback(
            session: Session, payload: dict[str, Any] | None, profile_id: str
        ) -> dict[Any, Any]:
            def action() -> dict[Any, Any]:
                if not profile_id:
                    raise BackendError("Select a saved profile first.")
                if session.key in session.pending:
                    raise BackendError("Finish or discard the pending submission first.")
                session.remember(payload)
                if not session.active_id:
                    controller.new(session, payload)
                    session.drafts[session.key] = read_draft(payload)
                controller.client.apply_profile(str(session.active_id), kind, profile_id)
                controller.refresh(session)
                return choices(session)

            return guarded(session, action)

        return callback

    def require_chat(session: Session) -> str:
        if not session.active_id:
            raise BackendError("Select or create a chat first.")
        if session.key in session.pending:
            raise BackendError("Finish or discard the pending submission first.")
        return session.active_id

    def preferences(session: Session, text: str, lang: str) -> dict[Any, Any]:
        def action() -> dict[Any, Any]:
            controller.client.update_conversation(
                require_chat(session), system_prompt=text, response_language=lang
            )
            controller.refresh(session)
            return choices(session)

        return guarded(session, action)

    def choose_message(session: Session, key: str) -> dict[Any, Any]:
        turn = next(
            (m for m in (session.conversation or {}).get("messages", []) if m["message_id"] == key),
            {},
        )
        return {edited: turn.get("content", "") if turn.get("role") == "user" else ""}

    def branch(mode: str) -> Any:
        def callback(
            session: Session,
            payload: dict[str, Any] | None,
            key: str | None,
            text: str,
            mdl: str | None,
        ) -> dict[Any, Any]:
            def action() -> dict[Any, Any]:
                original_id = require_chat(session)
                session.remember(payload)
                fields: dict[str, Any] = {"mode": mode}
                if key:
                    fields["message_id"] = key
                if mode == "edit":
                    fields["content"] = text
                if mdl:
                    fields["model"] = mdl
                record = controller.client.branch_conversation(original_id, **fields)
                controller.refresh(session)
                controller.select(session, record["conversation_id"], payload)
                return {**choices(session), download: None, comparison: "", analysis: ""}

            return guarded(session, action)

        return callback

    def export_chat(session: Session, format: str) -> dict[Any, Any]:
        def action() -> dict[Any, Any]:
            key = require_chat(session)
            if server_mode():
                return {
                    download: f'<a href="/account/export/{key}?format={format}" download>Download {format.upper()}</a>'
                }
            content = controller.client.export_conversation(key, format)
            directory = Path(tempfile.mkdtemp(prefix="localrag-export-"))
            path = directory / f"chat-{key}.{'json' if format == 'json' else 'md'}"
            path.write_text(content, encoding="utf-8")
            return {download: str(path)}

        return guarded(session, action)

    def compare_models(
        session: Session, question: str, first: str, second: str
    ) -> Iterator[dict[Any, Any]]:
        chat_id = session.active_id
        pending = session.key in session.pending
        status = tr(session, "Comparing models…")
        yield {comparison: status, notice: status, compare: gr.update(interactive=False)}

        def action() -> dict[Any, Any]:
            if pending:
                raise BackendError("Finish or discard the pending submission first.")
            if not question.strip():
                raise BackendError("Enter a comparison question.")
            if not first or not second or first == second:
                raise BackendError("Choose two different local models.")
            result = controller.client.compare_models(chat_id, question, [first, second])
            return {comparison: json.dumps(result, indent=2, ensure_ascii=False)}

        result = guarded(session, action)
        if session.error:
            result[comparison] = tr(session, session.error)
        result[compare] = gr.update(interactive=True)
        yield result

    def analyse_documents(
        session: Session, ids: list[str], task: str, format: str, text: str, mdl: str
    ) -> dict[Any, Any]:
        def action() -> dict[Any, Any]:
            result = controller.client.analyse_documents(
                document_ids=ids or [],
                task=task,
                output_format=format,
                instructions=text,
                model=mdl or "",
                conversation_id=session.active_id,
            )
            return {
                analysis: result["answer"]
                + "\n\n"
                + json.dumps(result["sources"], indent=2, ensure_ascii=False)
            }

        return {analysis: "", **guarded(session, action)}

    refresh.click(load_tools, inputs=state, **options)
    assistant.input(load_assistant, inputs=[state, assistant], **options)
    prompt.input(load_prompt, inputs=[state, prompt], **options)
    save_assistant.click(store_assistant, inputs=[state, assistant, *form], **options)
    save_prompt.click(
        store_prompt,
        inputs=[state, prompt, prompt_name, prompt_description, prompt_content],
        **options,
    )
    delete_assistant.click(
        remove_profile("assistants"), inputs=[state, assistant, delete_assistant_confirm], **options
    )
    delete_prompt.click(
        remove_profile("prompts"), inputs=[state, prompt, delete_prompt_confirm], **options
    )
    events = [
        apply_assistant.click(
            use_profile("assistant"), inputs=[state, composer, assistant], **options
        ),
        apply_prompt.click(use_profile("prompt"), inputs=[state, composer, prompt], **options),
        save_chat_preferences.click(
            preferences, inputs=[state, chat_prompt, chat_language], **options
        ),
    ]
    message.input(choose_message, inputs=[state, message], **options)
    for button, mode in [(fork, "fork"), (regenerate, "regenerate"), (edit, "edit")]:
        events.append(
            button.click(
                branch(mode), inputs=[state, composer, message, edited, branch_model], **options
            )
        )
    export.click(export_chat, inputs=[state, export_format], **options)
    compare.click(
        compare_models, inputs=[state, comparison_question, first_model, second_model], **options
    )
    analyse.click(
        analyse_documents,
        inputs=[state, documents, task, output_format, instructions, analysis_model],
        **options,
    )

    def bind_refresh(tab: gr.Tab) -> None:
        tab.select(load_tools, inputs=state, **options)

    return events, bind_refresh

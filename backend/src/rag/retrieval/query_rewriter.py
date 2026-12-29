"""LLM-based query rewriting for follow-up questions and ambiguous queries.

A follow-up question like "What about the deadline?" is not searchable on its
own.  The rewriter sends the conversation history to the LLM and asks it to
produce a self-contained search query that can be understood without context.
"""

import logging

from rag.errors import AppError
from rag.models import HistoryMessage
from rag.providers.ollama import OllamaClient

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = """You are a search query rewriter.
Your task: given a conversation history and a follow-up question, produce a
single self-contained search query that captures the information need.
Rules:
- Output ONLY the rewritten query, nothing else.
- Keep it concise (one sentence or a short phrase).
- Preserve the original language of the question.
- If the question is already self-contained, return it unchanged.
- Do not add speculation or new topics not present in the conversation."""


async def rewrite_query(
    question: str,
    history: list[HistoryMessage],
    model: str,
    ollama: OllamaClient,
) -> str:
    """Reformulate a follow-up question into a standalone search query.

    Returns the original question unchanged when:
    - There is no conversation history (first question is always self-contained).
    - The LLM call fails (safe fallback, never raise).
    - The rewritten query is empty or suspiciously long.
    """
    if not history or not question.strip():
        return question

    # Summarise recent turns (last 4 turns max to stay within context)
    recent = history[-4:]
    history_text = "\n".join(
        f"{'User' if turn.role == 'user' else 'Assistant'}: {turn.content[:400]}" for turn in recent
    )
    user_message = (
        f"Conversation history:\n{history_text}\n\nFollow-up question: {question}\n\n"
        "Rewritten standalone search query:"
    )

    try:
        info = await ollama.model_info(model, "completion")
        result = await ollama.chat(
            info.name,
            [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": user_message},
            ],
            temperature=0.0,
            context_length=min(info.context_length, 2048),
            answer_tokens=128,
        )
        rewritten = result.strip()
        if rewritten and len(rewritten) < len(question) * 4:
            logger.info(
                "query_rewritten", extra={"original": question[:80], "rewritten": rewritten[:80]}
            )
            return rewritten
    except AppError as exc:
        logger.warning("query_rewrite_failed", extra={"error_code": exc.code})
    return question

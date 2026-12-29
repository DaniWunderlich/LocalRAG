"""Deterministic lexical token estimation and boundary-aware overlapping chunks.

The offline estimate counts Unicode word runs in groups of at most three
characters and each punctuation mark separately. It is deliberately more
conservative than the common four-characters-per-token rule for Latin prose.
It is an estimate, not the exact tokeniser of an arbitrary Ollama model.
Both chunking and context assembly use this same method.
"""

import re
from typing import Literal

from rag.models import Chunk, PageContent

TOKEN_PATTERN = re.compile(r"\w{1,3}|[^\w\s]", re.UNICODE)

ChunkingStrategy = Literal["fixed_size", "recursive", "section_based"]


def count_tokens(text: str) -> int:
    """Estimate lexical tokens without downloading a tokeniser at runtime."""
    return sum(1 for _ in TOKEN_PATTERN.finditer(text))


def chunk_pages(
    pages: list[PageContent],
    chunk_size: int,
    overlap: int,
    strategy: ChunkingStrategy = "fixed_size",
) -> list[Chunk]:
    """Dispatch to the selected chunking strategy."""
    if chunk_size <= 0 or not 0 <= overlap < chunk_size:
        raise ValueError("Chunk size must be positive and exceed the overlap.")
    if strategy == "section_based":
        return _chunk_by_section(pages, chunk_size, overlap)
    if strategy == "recursive":
        return _chunk_recursive(pages, chunk_size, overlap)
    return _chunk_fixed(pages, chunk_size, overlap)


def _chunk_fixed(pages: list[PageContent], chunk_size: int, overlap: int) -> list[Chunk]:
    """Original fixed-size strategy: prefer paragraph and sentence boundaries."""
    chunks: list[Chunk] = []
    for page in pages:
        spans = list(TOKEN_PATTERN.finditer(page.text))
        start = 0
        while start < len(spans):
            end = min(start + chunk_size, len(spans))
            if end < len(spans):
                lower = start + max(overlap + 1, chunk_size // 2)
                for boundary in (r"\n\s*\n", r"[.!?]\s+", r"\s+"):
                    candidates = [
                        i
                        for i in range(lower, end + 1)
                        if re.search(boundary, page.text[spans[i - 1].start() : spans[i].start()])
                    ]
                    if candidates:
                        end = candidates[-1]
                        break
            text = page.text[spans[start].start() : spans[end - 1].end()].strip()
            chunks.append(
                Chunk(
                    text=text,
                    page=page.page,
                    section=page.section,
                    chunk_index=len(chunks),
                    token_count=count_tokens(text),
                )
            )
            if end == len(spans):
                break
            start = max(start + 1, end - overlap)
    return chunks


def _chunk_recursive(pages: list[PageContent], chunk_size: int, overlap: int) -> list[Chunk]:
    """Recursive strategy: split at paragraph → sentence → word boundaries in order."""
    _SEPARATORS = ["\n\n", "\n", ". ", "! ", "? ", " ", ""]
    chunks: list[Chunk] = []

    def _split(text: str, separators: list[str]) -> list[str]:
        if not separators or count_tokens(text) <= chunk_size:
            return [text]
        sep = separators[0]
        rest = separators[1:]
        if sep == "":
            # Character-level fallback
            spans = list(TOKEN_PATTERN.finditer(text))
            parts = []
            i = 0
            while i < len(spans):
                j = min(i + chunk_size, len(spans))
                parts.append(text[spans[i].start() : spans[j - 1].end()])
                i = max(i + 1, j - overlap)
            return parts
        parts = text.split(sep)
        result: list[str] = []
        current = ""
        for part in parts:
            candidate = (current + sep + part).strip() if current else part
            if count_tokens(candidate) > chunk_size and current:
                result.extend(_split(current, rest))
                current = part
            else:
                current = candidate
        if current:
            result.extend(_split(current, rest))
        return result

    for page in pages:
        for segment in _split(page.text, _SEPARATORS):
            seg = segment.strip()
            if seg:
                chunks.append(
                    Chunk(
                        text=seg,
                        page=page.page,
                        section=page.section,
                        chunk_index=len(chunks),
                        token_count=count_tokens(seg),
                    )
                )
    # Apply overlap by carrying forward the tail of the previous chunk.
    if overlap > 0:
        overlapped: list[Chunk] = []
        for i, chunk in enumerate(chunks):
            if i > 0 and chunk.page == chunks[i - 1].page:
                prev_tail = chunks[i - 1].text
                tail_tokens = list(TOKEN_PATTERN.finditer(prev_tail))
                if len(tail_tokens) > overlap:
                    tail = prev_tail[tail_tokens[-overlap].start() :].strip()
                    text = (tail + " " + chunk.text).strip()
                    overlapped.append(
                        chunk.model_copy(update={"text": text, "token_count": count_tokens(text)})
                    )
                    continue
            overlapped.append(chunk)
        return overlapped
    return chunks


def _chunk_by_section(pages: list[PageContent], chunk_size: int, overlap: int) -> list[Chunk]:
    """Section-based strategy: keep section content intact; overflow falls back to fixed."""
    chunks: list[Chunk] = []
    # Group consecutive pages by section
    sections: list[tuple[str | None, list[PageContent]]] = []
    for page in pages:
        if sections and sections[-1][0] == page.section:
            sections[-1][1].append(page)
        else:
            sections.append((page.section, [page]))

    for section, section_pages in sections:
        combined = " ".join(p.text for p in section_pages).strip()
        if count_tokens(combined) <= chunk_size:
            if combined:
                chunks.append(
                    Chunk(
                        text=combined,
                        page=section_pages[0].page,
                        section=section,
                        chunk_index=len(chunks),
                        token_count=count_tokens(combined),
                    )
                )
        else:
            # Section too large: fall back to fixed-size within the section
            overflow = _chunk_fixed(section_pages, chunk_size, overlap)
            for c in overflow:
                chunks.append(c.model_copy(update={"chunk_index": len(chunks)}))
    return chunks

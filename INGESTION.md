# Document organisation, ingestion and source updates

[Deutsch](INGESTION.de.md) | [Setup](README.md) | [Server access](SERVER.md)

## Library metadata and originals

Select a library row and open **Document metadata** to inspect file type, size,
available embedded creation/modification dates, import/index dates, content hash,
embedding model, parser, progress and content version. Unknown legacy dates stay
unset. Source imports also record available filesystem timestamps. Add tags one
per line and choose manual KB assignments, then save. Named shared KB readers
can inspect metadata and originals but cannot edit it. Hidden KB memberships
remain hidden. KB names/descriptions can be edited in the KB panel.

**Metadata filters** combines filename search and KB selection with file type,
status, tag, source, UTC import dates and size bounds. The library summary reports
the filtered/total document count, bytes and chunks. The REST equivalents are
`GET /api/v1/documents` with filter query parameters, `GET /api/v1/documents/stats`
and `PATCH /api/v1/documents/{id}` with `tags` and/or `knowledge_base_ids`.
An explicitly empty manual KB selection survives restarts.

**Open original** uses an authenticated proxy and preserves PDF page fragments.
Source disclosures link to the original page. PDF/PNG/JPEG may be displayed inline;
other formats download as attachments with no MIME sniffing. The preview shows
the parsed pages used for the indexed version; **Show indexed chunks** displays
their chunk/page boundaries. Personal access checks also apply to these routes.

## Local OCR and optional Docling

The backend image includes Tesseract with English/German data and Poppler. Default
parsing reads PDF text and applies local OCR to image-based/low-text PDF pages,
PNG, JPEG, TIFF and BMP. Mixed PDF page numbers and multi-frame image numbering are
retained. Text, Markdown, HTML, CSV, DOCX, XLSX and PPTX retain their existing parsers.
Image/OCR decoding does not contact an external service or download models.

`OCR_ENABLED`, `OCR_LANGUAGES`, `OCR_TIMEOUT_SECONDS`, `OCR_MAX_PAGES` and
`OCR_MAX_PIXELS` bound processing. Defaults: enabled, `eng+deu`, 60 seconds per
external tool invocation, 200 pages, 20 million input pixels; rendered PDF pages
are capped at 4000 pixels on the longest side. Native development needs Tesseract
and Poppler in PATH, or explicit `TESSERACT_COMMAND`/`PDF_RENDER_COMMAND` paths.
Unavailable tools and limits produce failed, retryable document jobs.

For richer reading order/layout/table handling, explicitly set
`PARSER_PROVIDER=docling`, `DOCLING_URL`, optional `DOCLING_API_KEY` and timeout.
The adapter targets the [Docling Serve v1.21 file conversion API](https://github.com/docling-project/docling-serve/blob/v1.21.0/docs/usage.md).
It uploads the local file, requests structured JSON, preserves text/table reading
order and page provenance, and rejects partial conversion. It never silently
substitutes another parser after an upstream failure.

`deploy/compose.docling.yaml` supplies an optional, unpublished `docling` profile
with the verified `quay.io/docling-project/docling-serve:v1.21.0` image. Supply a
pre-populated local model-artifact directory at `DOCLING_MODELS_DIRECTORY`; its
contents must be the artifacts expected by that Docling version. Follow the
[upstream artifact setup instructions](https://github.com/docling-project/docling-serve).
The supplied service mounts these artifacts read-only at `/models`, disables Hub
downloads, remote model services and its UI, and applies separate resource limits.
After preparing artifacts, explicitly enable it with both Compose files and
`--profile docling`. The default stack continues using local Tesseract.
The adapter has HTTP contract tests; the optional model-bearing Docling service
was not part of the local end-to-end OCR acceptance. Actual Tesseract acceptance
processed generated scanned images and a mixed PDF without networking.

## Background indexing

Both library files and private chat attachments use the persistent job lifecycle:
queued → processing → indexed, failed or cancelled. Progress identifies parsing,
chunking and embedding. Duplicate work on one document is coalesced; edits to tags
and memberships made during indexing are retained. Queued and running jobs can be
cancelled and retried. Interrupted workers retain a queued record for recovery.

The composer waits for its own attachments before submitting the question and
shows indexing progress. A failed attachment must be retried or removed; the
backend rejects questions with incomplete attachments rather than silently
answering without their evidence. Long generations, source syncs and tools use
separate frontend queues so chat navigation and reads stay usable. Moving to
another chat preserves its draft and keeps the response bound to the original chat.

## Source settings and immutable content

In **Sources**, create/select a source to edit its directory, KBs, enabled state,
automatic scheduling, interval, include/exclude globs and deleted-file behaviour.
History includes completion time, outcome, counters and errors. A directory edit
takes effect on the next sync; include/exclude changes can remove old bindings.
On a server, approved source roots and ownership checks still apply. Mount NAS/SMB
directories as read-only local paths inside the backend container.

Each source/file binding records its hash, contributed KBs and file revision.
Changed files are copied to a fresh immutable original and fully indexed **before**
the binding moves. Failed parsing/embedding retains the previous working binding.
Identical content is reused within the same owner. Different sources retain
independent bindings and KB contributions to that content.

Removing/replacing one binding cannot delete content used by another source,
manual library membership or saved chat evidence. Unreferenced source-managed
content can be removed; referenced historical originals are retained. Selecting
**Keep documents** pins removed-source content in the library. Deleting a source
through the UI keeps its documents; REST `remove_documents=true` cleans up only
content with no remaining references. Legacy records without enough provenance
are retained conservatively. Historical chat source snapshots remain unchanged.

## Retrieval and measured quality

Hybrid search now runs BM25 over **all authorized indexed chunks**, independently
of dense results, and merges rankings with weighted Reciprocal Rank Fusion.
It can recover exact identifiers absent from the dense candidate list. Optional
BM25 reranking applies after fusion. Private attachments, selected KBs and named
sharing bound both searches identically.

`HYBRID_SEARCH=false` keeps dense retrieval as the default. Set it explicitly or
use the per-chat retrieval overrides. `HYBRID_BM25_WEIGHT` controls fusion;
`RAG_MIN_SCORE` filters dense cosine scores, while the sparse branch requires a
lexical match. `score_kind` distinguishes dense and BM25 measurements; `fusion_score`
is a ranking value, not confidence. These values are not mutually comparable or
probabilities. Parser/chunking changes affect subsequent indexing; reindex when
changing how existing documents should be processed.

The [evaluation guide and measured results](eval/README.md) compare actual local
models on a synthetic bilingual corpus. They record improvements and regressions,
unsupported questions, citation-format issues and model-dependent limitations.

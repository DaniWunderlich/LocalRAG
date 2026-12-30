"""Shared, user-facing help for controls that appear in several places."""

TEMPERATURE_HELP = (
    "Low (0–0.3): less variation and more consistent wording. High (0.7–1): more variation, "
    "for example for creative ideas. No value guarantees factual accuracy; check important "
    "claims. The effect depends on the model."
)

APPEARANCE_HELP = (
    "## Appearance\nChoose a mode at the top of the workspace: **Sun — Light** uses a light "
    "background; **Moon — Dark** uses a dark background; **Screen — System** follows your "
    "device's light/dark setting, including automatic changes. The browser remembers your choice."
)

LIBRARY_HELP = {
    "filters": "Narrow the document list by file type, status, tag, source, import date or size. Combine filters, or reset them to show all documents again.",
    "knowledge_bases": "Create knowledge bases and select a row to rename one or edit its description. Use the filter to view its documents; deleting a knowledge base keeps the original files in the library.",
    "metadata": "Select a document in the list first. Inspect its metadata, edit tags and knowledge base assignments, or open the original file.",
    "preview": "Select a document first, then display the extracted text or the indexed chunks used to find evidence for answers.",
    "search": "Enter a question or search terms to find matching excerpts in the accessible library. This shows the evidence itself without generating an answer.",
}

LIBRARY_SECTION_IDS = {
    "library-filters": "filters",
    "kb-panel": "knowledge_bases",
    "document-metadata-panel": "metadata",
    "doc-preview-panel": "preview",
    "library-search": "search",
}

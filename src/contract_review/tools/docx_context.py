from io import BytesIO
from pathlib import Path

from adeu.ingest import extract_text_from_stream


def extract_clean_text(docx_path: Path) -> str:
    """Project a .docx to clean (accepted-changes, no appendix) Markdown text.

    Deterministic, no LLM call. Used to build the analyst subagent's read-only
    context so it doesn't have to spend tool-call turns reading the reference
    documents itself.
    """
    with docx_path.open("rb") as f:
        stream = BytesIO(f.read())
    return extract_text_from_stream(stream, filename=docx_path.name, clean_view=True, include_appendix=False)

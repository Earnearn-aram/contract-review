"""Validation for the three .docx files a review runs on.

Everything here is a boundary check on input from a browser, so none of it
trusts the client: the page does the same checks for fast feedback, and they are
repeated here because that is where they count.
"""

import re
from collections.abc import Iterable
from pathlib import Path

from contract_review.tools.docx_context import extract_clean_text

MAX_UPLOAD_BYTES = 20 * 1024 * 1024

# A .docx is a zip. Checking the extension alone accepts a PDF someone renamed,
# which then fails much later inside Adeu with a error that means nothing to the
# person who uploaded it.
_ZIP_MAGIC = b"PK\x03\x04"

_UNSAFE_STEM = re.compile(r"[^A-Za-z0-9._-]+")


class UploadRejected(Exception):
    """An upload the pipeline could not use, with the field it arrived in.

    Carries `field` because "that isn't a Word file" is unhelpful when three
    files were sent at once.
    """

    def __init__(self, code: str, field: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.field = field
        self.message = message


def safe_stem(filename: str | None, *, fallback: str = "contract") -> str:
    """A filename stem safe to build an output path from.

    The uploaded name reaches the filesystem as the redlined file's name, so it
    is stripped to a known charset rather than merely basenamed - `..` survives
    `Path().name`, and a stem of dots or separators would escape the job's
    directory.
    """
    stem = Path(filename or "").name.removesuffix(".docx")
    stem = _UNSAFE_STEM.sub("_", stem).strip("._-")
    return stem[:80] or fallback


def save_docx(*, field: str, filename: str | None, chunks: Iterable[bytes], dest_dir: Path) -> Path:
    """Stream an uploaded .docx to `dest_dir` and reject what a review can't use.

    Raises `UploadRejected` for a non-.docx name, a file that isn't a zip, one
    over `MAX_UPLOAD_BYTES`, or - the reason this bothers to parse the document
    at all - one that extracts to no text.

    That last check is the important one. `run_review` treats a template that
    extracts to nothing as no template at all, and says so only in a log line;
    a scanned or broken upload would otherwise be silently discarded and the
    reviewer told no template was supplied, while looking at the file they just
    attached. Parsing here costs one pass and no model call, so the run fails in
    seconds instead of after a full review.
    """
    if not (filename or "").lower().endswith(".docx"):
        raise UploadRejected(
            "bad_upload", field, f"{filename or 'the file'} is not a .docx - Word files only."
        )

    dest = dest_dir / f"{field}.docx"
    size = 0
    first = True
    with dest.open("wb") as handle:
        for chunk in chunks:
            if first:
                first = False
                if not chunk.startswith(_ZIP_MAGIC):
                    raise UploadRejected(
                        "bad_upload",
                        field,
                        f"{filename} is named .docx but is not a Word file.",
                    )
            size += len(chunk)
            # Checked while streaming: Starlette does not cap upload size, so
            # waiting until the file is written is how a single request fills
            # the machine's disk.
            if size > MAX_UPLOAD_BYTES:
                raise UploadRejected(
                    "too_large",
                    field,
                    f"{filename} is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
                )
            handle.write(chunk)

    if size == 0:
        raise UploadRejected("bad_upload", field, f"{filename} is empty.")

    try:
        text = extract_clean_text(dest)
    except Exception as error:  # noqa: BLE001 - any parse failure is the same answer to the user
        raise UploadRejected(
            "bad_upload", field, f"{filename} could not be read as a Word document."
        ) from error
    if not text.strip():
        raise UploadRejected(
            "no_text",
            field,
            f"{filename} contains no readable text. A scan or an image-only export "
            "cannot be reviewed - upload the original Word file.",
        )

    return dest

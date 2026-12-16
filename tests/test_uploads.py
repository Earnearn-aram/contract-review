"""Tests for the upload boundary in `web/uploads.py`.

Pure functions, no HTTP client. Adeu's own parsing is covered in
`test_redline.py`, so `extract_clean_text` is stubbed where the point is which
answer a caller gets rather than how a .docx is read.
"""

import zipfile
from pathlib import Path

import pytest

from contract_review.web import uploads
from contract_review.web.uploads import UploadRejected, safe_stem, save_docx

DATA = Path(__file__).resolve().parents[1] / "data"
CONTRACT = DATA / "mock_nda_filled.docx"


def _chunks(data: bytes, size: int = 1024):
    return [data[at : at + size] for at in range(0, len(data), size)] or [b""]


# --- safe_stem ------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("agreement.docx", "agreement"),
        ("Example Client Services.docx", "Example_Client_Services"),
        ("../../etc/passwd.docx", "passwd"),
        ("....docx", "contract"),
        ("", "contract"),
        (None, "contract"),
        ("/absolute/path/deal.docx", "deal"),
    ],
)
def test_safe_stem(given, expected):
    """The uploaded name becomes the redlined file's name, so it reaches the
    filesystem. `Path().name` alone leaves `..` intact."""
    assert safe_stem(given) == expected


def test_safe_stem_is_length_capped():
    assert len(safe_stem("x" * 400 + ".docx")) == 80


def test_safe_stem_never_yields_a_traversing_path():
    assert ".." not in safe_stem("..")
    assert "/" not in safe_stem("a/b/c.docx")


# --- save_docx ------------------------------------------------------------


def test_saves_a_real_docx(tmp_path):
    saved = save_docx(
        field="contract",
        filename="agreement.docx",
        chunks=_chunks(CONTRACT.read_bytes()),
        dest_dir=tmp_path,
    )
    assert saved == tmp_path / "contract.docx"
    assert saved.read_bytes() == CONTRACT.read_bytes()


def test_rejects_a_non_docx_extension(tmp_path):
    with pytest.raises(UploadRejected) as raised:
        save_docx(field="contract", filename="scan.pdf", chunks=[b"%PDF-1.7"], dest_dir=tmp_path)
    assert raised.value.code == "bad_upload"
    assert raised.value.field == "contract"


def test_rejects_a_renamed_non_zip(tmp_path):
    """A .docx is a zip. Trusting the extension pushes the failure down into
    Adeu, where the error means nothing to whoever uploaded it."""
    with pytest.raises(UploadRejected) as raised:
        save_docx(field="template", filename="scan.docx", chunks=[b"%PDF-1.7 not a zip"], dest_dir=tmp_path)
    assert raised.value.code == "bad_upload"
    assert raised.value.field == "template"


def test_rejects_an_empty_file(tmp_path):
    with pytest.raises(UploadRejected) as raised:
        save_docx(field="contract", filename="empty.docx", chunks=[b""], dest_dir=tmp_path)
    assert raised.value.code == "bad_upload"


def test_rejects_a_file_over_the_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads, "MAX_UPLOAD_BYTES", 64)
    with pytest.raises(UploadRejected) as raised:
        save_docx(
            field="contract",
            filename="big.docx",
            chunks=_chunks(CONTRACT.read_bytes()),
            dest_dir=tmp_path,
        )
    assert raised.value.code == "too_large"


def test_rejects_a_docx_that_extracts_to_nothing(tmp_path, monkeypatch):
    """`run_review` treats a blank template as no template and says so only in a
    log line. Without this check a scan would be silently discarded and the
    reviewer told no template was supplied, while looking at the one they sent.
    """
    monkeypatch.setattr(uploads, "extract_clean_text", lambda path: "   \n\t ")
    with pytest.raises(UploadRejected) as raised:
        save_docx(
            field="template",
            filename="scanned.docx",
            chunks=_chunks(CONTRACT.read_bytes()),
            dest_dir=tmp_path,
        )
    assert raised.value.code == "no_text"
    assert raised.value.field == "template"
    assert "scanned.docx" in raised.value.message


def test_a_parse_failure_reads_as_a_bad_upload(tmp_path, monkeypatch):
    def _explode(path):
        raise ValueError("corrupt")

    monkeypatch.setattr(uploads, "extract_clean_text", _explode)
    with pytest.raises(UploadRejected) as raised:
        save_docx(
            field="contract",
            filename="broken.docx",
            chunks=_chunks(CONTRACT.read_bytes()),
            dest_dir=tmp_path,
        )
    assert raised.value.code == "bad_upload"


def test_a_zip_that_is_not_a_docx_is_rejected(tmp_path):
    """Passes the magic-byte check and still isn't reviewable, which is why the
    text check exists rather than the byte check alone."""
    archive = tmp_path / "src.zip"
    with zipfile.ZipFile(archive, "w") as handle:
        handle.writestr("notes.txt", "hello")
    dest = tmp_path / "out"
    dest.mkdir()

    with pytest.raises(UploadRejected) as raised:
        save_docx(
            field="contract",
            filename="src.docx",
            chunks=_chunks(archive.read_bytes()),
            dest_dir=dest,
        )
    assert raised.value.code in {"bad_upload", "no_text"}

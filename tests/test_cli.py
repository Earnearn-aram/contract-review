"""Tests for `cli.py`.

No API key and no model call: `run_review` is replaced with a fake that records
its kwargs and hands back a real `ReviewReport`, since `render_summary` consumes
`report.summary` for the stderr half of the output.

The patch target matters. `cli.review` imports `run_review` inside the function
body, so patching `contract_review.cli.run_review` silently does nothing - the
name does not exist on the module until the command runs, and the import then
rebinds it. It has to be patched where it is defined.
"""

import json

import pytest
from typer.testing import CliRunner

from contract_review import cli
from contract_review.pipeline.summary import build_summary
from contract_review.schemas import ReviewReport

runner = CliRunner()


@pytest.fixture
def contract(tmp_path):
    path = tmp_path / "some_contract.docx"
    path.write_bytes(b"not really a docx; the CLI only checks the path exists")
    return path


@pytest.fixture
def fake_run(monkeypatch) -> dict:
    """Replace run_review, recording the kwargs the CLI hands it."""
    from contract_review.pipeline import review as review_module

    seen: dict = {}

    def _fake(**kwargs):
        seen.update(kwargs)
        return ReviewReport(
            contract_type=kwargs["contract_type"],
            playbook=kwargs["contract_type"],
            contract_path=str(kwargs["contract_path"]),
            output_docx_path=str(kwargs["output_path"]),
            summary=build_summary([], []),
            findings=[],
            outcomes=[],
        )

    monkeypatch.setattr(review_module, "run_review", _fake)
    return seen


def test_only_the_contract_and_its_type_are_required(contract, fake_run):
    result = runner.invoke(cli.app, ["--contract", str(contract), "--contract-type", "nda"])

    assert result.exit_code == 0, result.output
    assert fake_run["template_path"] is None
    assert fake_run["checklist_path"] is None


def test_contract_type_is_required(contract, fake_run):
    result = runner.invoke(cli.app, ["--contract", str(contract)])

    assert result.exit_code != 0
    assert not fake_run


def test_contract_is_required(fake_run):
    result = runner.invoke(cli.app, ["--contract-type", "nda"])

    assert result.exit_code != 0
    assert not fake_run


def test_unknown_contract_type_is_rejected(contract, fake_run):
    """The choice list is the registry, so an unsupported type never reaches the
    pipeline - and a typo is caught before a whole run is spent on it."""
    result = runner.invoke(cli.app, ["--contract", str(contract), "--contract-type", "no_such_type"])

    assert result.exit_code != 0
    assert not fake_run


def test_template_and_checklist_are_forwarded_when_given(contract, tmp_path, fake_run):
    template = tmp_path / "standard_terms.docx"
    template.write_bytes(b"x")
    checklist = tmp_path / "checklist.docx"
    checklist.write_bytes(b"x")

    result = runner.invoke(
        cli.app,
        [
            "--contract",
            str(contract),
            "--contract-type",
            "consultancy_agreement",
            "--template",
            str(template),
            "--checklist",
            str(checklist),
        ],
    )

    assert result.exit_code == 0, result.output
    assert fake_run["template_path"] == template
    assert fake_run["checklist_path"] == checklist
    assert fake_run["contract_type"] == "consultancy_agreement"


def test_report_json_goes_to_stdout_and_the_summary_to_stderr(contract, fake_run):
    """`contract-review ... > report.json` must not swallow the human-readable
    half, and the JSON half must stay parseable with nothing else mixed in."""
    result = runner.invoke(cli.app, ["--contract", str(contract), "--contract-type", "nda"])

    assert result.exit_code == 0, result.output
    parsed = json.loads(result.stdout)
    assert parsed["contract_type"] == "nda"
    assert "CONTRACT REVIEW SUMMARY" in result.stderr
    assert "CONTRACT REVIEW SUMMARY" not in result.stdout


def test_missing_playbook_warns_on_stderr(contract, fake_run, monkeypatch):
    """A thinner review is not a failure, but it must not be silent."""
    monkeypatch.setattr(cli, "list_playbooks", lambda: ["consultancy_agreement"])

    result = runner.invoke(cli.app, ["--contract", str(contract), "--contract-type", "nda"])

    assert result.exit_code == 0, result.output
    assert "no playbook ships for 'nda'" in result.stderr
    assert "no playbook" not in result.stdout


def test_no_warning_when_a_playbook_ships(contract, fake_run):
    result = runner.invoke(cli.app, ["--contract", str(contract), "--contract-type", "nda"])

    assert result.exit_code == 0, result.output
    assert "no playbook" not in result.stderr


def test_short_flag_selects_the_contract_type(contract, fake_run):
    """-t is what the README and CLAUDE.md tell people to type."""
    result = runner.invoke(cli.app, ["--contract", str(contract), "-t", "consultancy_agreement"])

    assert result.exit_code == 0, result.output
    assert fake_run["contract_type"] == "consultancy_agreement"


def test_report_json_records_the_playbook_applied(contract, fake_run):
    """A run without a playbook is a thinner review, so whoever consumes the JSON
    downstream has to be able to tell which one they got."""
    result = runner.invoke(cli.app, ["--contract", str(contract), "-t", "nda"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["playbook"] == "nda"


def test_out_path_is_forwarded_verbatim(contract, tmp_path, fake_run):
    """_ensure_redlined_stem is run_review's job, not the CLI's - the CLI must not
    pre-empt it, or the suffix would be applied twice."""
    out = tmp_path / "reviewed.docx"
    result = runner.invoke(cli.app, ["--contract", str(contract), "-t", "nda", "-o", str(out)])

    assert result.exit_code == 0, result.output
    assert fake_run["output_path"] == out


def test_library_logging_never_reaches_stdout(contract, monkeypatch):
    """`contract-review ... > report.json` must produce valid JSON. Adeu logs
    through structlog, whose default is every debug line on stdout - so reading
    a real document mid-run used to interleave log lines with the report."""
    from pathlib import Path

    from contract_review.pipeline import review as review_module
    from contract_review.tools.docx_context import extract_clean_text

    sample = Path(__file__).resolve().parents[1] / "data" / "mock_nda_filled.docx"

    def _reads_a_real_document(**kwargs):
        extract_clean_text(sample)  # the Adeu call that logs
        return ReviewReport(
            contract_type=kwargs["contract_type"],
            playbook=None,
            contract_path=str(kwargs["contract_path"]),
            output_docx_path=str(kwargs["output_path"]),
            summary=build_summary([], []),
            findings=[],
            outcomes=[],
        )

    monkeypatch.setattr(review_module, "run_review", _reads_a_real_document)

    result = runner.invoke(cli.app, ["--contract", str(contract), "--contract-type", "nda"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["contract_type"] == "nda"
    assert "CommentsManager" not in result.stdout

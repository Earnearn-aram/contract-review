"""Tests for the HTTP layer in `web/app.py`.

No API key, no network, no model: `run_review` is replaced with fakes that write
a file, write nothing, or raise. The executor is injected so a review runs inline
inside the POST instead of racing a worker thread - without that these tests
would have to poll and sleep.
"""

import logging
import time
from concurrent.futures import Executor, Future
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from contract_review.config import Settings
from contract_review.pipeline.progress import ProgressEvent
from contract_review.pipeline.summary import build_summary
from contract_review.schemas import (
    ClauseFinding,
    EditOutcome,
    IssueType,
    ModelUsage,
    ReviewReport,
    Severity,
)
from contract_review.web import app as web_app
from contract_review.web import jobs as web_jobs
from contract_review.web.jobs import JobManager

DATA = Path(__file__).resolve().parents[1] / "data"
CONTRACT = DATA / "mock_nda_filled.docx"
TEMPLATE = DATA / "thai_nda_template.docx"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _finding(clause_ref="Term", **overrides) -> ClauseFinding:
    base = {
        "clause_ref": clause_ref,
        "target_text": "Non-Disclosure Agreement",
        "issue": "an issue",
        "issue_type": IssueType.UNFAVORABLE_TERM,
        "severity": Severity.HIGH,
        "proposed_text": None,
        "rationale": "a rationale",
    }
    base.update(overrides)
    return ClauseFinding(**base)


class _Inline(Executor):
    """Runs the review during `submit`, so a POST returns a finished job."""

    def submit(self, fn, /, *args, **kwargs):
        future: Future = Future()
        try:
            future.set_result(fn(*args, **kwargs))
        except BaseException as error:  # noqa: BLE001 - mirrored into the future like a real executor
            future.set_exception(error)
        return future


class _Never(Executor):
    """Accepts the job and never runs it, so the slot stays occupied."""

    def submit(self, fn, /, *args, **kwargs):
        return Future()


def _fake_review(*, write=True, findings=(), outcomes=(), raises=None, usage=None, cost=None):
    def _run(
        *,
        contract_type,
        contract_path,
        output_path,
        template_path=None,
        checklist_path=None,
        on_progress=None,
    ):
        if on_progress is not None:
            on_progress(ProgressEvent(stage="reading", state="started"))
            on_progress(ProgressEvent(stage="reading", state="done", detail="nda playbook applied"))
            on_progress(ProgressEvent(stage="analyzing", state="done", found=len(findings)))
        if raises is not None:
            raise raises
        # The real `_ensure_redlined_stem` rewrites the path it was handed, so
        # the fake does too - the report is the only place the true path lives.
        written = output_path.with_name(f"{output_path.stem}_redlined.docx")
        if write:
            written.write_bytes(b"PK\x03\x04 pretend redline")
        return ReviewReport(
            contract_type=contract_type,
            playbook=contract_type,
            contract_path=str(contract_path),
            output_docx_path=str(written),
            summary=build_summary(list(findings), list(outcomes), None),
            findings=list(findings),
            outcomes=list(outcomes),
            usage=usage or {},
            cost_usd=cost,
        )

    return _run


def _usage(**overrides) -> dict[str, ModelUsage]:
    base = {"input_tokens": 40_000, "output_tokens": 5_000, "total_tokens": 45_000}
    base.update(overrides)
    return {"gemini-2.5-flash": ModelUsage(**base)}


@pytest.fixture
def make_client(monkeypatch):
    def _make(*, password=None, username=None, review=None, executor=None):
        monkeypatch.setattr(
            web_app,
            "get_settings",
            lambda: Settings(gemini_api_key="test-key", web_password=password, web_username=username),
        )
        monkeypatch.setattr(web_jobs, "run_review", review or _fake_review())
        return TestClient(web_app.create_app(JobManager(executor=executor or _Inline())))

    return _make


def _post(client, *, contract_type="nda", contract=None, template=None, extra_files=None):
    files = {"contract": contract or ("agreement.docx", CONTRACT.read_bytes(), DOCX)}
    if template is not None:
        files["template"] = template
    if extra_files:
        files.update(extra_files)
    return client.post("/api/jobs", data={"contract_type": contract_type}, files=files)


# --- the happy path -------------------------------------------------------


def test_review_runs_and_the_file_can_be_downloaded(make_client):
    client = make_client(review=_fake_review(findings=[_finding()]))

    created = _post(client)
    assert created.status_code == 202
    job_id = created.json()["job_id"]

    status = client.get(f"/api/jobs/{job_id}").json()
    assert status["status"] == "done"
    assert status["download_available"] is True
    # Taken from report.output_docx_path, never from the path we passed in.
    assert status["download_name"] == "agreement_redlined.docx"
    assert status["contract_type"] == "nda"
    assert status["playbook"] == "nda"

    downloaded = client.get(f"/api/jobs/{job_id}/download")
    assert downloaded.status_code == 200
    assert downloaded.headers["content-type"] == DOCX
    assert "agreement_redlined.docx" in downloaded.headers["content-disposition"]


def test_status_reports_the_stages(make_client):
    client = make_client(review=_fake_review(findings=[_finding()]))
    job_id = _post(client).json()["job_id"]

    stages = client.get(f"/api/jobs/{job_id}").json()["stages"]
    assert [stage["name"] for stage in stages] == ["reading", "analyzing", "redlining", "finalizing"]
    reading = next(stage for stage in stages if stage["name"] == "reading")
    assert reading["state"] == "done"
    assert reading["detail"] == "nda playbook applied"


def test_report_is_served_as_json(make_client):
    client = make_client(review=_fake_review(findings=[_finding()]))
    job_id = _post(client).json()["job_id"]

    report = client.get(f"/api/jobs/{job_id}/report")
    assert report.status_code == 200
    assert report.json()["contract_type"] == "nda"


def test_contract_types_lists_the_shipped_prompts(make_client):
    client = make_client()

    listed = client.get("/api/contract-types").json()
    by_slug = {row["slug"]: row for row in listed}
    assert "nda" in by_slug
    assert by_slug["nda"]["label"] == "Non-disclosure agreement (NDA)"
    assert by_slug["nda"]["has_playbook"] is True
    assert by_slug["consultancy_agreement"]["label"] == "Consultancy agreement (General)"


@pytest.mark.parametrize("path", ["/", "/app.js", "/styles.css"])
def test_the_page_and_its_files_are_rechecked_on_every_load(make_client, path):
    """Without this a browser guesses how long its copy stays fresh from
    Last-Modified, and after a deploy it re-fetched index.html while running a
    day-old app.js for hours - the remembered-documents feature shipped and
    silently did nothing for the person who asked for it."""
    response = make_client().get(path)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"


def test_contract_types_are_listed_in_picker_order(make_client):
    listed = [row["slug"] for row in make_client().get("/api/contract-types").json()]

    assert listed[:2] == ["consultancy_agreement", "nda"]


def test_a_type_with_no_display_entry_is_still_listed_after_the_named_ones():
    """The display map orders the picker; it must never gate it. A new prompt
    file has to appear without anyone remembering to edit this map."""
    order = web_app.picker_order(["zeta_lease", "nda", "alpha_msa", "consultancy_agreement"])

    assert order == ["consultancy_agreement", "nda", "alpha_msa", "zeta_lease"]
    assert web_app.contract_type_label("alpha_msa") == "Alpha MSA"


def test_an_unmapped_jurisdiction_code_still_renders_as_itself():
    """A new type with a code nobody has spelled out yet must not lose its
    jurisdiction from the label - a bare code is worse than a name, but a
    missing one would present a state-specific review as a general one."""
    assert web_app.contract_type_label("consultancy_agreement_UK") == "Consultancy agreement (UK)"


# --- run accounting -------------------------------------------------------


def test_status_reports_time_tokens_and_cost(make_client):
    client = make_client(review=_fake_review(findings=[_finding()], usage=_usage(), cost=0.0308))
    job_id = _post(client).json()["job_id"]

    status = client.get(f"/api/jobs/{job_id}").json()
    assert status["duration_seconds"] is not None
    assert status["duration_seconds"] >= 0
    assert status["usage"]["total_tokens"] == 45_000
    assert status["usage"]["models"] == ["gemini-2.5-flash"]
    assert status["cost_usd"] == pytest.approx(0.0308)


def test_cost_is_null_rather_than_zero_when_no_rates_are_configured(make_client):
    """The page drops the cost tile entirely on null. Zero would render as
    "this run was free" instead of "nobody configured a price"."""
    client = make_client(review=_fake_review(findings=[_finding()], usage=_usage()))
    job_id = _post(client).json()["job_id"]

    status = client.get(f"/api/jobs/{job_id}").json()
    assert status["usage"]["total_tokens"] == 45_000
    assert status["cost_usd"] is None


def test_a_run_that_called_no_model_reports_no_usage_block(make_client):
    client = make_client(review=_fake_review(findings=[_finding()]))

    status = client.get(f"/api/jobs/{_post(client).json()['job_id']}").json()
    assert status["usage"] is None


def test_stages_carry_their_durations(make_client):
    client = make_client(review=_fake_review(findings=[_finding()]))
    job_id = _post(client).json()["job_id"]

    stages = {s["name"]: s for s in client.get(f"/api/jobs/{job_id}").json()["stages"]}
    # The fake opens and closes `reading`, so that one is timed; it never opens
    # `finalizing`, which must therefore stay None rather than report 0s.
    assert stages["reading"]["seconds"] is not None
    assert stages["finalizing"]["seconds"] is None


def test_the_trail_accounts_for_every_finding(make_client):
    findings = [
        _finding("Standard form", issue_type=IssueType.TEMPLATE_DEVIATION),
        _finding("Definitions", issue_type=IssueType.AMBIGUOUS_LANGUAGE),
        _finding("Term"),
    ]
    outcomes = [
        EditOutcome(clause_ref="Standard form", applied=False, detail="no template"),
        EditOutcome(clause_ref="Definitions", applied=False, detail="ambiguous"),
        EditOutcome(clause_ref="Term", applied=True, detail="applied"),
    ]
    client = make_client(review=_fake_review(findings=findings, outcomes=outcomes))
    job_id = _post(client).json()["job_id"]

    trail = {row["label"]: row["value"] for row in client.get(f"/api/jobs/{job_id}").json()["trail"]}
    assert trail["Findings returned by the analyst"] == "3"
    assert trail["Could not be anchored"] == "1"
    assert trail["Skipped, no template supplied"] == "1"
    assert trail["Re-anchoring pass"] == "not needed"


def test_the_trail_says_when_the_agent_tier_ran(make_client):
    """A second `redlining/started` is the only signal the web layer gets that
    the escalation tier ran, and it is the usual explanation for a slow run."""

    def _escalating(**kwargs):
        inner = _fake_review(findings=[_finding()])

        def _run(*, on_progress=None, **rest):
            if on_progress is not None:
                on_progress(ProgressEvent(stage="redlining", state="started", found=1))
                on_progress(
                    ProgressEvent(
                        stage="redlining", state="started", found=1, detail="re-anchoring 1 finding(s)"
                    )
                )
                on_progress(ProgressEvent(stage="redlining", state="done", found=1, placed=1))
            return inner(on_progress=None, **rest)

        return _run

    client = make_client(review=_escalating())
    job_id = _post(client).json()["job_id"]

    trail = {row["label"]: row["value"] for row in client.get(f"/api/jobs/{job_id}").json()["trail"]}
    assert trail["Re-anchoring pass"] == "ran"


# --- nothing to download --------------------------------------------------


def test_no_output_produced_is_not_offered_as_a_download(make_client):
    """`apply_findings` writes no file when nothing anchored, so a link that
    404s would be worse than saying there is nothing."""
    outcomes = [EditOutcome(clause_ref="Term", applied=False, detail="not found")]
    client = make_client(review=_fake_review(write=False, findings=[_finding()], outcomes=outcomes))
    job_id = _post(client).json()["job_id"]

    status = client.get(f"/api/jobs/{job_id}").json()
    assert status["download_available"] is False
    assert status["no_output_reason"] == "all_rejected"

    refused = client.get(f"/api/jobs/{job_id}/download")
    assert refused.status_code == 409
    assert refused.json()["code"] == "no_output_produced"


def test_a_clean_contract_reports_no_findings_rather_than_a_failure(make_client):
    client = make_client(review=_fake_review(write=False))
    job_id = _post(client).json()["job_id"]

    assert client.get(f"/api/jobs/{job_id}").json()["no_output_reason"] == "no_findings"


def test_a_failed_review_is_reported_not_swallowed(make_client):
    client = make_client(review=_fake_review(raises=RuntimeError("gemini said no")))
    job_id = _post(client).json()["job_id"]

    status = client.get(f"/api/jobs/{job_id}").json()
    assert status["status"] == "failed"
    assert "gemini said no" in status["error"]
    assert client.get(f"/api/jobs/{job_id}/download").status_code == 409


# --- not_placed is split by cause ----------------------------------------


def test_not_placed_separates_template_drops_from_anchor_failures(make_client):
    """Shown as one list, a template-less run would announce
    a pile of unplaced findings and read as broken. Only the anchor failures
    actually need a human."""
    findings = [
        _finding("Standard form", issue_type=IssueType.TEMPLATE_DEVIATION),
        _finding("Definitions", issue_type=IssueType.AMBIGUOUS_LANGUAGE),
    ]
    outcomes = [
        EditOutcome(clause_ref="Standard form", applied=False, detail="no template supplied"),
        EditOutcome(clause_ref="Definitions", applied=False, detail="ambiguous anchor"),
    ]
    client = make_client(review=_fake_review(findings=findings, outcomes=outcomes))

    job_id = _post(client).json()["job_id"]
    not_placed = client.get(f"/api/jobs/{job_id}").json()["not_placed"]

    assert [row["clause_ref"] for row in not_placed["no_template"]] == ["Standard form"]
    assert [row["clause_ref"] for row in not_placed["unanchored"]] == ["Definitions"]


def test_template_deviations_stay_in_not_placed_when_a_template_was_supplied(make_client):
    """With a template the claim is checkable, so an unapplied deviation is a
    genuine anchor failure and must not be filed under "needs a template"."""
    findings = [_finding("Standard form", issue_type=IssueType.TEMPLATE_DEVIATION)]
    outcomes = [EditOutcome(clause_ref="Standard form", applied=False, detail="ambiguous anchor")]
    client = make_client(review=_fake_review(findings=findings, outcomes=outcomes))

    job_id = _post(client, template=("template.docx", TEMPLATE.read_bytes(), DOCX)).json()["job_id"]
    not_placed = client.get(f"/api/jobs/{job_id}").json()["not_placed"]

    assert not_placed["no_template"] == []
    assert [row["clause_ref"] for row in not_placed["unanchored"]] == ["Standard form"]


# --- in_file: what landed, paired on identity rather than label ------------
#
# `clause_ref` is a label, not a key, and the pipeline's outcomes are not in
# findings order. These pin that a finding which did not land is never reported
# as in the Word file because it shares a label with one that did.


def _groups(client, **post):
    job_id = _post(client, **post).json()["job_id"]
    status = client.get(f"/api/jobs/{job_id}").json()
    quotes = lambda rows: [row["target_text"] for row in rows]  # noqa: E731
    return (
        quotes(status["in_file"]),
        quotes(status["not_placed"]["unanchored"]),
        quotes(status["not_placed"]["no_template"]),
        status,
    )


def test_shared_label_one_landed_one_did_not(make_client):
    """The review's own example: two findings share "Term (Section 4)", one is
    applied and one could not be anchored. Each must land in its own group."""
    findings = [
        _finding("Term (Section 4)", target_text="landed words"),
        _finding("Term (Section 4)", target_text="missing words"),
    ]
    outcomes = [
        EditOutcome(clause_ref="Term (Section 4)", applied=True, detail="ok", target_text="landed words"),
        EditOutcome(clause_ref="Term (Section 4)", applied=False, detail="x", target_text="missing words"),
    ]
    client = make_client(review=_fake_review(findings=findings, outcomes=outcomes))

    in_file, unanchored, _, status = _groups(client)

    assert in_file == ["landed words"]
    assert unanchored == ["missing words"]
    # The list agrees with the server's own count of what landed.
    assert len(status["in_file"]) == sum(o.applied for o in outcomes)


def test_shared_label_survives_the_pipelines_outcome_order(make_client):
    """`run_review` puts drops before redline results, so outcome order can run
    opposite to findings order. Pairing by position would swap these two: the
    landed finding filed as set aside, the set-aside one claimed as in the file."""
    findings = [
        _finding("Scope", target_text="landed words"),
        _finding("Scope", target_text="deviating words", issue_type=IssueType.TEMPLATE_DEVIATION),
    ]
    outcomes = [  # the order run_review actually produces: template drops first
        EditOutcome(clause_ref="Scope", applied=False, detail="no template", target_text="deviating words"),
        EditOutcome(clause_ref="Scope", applied=True, detail="ok", target_text="landed words"),
    ]
    client = make_client(review=_fake_review(findings=findings, outcomes=outcomes))

    in_file, unanchored, no_template, _ = _groups(client)

    assert in_file == ["landed words"]
    assert no_template == ["deviating words"]
    assert unanchored == []


def test_the_snapshot_says_which_optional_documents_came_with_the_review(make_client):
    """The sidebar lists them as added or "Not added"; after a reload the page
    has only the snapshot to go on."""
    client = make_client()
    doc = ("notes.docx", CONTRACT.read_bytes(), DOCX)

    bare = client.get(f"/api/jobs/{_post(client).json()['job_id']}").json()
    assert (bare["template_supplied"], bare["checklist_supplied"]) == (False, False)

    job_id = _post(client, extra_files={"checklist": doc}).json()["job_id"]
    with_notes = client.get(f"/api/jobs/{job_id}").json()
    assert (with_notes["template_supplied"], with_notes["checklist_supplied"]) == (False, True)


def test_in_file_carries_what_the_page_shows(make_client):
    """The page renders the cards from this list alone, so it must carry the
    proposed wording as well as the quote."""
    findings = [_finding(target_text="landed words", proposed_text="better words")]
    outcomes = [EditOutcome(clause_ref="Term", applied=True, detail="ok", target_text="landed words")]
    client = make_client(review=_fake_review(findings=findings, outcomes=outcomes))

    _, _, _, status = _groups(client)

    assert status["in_file"][0]["proposed_text"] == "better words"
    assert status["in_file"][0]["rationale"]  # "Why it matters" on the page
    assert status["in_file"][0]["severity"] == "high"


# --- rejections -----------------------------------------------------------


def test_unknown_job_id_is_a_404(make_client):
    client = make_client()
    missing = client.get("/api/jobs/deadbeef")
    assert missing.status_code == 404
    assert missing.json()["code"] == "job_not_found"


def test_unknown_contract_type_is_refused(make_client):
    client = make_client()
    refused = _post(client, contract_type="not_a_type")
    assert refused.status_code == 400
    assert refused.json()["code"] == "unknown_contract_type"


def test_a_traversing_contract_type_is_refused(make_client):
    """The slug reaches a filesystem path; '../generate_redline' would load the
    redliner's own system prompt into the analyst."""
    client = make_client()
    refused = _post(client, contract_type="../generate_redline")
    assert refused.status_code == 400
    assert refused.json()["code"] == "unknown_contract_type"


def test_a_non_docx_upload_is_refused(make_client):
    client = make_client()
    refused = _post(client, contract=("scan.pdf", b"%PDF-1.7", "application/pdf"))
    assert refused.status_code == 400
    assert refused.json() == {
        "code": "bad_upload",
        "message": "scan.pdf is not a .docx - Word files only.",
        "file": "contract",
    }


def test_a_docx_with_no_text_is_refused_at_upload(make_client, monkeypatch):
    """The whole reason this check exists: otherwise run_review silently treats
    it as absent and the reviewer is told they supplied nothing."""
    monkeypatch.setattr(web_app, "save_docx", _raise_no_text)
    client = make_client()

    refused = _post(client)
    assert refused.status_code == 400
    assert refused.json()["code"] == "no_text"


def test_an_oversized_upload_is_refused(make_client, monkeypatch):
    monkeypatch.setattr(web_app, "MAX_UPLOAD_BYTES", 128)
    client = make_client()

    refused = _post(client)
    assert refused.status_code == 413
    assert refused.json()["code"] == "too_large"


def test_a_rejected_upload_frees_the_slot(make_client):
    """A reserved slot that is never started would wedge the server on one bad
    file until a restart."""
    client = make_client()
    assert _post(client, contract=("scan.pdf", b"%PDF-1.7", "application/pdf")).status_code == 400
    assert _post(client).status_code == 202


def test_a_second_review_while_one_runs_is_refused(make_client):
    client = make_client(executor=_Never())

    first = _post(client)
    assert first.status_code == 202
    second = _post(client)
    assert second.status_code == 409
    assert second.json()["code"] == "busy"
    assert second.json()["running_job_id"] == first.json()["job_id"]


def test_discarding_a_job_forgets_it(make_client):
    client = make_client()
    job_id = _post(client).json()["job_id"]

    assert client.delete(f"/api/jobs/{job_id}").status_code == 204
    assert client.get(f"/api/jobs/{job_id}").status_code == 404


# --- auth -----------------------------------------------------------------


FLY = {"fly-client-ip": "203.0.113.7", "fly-region": "syd"}


def _sign_in(client, password="hunter2", next_="/", username="clerk"):
    return client.post(
        "/login", data={"username": username, "password": password, "next": next_}, follow_redirects=False
    )


def test_a_configured_username_must_match(make_client):
    client = make_client(password="hunter2", username="aram")

    assert "failed=1" in _sign_in(client, username="someone").headers["location"]
    assert "failed=1" in _sign_in(client, username="aram", password="wrong").headers["location"]
    assert client.get("/api/contract-types", auth=("someone", "hunter2")).status_code == 401
    assert client.get("/api/contract-types", auth=("aram", "hunter2")).status_code == 200
    assert _sign_in(client, username="aram").headers["location"] == "/"


def test_with_no_username_configured_any_name_is_accepted(make_client):
    client = make_client(password="hunter2")

    assert _sign_in(client, username="anyone").headers["location"] == "/"


def test_the_sign_in_page_asks_for_a_username(make_client):
    page = make_client(password="hunter2").get("/login").text

    assert 'name="username"' in page and 'autocomplete="username"' in page
    assert 'class="sr-only"' not in page  # a real field now, not a hidden one


def test_changing_the_username_signs_everyone_out(make_client, monkeypatch):
    client = make_client(password="hunter2", username="aram")
    _sign_in(client, username="aram")
    assert client.get("/api/contract-types").status_code == 200

    renamed = Settings(gemini_api_key="test-key", web_password="hunter2", web_username="earn")
    monkeypatch.setattr(web_app, "get_settings", lambda: renamed)
    assert client.get("/api/contract-types").status_code == 401


def test_the_api_answers_401_without_asking_the_browser_for_a_password(make_client):
    """No `WWW-Authenticate`: that header is what draws the browser's own
    unstyleable prompt, which the sign-in page replaces."""
    client = make_client(password="hunter2")

    refused = client.get("/api/contract-types")
    assert refused.status_code == 401
    assert refused.json()["code"] == "signed_out"
    assert "www-authenticate" not in refused.headers


def test_a_page_is_sent_to_sign_in_and_remembers_where_it_was(make_client):
    client = make_client(password="hunter2")

    sent = client.get("/?x=1", follow_redirects=False)
    assert sent.status_code == 303
    assert sent.headers["location"] == "/login?next=%2F%3Fx%3D1"


def test_the_sign_in_page_is_open_and_carries_the_return_path(make_client):
    client = make_client(password="hunter2")

    page = client.get("/login", params={"next": "/#job=abc"})
    assert page.status_code == 200
    assert 'value="/#job=abc"' in page.text
    assert 'role="alert" hidden>' in page.text  # no error on a first visit
    assert client.get("/styles.css").status_code == 200
    assert client.get("/app.js", follow_redirects=False).status_code == 303


def test_the_right_password_sets_a_session_that_opens_everything(make_client):
    client = make_client(password="hunter2")

    signed_in = _sign_in(client, next_="/#job=abc")
    assert signed_in.status_code == 303
    assert signed_in.headers["location"] == "/#job=abc"
    cookie = signed_in.headers["set-cookie"]
    assert "HttpOnly" in cookie and "samesite=lax" in cookie.lower()
    assert client.get("/api/contract-types").status_code == 200


def test_the_wrong_password_goes_back_to_the_page_with_an_error(make_client):
    client = make_client(password="hunter2")

    refused = _sign_in(client, password="hunter3", next_="/#job=abc")
    assert refused.status_code == 303
    assert refused.headers["location"] == "/login?failed=1&next=%2F%23job%3Dabc"
    assert "set-cookie" not in refused.headers
    page = client.get(refused.headers["location"])
    assert 'role="alert">' in page.text and 'value="/#job=abc"' in page.text
    assert client.get("/api/contract-types").status_code == 401


@pytest.mark.parametrize("target", ["//evil.example/", "https://evil.example/", "/\\evil.example", ""])
def test_sign_in_only_ever_returns_to_this_site(make_client, target):
    client = make_client(password="hunter2")

    assert _sign_in(client, next_=target).headers["location"] == "/"


def test_a_forged_or_expired_session_is_refused(make_client, monkeypatch):
    client = make_client(password="hunter2")
    settings = web_app.get_settings()

    client.cookies.set(web_app.SESSION_COOKIE, "9999999999.forged")
    assert client.get("/api/contract-types").status_code == 401

    stale = web_app.issue_session(settings, now=time.time() - web_app.SESSION_SECONDS - 1)
    client.cookies.set(web_app.SESSION_COOKIE, stale)
    assert client.get("/api/contract-types").status_code == 401


def test_changing_the_password_signs_everyone_out(make_client, monkeypatch):
    client = make_client(password="hunter2")
    _sign_in(client)
    assert client.get("/api/contract-types").status_code == 200

    rotated = Settings(gemini_api_key="test-key", web_password="new")
    monkeypatch.setattr(web_app, "get_settings", lambda: rotated)
    assert client.get("/api/contract-types").status_code == 401


def test_basic_auth_still_works_for_scripts(make_client):
    client = make_client(password="hunter2")

    assert client.get("/api/contract-types", auth=("clerk", "hunter2")).status_code == 200
    assert client.get("/api/contract-types", auth=("clerk", "hunter3")).status_code == 401


def test_with_no_password_set_sign_in_steps_aside(make_client):
    client = make_client(password=None)

    assert client.get("/login", params={"next": "/x"}, follow_redirects=False).headers["location"] == "/x"
    assert client.get("/api/contract-types").status_code == 200


def test_a_wrong_password_is_logged_apart_from_the_page_being_shown(make_client, caplog):
    client = make_client(password="hunter2")

    with caplog.at_level(logging.INFO, logger="uvicorn.error.visitors"):
        client.get("/login", headers=FLY)
        client.post("/login", data={"password": "hunter3"}, headers=FLY, follow_redirects=False)

    shown, wrong = caplog.records
    assert shown.levelno == logging.INFO and "sign-in page shown" in shown.getMessage()
    assert wrong.levelno == logging.WARNING and "wrong username or password" in wrong.getMessage()
    assert "203.0.113.7 via syd" in wrong.getMessage()
    assert "hunter3" not in caplog.text


def test_signing_in_is_logged_with_where_it_came_from(make_client, caplog):
    client = make_client(password="hunter2")

    with caplog.at_level(logging.INFO, logger="uvicorn.error.visitors"):
        client.post("/login", data={"password": "hunter2"}, headers=FLY)

    assert "signed in: 203.0.113.7 via syd" in caplog.text
    assert "page opened by 203.0.113.7 via syd" in caplog.text


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _throttled_client(make_client, clock):
    client = make_client(password="hunter2")
    client.app.state.sign_ins = web_app.SignInThrottle(limit=3, window=60, clock=clock)
    return client


def test_too_many_wrong_passwords_lock_the_form_out_even_for_the_right_one(make_client):
    clock = _Clock()
    client = _throttled_client(make_client, clock)

    for _ in range(3):
        assert "failed=1" in _sign_in(client, password="wrong").headers["location"]
    locked = _sign_in(client)  # the right password, refused while locked out
    assert "locked=1" in locked.headers["location"]
    assert "set-cookie" not in locked.headers
    page = client.get(locked.headers["location"])
    assert 'id="signin-locked" class="problem" role="alert">' in page.text

    clock.now += 61
    assert _sign_in(client).headers["location"] == "/"


def test_basic_guesses_count_against_the_same_limit(make_client):
    """Otherwise the form's limit is one Authorization header away from useless."""
    clock = _Clock()
    client = _throttled_client(make_client, clock)

    for _ in range(3):
        assert client.get("/api/contract-types", auth=("clerk", "wrong")).status_code == 401
    assert client.get("/api/contract-types", auth=("clerk", "hunter2")).status_code == 429
    assert "locked=1" in _sign_in(client).headers["location"]


def test_the_limit_is_per_address(make_client):
    clock = _Clock()
    client = _throttled_client(make_client, clock)
    for _ in range(3):
        _sign_in(client, password="wrong")

    elsewhere = client.post(
        "/login",
        data={"password": "hunter2", "next": "/"},
        headers={"fly-client-ip": "198.51.100.9"},
        follow_redirects=False,
    )
    assert elsewhere.headers["location"] == "/"


def test_a_right_password_clears_earlier_misses(make_client):
    clock = _Clock()
    client = _throttled_client(make_client, clock)

    _sign_in(client, password="wrong")
    _sign_in(client, password="wrong")
    _sign_in(client)
    client.cookies.clear()
    _sign_in(client, password="wrong")
    _sign_in(client, password="wrong")
    assert _sign_in(client).headers["location"] == "/"


def test_signing_out_ends_the_session(make_client):
    client = make_client(password="hunter2")
    _sign_in(client)
    assert client.get("/api/contract-types").status_code == 200

    out = client.post("/logout", follow_redirects=False)
    assert out.status_code == 303 and out.headers["location"] == "/login"
    assert client.get("/api/contract-types").status_code == 401


def test_signing_out_works_on_a_lapsed_session_too(make_client):
    client = make_client(password="hunter2")

    assert client.post("/logout", follow_redirects=False).headers["location"] == "/login"


def test_the_session_check_is_behind_the_password(make_client):
    """The page asks it before following a download link, so it must fail
    exactly when the download would."""
    client = make_client(password="hunter2")
    assert client.get("/api/session").status_code == 401
    _sign_in(client)
    assert client.get("/api/session").json() == {"password_required": True}

    assert make_client(password=None).get("/api/session").json() == {"password_required": False}


def test_health_stays_open_for_platform_checks(make_client):
    client = make_client(password="hunter2")

    assert client.get("/api/health").status_code == 200


def _raise_no_text(*, field, filename, chunks, dest_dir):
    from contract_review.web.uploads import UploadRejected

    raise UploadRejected("no_text", field, f"{filename} contains no readable text.")


# --- the running stage's clock ---------------------------------------------
#
# The long stage is one model call: `run_review` emits `analyzing/started` and
# then nothing until `analyzing/done`, minutes later. Elapsed time is therefore
# the only true thing the page can show while it works, so the snapshot has to
# report it *before* the stage finishes - which is the opposite of how a
# duration normally behaves.


def _reserved(manager: JobManager, tmp_path: Path):
    job = manager.reserve("nda")
    return job, manager._progress(job)


def test_a_running_stage_reports_elapsed_seconds_before_it_finishes(tmp_path):
    manager = JobManager(executor=_Inline())
    job, record = _reserved(manager, tmp_path)

    record(ProgressEvent(stage="analyzing", state="started"))
    stages = {row["name"]: row for row in manager.snapshot(job)["stages"]}

    assert stages["analyzing"]["state"] == "running"
    assert stages["analyzing"]["seconds"] is not None
    assert stages["analyzing"]["seconds"] >= 0


def test_a_pending_stage_reports_no_seconds(tmp_path):
    """Only the stage actually running gets a clock. A pending stage showing
    `0s` would read as one that had started and stalled."""
    manager = JobManager(executor=_Inline())
    job, record = _reserved(manager, tmp_path)

    record(ProgressEvent(stage="analyzing", state="started"))
    stages = {row["name"]: row for row in manager.snapshot(job)["stages"]}

    assert stages["reading"]["seconds"] is None
    assert stages["redlining"]["seconds"] is None


def test_a_finished_stage_keeps_its_final_duration(tmp_path):
    """Once done, the number must stop moving - it is a measurement, not a clock."""
    manager = JobManager(executor=_Inline())
    job, record = _reserved(manager, tmp_path)

    record(ProgressEvent(stage="reading", state="started"))
    record(ProgressEvent(stage="reading", state="done"))
    first = manager.snapshot(job)["stages"][0]["seconds"]
    second = manager.snapshot(job)["stages"][0]["seconds"]

    assert first is not None
    assert first == second


def test_the_escalation_tier_keeps_counting_inside_the_stage_it_reopened(tmp_path):
    """A second `redlining/started` is the agent tier opening. It must not reset
    the clock: the stage's elapsed time covers the whole of it, escalation
    included, which is the same rule `stage_seconds` follows when it lands."""
    manager = JobManager(executor=_Inline())
    job, record = _reserved(manager, tmp_path)

    record(ProgressEvent(stage="redlining", state="started"))
    before = manager.snapshot(job)["stages"][2]["seconds"]
    record(ProgressEvent(stage="redlining", state="started", detail="re-anchoring 2 findings"))
    after = manager.snapshot(job)["stages"][2]["seconds"]

    assert before is not None and after is not None
    assert after >= before


# --- deletion on a timer ---------------------------------------------------
#
# `reserve` sweeps, but only when someone starts a review, so on its own an
# upload outlives its retention window for as long as the site sits unused.
# Always-on made that real - a stopped machine used to wipe the disk - and the
# upload page now promises these documents get deleted. These tests start no
# review after the one under test, so any deletion they see is the timer's.


def _lifespan_client(monkeypatch, manager, *, review=None):
    monkeypatch.setattr(
        web_app, "get_settings", lambda: Settings(gemini_api_key="test-key", web_password=None)
    )
    monkeypatch.setattr(web_app, "SWEEP_EVERY", 0.01)
    monkeypatch.setattr(web_jobs, "run_review", review or _fake_review())
    # `with` is what runs the lifespan, and so the sweeper. The fixture above
    # deliberately does not, which keeps the timer out of every other test.
    return TestClient(web_app.create_app(manager))


def _wait_for(condition, timeout=3.0):
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


def test_a_finished_review_is_deleted_without_another_review_starting(monkeypatch):
    """The actual promise on the upload page, end to end: the files go, and
    nothing but the timer was in a position to remove them."""
    monkeypatch.setattr(web_jobs, "RETAIN_AFTER_FINISH", 0.0)
    seen: list[Path] = []
    inner = _fake_review()

    # Recorded from inside the review rather than looked up afterwards: with
    # retention at zero the timer can delete the job before the POST returns,
    # and a lookup would race the very thing under test.
    def recording(**kwargs):
        seen.append(kwargs["contract_path"].parent)
        assert kwargs["contract_path"].exists()
        return inner(**kwargs)

    with _lifespan_client(monkeypatch, JobManager(executor=_Inline()), review=recording) as client:
        job_id = _post(client).json()["job_id"]

        assert seen, "the review never ran"
        assert _wait_for(lambda: not seen[0].exists()), "upload still on disk"
        assert client.get(f"/api/jobs/{job_id}").status_code == 404


def test_a_failed_sweep_does_not_stop_the_next_one(monkeypatch):
    """A single disk error must not end the loop: it is the only thing between
    an upload and the disk indefinitely, so it has to outlive its own failures."""
    calls = []

    class Flaky(JobManager):
        def sweep(self):
            calls.append(1)
            if len(calls) == 1:
                raise OSError("disk full")
            super().sweep()

    with _lifespan_client(monkeypatch, Flaky(executor=_Inline())):
        assert _wait_for(lambda: len(calls) >= 3)


def test_a_running_review_is_never_swept(monkeypatch):
    """Deleting uploads out from under a review in progress would fail it
    minutes in. `sweep` skips unfinished jobs; this pins that against the
    timer, which now fires while reviews run."""
    monkeypatch.setattr(web_jobs, "RETAIN_AFTER_FINISH", 0.0)
    manager = JobManager(executor=_Never())

    with _lifespan_client(monkeypatch, manager) as client:
        job_id = _post(client).json()["job_id"]
        workdir = manager.get(job_id).workdir
        sweeps = []
        original = manager.sweep
        manager.sweep = lambda: (sweeps.append(1), original())[1]

        assert _wait_for(lambda: len(sweeps) >= 3)
        assert workdir.exists()
        assert client.get(f"/api/jobs/{job_id}").status_code == 200

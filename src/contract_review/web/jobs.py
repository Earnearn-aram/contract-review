"""In-process registry for review runs.

One review at a time, held in a dict, executed on a worker thread. There is no
database and no queue: a review is worthless if the browser that asked for it
has gone, so surviving a restart buys nothing, and a second concurrent run on a
shared-cpu machine would only make both slower. A restart loses every job, which
the API reports as `job_not_found` rather than hiding.
"""

import logging
import shutil
import tempfile
import threading
import time
import uuid
from collections import defaultdict, deque
from collections.abc import Callable
from concurrent.futures import Executor, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from contract_review.pipeline.progress import ProgressEvent
from contract_review.pipeline.review import run_review
from contract_review.schemas import ClauseFinding, EditOutcome, IssueType, ReviewReport

logger = logging.getLogger(__name__)

STAGES: tuple[tuple[str, str], ...] = (
    ("reading", "Reading documents"),
    ("analyzing", "Reviewing the contract"),
    ("redlining", "Applying tracked changes"),
    ("finalizing", "Writing the redlined file"),
)

RETAIN_AFTER_FINISH = 15 * 60.0
RETAIN_AFTER_DOWNLOAD = 60.0
MAX_JOBS = 20


class Busy(Exception):
    """A review is already running. One machine, one review."""

    def __init__(self, running_job_id: str) -> None:
        super().__init__("a review is already running")
        self.running_job_id = running_job_id


@dataclass
class Job:
    id: str
    contract_type: str
    workdir: Path
    contract_name: str = ""
    template_supplied: bool = False
    checklist_supplied: bool = False
    status: str = "queued"
    stage_states: dict[str, str] = field(default_factory=dict)
    stage_details: dict[str, str] = field(default_factory=dict)
    stage_started: dict[str, float] = field(default_factory=dict)
    stage_seconds: dict[str, float] = field(default_factory=dict)
    escalated: bool = False
    started_at: float | None = None
    found: int | None = None
    placed: int | None = None
    report: ReviewReport | None = None
    output_path: Path | None = None
    no_output_reason: str | None = None
    not_placed: dict[str, list[dict]] = field(default_factory=dict)
    in_file: list[dict] = field(default_factory=list)
    error: str | None = None
    finished_at: float | None = None
    downloaded_at: float | None = None

    def __post_init__(self) -> None:
        self.stage_states = {name: "pending" for name, _ in STAGES}


def _entry(finding: ClauseFinding, outcome: EditOutcome) -> dict:
    return {
        "clause_ref": finding.clause_ref,
        "severity": finding.severity.value,
        "issue_type": finding.issue_type.value,
        "issue": finding.issue,
        "target_text": finding.target_text,
        "proposed_text": finding.proposed_text,
        # What lands in the Word comment, so the page's "Why it matters" is the
        # same text the reviewer will meet in Word - repair notes included.
        "rationale": finding.rationale,
        "detail": outcome.detail,
    }


def partition_findings(report: ReviewReport, *, template_supplied: bool) -> dict[str, list[dict]]:
    """Sort every finding by where it ended up: in the Word file, or not, and why.

    Three groups. `in_file` is what landed. The other two are both unapplied but
    for very different reasons, and showing them as one list is what makes a good
    review look broken: a finding that could not be anchored needs a human to
    place it, while a `template_deviation` dropped because no template was
    supplied needs nothing - it is the documented consequence of an optional
    input, and for a review run without a template, the common case.

    Built in one pass so the page never reconciles anything itself. Paired on
    (clause_ref, target_text), which every producer stamps on its outcome - not on
    clause_ref alone, and not by position. A label is not unique, and the outcomes
    list is not in findings order (template drops, then grounding drops, then
    refusals, then the redline's own), so two findings sharing a label and ending
    up in different places would otherwise swap: the one that failed shown as in
    the file, the one that landed listed for a human to place. An outcome without
    the stamp - a report from before it existed - falls back to its label, in
    order, which is no worse than before.

    Not fully closed: two findings with the same label *and* the same quote still
    pair in order, and outcomes arrive grouped by stage. If a `template_deviation`
    dropped for want of a template shares its anchor with a finding that landed,
    and comes second in findings order, the two can swap places on the page. Rare
    enough to leave; closing it would mean stamping more of the finding.

    Matched on `issue_type` and the job's own record of what was uploaded, never
    on the outcome's `detail`: that string is a log message, free to be reworded.
    """
    by_identity: dict[tuple[str, str], deque[EditOutcome]] = defaultdict(deque)
    by_label: dict[str, deque[EditOutcome]] = defaultdict(deque)
    for outcome in report.outcomes:
        if outcome.target_text is None:
            by_label[outcome.clause_ref].append(outcome)
        else:
            by_identity[(outcome.clause_ref, outcome.target_text)].append(outcome)

    groups: dict[str, list[dict]] = {"in_file": [], "unanchored": [], "no_template": []}
    for finding in report.findings:
        queue = by_identity.get((finding.clause_ref, finding.target_text)) or by_label.get(finding.clause_ref)
        if not queue:
            continue
        outcome = queue.popleft()
        if outcome.applied:
            groups["in_file"].append(_entry(finding, outcome))
        elif not template_supplied and finding.issue_type is IssueType.TEMPLATE_DEVIATION:
            groups["no_template"].append(_entry(finding, outcome))
        else:
            groups["unanchored"].append(_entry(finding, outcome))
    return groups


def _usage_totals(job: "Job") -> dict | None:
    """Token totals across every model a run touched, or None if none did.

    None rather than zeros: a stubbed or failed run measured nothing, which is
    not the same claim as "this run used no tokens".
    """
    if job.report is None or not job.report.usage:
        return None
    models = job.report.usage.values()
    reasoning = [m.reasoning_tokens for m in models if m.reasoning_tokens is not None]
    return {
        "models": sorted(job.report.usage),
        "input_tokens": sum(m.input_tokens for m in models),
        "output_tokens": sum(m.output_tokens for m in models),
        "total_tokens": sum(m.total_tokens for m in models),
        "reasoning_tokens": sum(reasoning) if reasoning else None,
    }


def _stage_seconds(job: "Job", name: str, now: float) -> float | None:
    """How long this stage has taken - counting up while it is still running.

    A finished stage reports its final duration. A running one reports elapsed
    so far, because the long stage is a single model call: the pipeline gets no
    signal out of it between `started` and `done`, so elapsed time is the only
    honest thing to show while it works. Anything proportional would be invented.

    Counting from `stage_started` rather than from the client's own clock keeps
    it correct across a page reload, and keeps the escalation tier inside the
    stage it belongs to: a second `redlining/started` deliberately does not reset
    that timestamp.
    """
    done = job.stage_seconds.get(name)
    if done is not None:
        return done
    if job.stage_states.get(name) != "running":
        return None
    opened = job.stage_started.get(name)
    return None if opened is None else now - opened


def _trail(job: "Job") -> list[dict]:
    """What the run actually did, as label/value rows.

    An audit trail rather than a narrative: counts a reader can reconcile
    against the report JSON, including the two ways a finding leaves the
    redline stream, which the headline numbers otherwise hide.
    """
    if job.report is None:
        return []
    groups = job.not_placed or {}
    rows = [
        {"label": "Findings returned by the analyst", "value": str(len(job.report.findings))},
        {"label": "Placed in the document", "value": str(job.placed or 0)},
    ]
    unanchored = len(groups.get("unanchored", []))
    if unanchored:
        rows.append({"label": "Could not be anchored", "value": str(unanchored)})
    skipped = len(groups.get("no_template", []))
    if skipped:
        rows.append({"label": "Skipped, no template supplied", "value": str(skipped)})
    rows.append({"label": "Playbook", "value": job.report.playbook or "none shipped"})
    rows.append({"label": "Re-anchoring pass", "value": "ran" if job.escalated else "not needed"})
    return rows


class JobManager:
    """Holds the one running review and the recent finished ones.

    `executor` is injectable so tests can run a review inline instead of racing
    a worker thread; nothing else needs it.
    """

    def __init__(self, *, executor: Executor | None = None) -> None:
        self._executor = executor or ThreadPoolExecutor(max_workers=1, thread_name_prefix="review")
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._active: str | None = None
        self._root = Path(tempfile.mkdtemp(prefix="contract-review-"))

    # -- lifecycle ---------------------------------------------------------

    def reserve(self, contract_type: str) -> Job:
        """Claim the single review slot and hand back a directory to upload into.

        Split from `start` so a caller is refused *before* it spends time saving
        and parsing three documents it would only have to throw away.
        """
        self.sweep()
        with self._lock:
            if self._active is not None:
                raise Busy(self._active)
            job_id = uuid.uuid4().hex[:12]
            workdir = self._root / job_id
            workdir.mkdir(parents=True)
            job = Job(id=job_id, contract_type=contract_type, workdir=workdir)
            self._jobs[job_id] = job
            self._active = job_id
            return job

    def abandon(self, job: Job) -> None:
        """Release a reserved slot whose uploads never made it past validation."""
        with self._lock:
            self._active = None if self._active == job.id else self._active
            self._jobs.pop(job.id, None)
        shutil.rmtree(job.workdir, ignore_errors=True)

    def start(
        self,
        job: Job,
        *,
        contract_path: Path,
        contract_name: str,
        output_path: Path,
        template_path: Path | None,
        checklist_path: Path | None,
    ) -> None:
        job.contract_name = contract_name
        job.template_supplied = template_path is not None
        job.checklist_supplied = checklist_path is not None
        self._executor.submit(
            self._run,
            job,
            contract_path=contract_path,
            output_path=output_path,
            template_path=template_path,
            checklist_path=checklist_path,
        )

    def _run(
        self,
        job: Job,
        *,
        contract_path: Path,
        output_path: Path,
        template_path: Path | None,
        checklist_path: Path | None,
    ) -> None:
        with self._lock:
            job.status = "running"
            job.started_at = time.monotonic()
        try:
            report = run_review(
                contract_type=job.contract_type,
                contract_path=contract_path,
                output_path=output_path,
                template_path=template_path,
                checklist_path=checklist_path,
                on_progress=self._progress(job),
            )
        except Exception as error:
            logger.exception("review failed for job %s", job.id)
            with self._lock:
                job.status = "failed"
                job.error = str(error) or error.__class__.__name__
                job.finished_at = time.monotonic()
                self._active = None
            return

        # `_ensure_redlined_stem` rewrites the path it was given, so the real one
        # is only in the report. And `apply_findings` writes no file at all when
        # nothing anchored or there was nothing to change, so its existence is
        # the only honest test of whether there is something to download -
        # `summary.edits_applied` counts comments too.
        written = Path(report.output_docx_path)
        with self._lock:
            job.report = report
            groups = partition_findings(report, template_supplied=job.template_supplied)
            job.in_file = groups.pop("in_file")
            job.not_placed = groups
            if written.exists():
                job.output_path = written
            else:
                job.no_output_reason = "no_findings" if not report.findings else "all_rejected"
            job.status = "done"
            job.finished_at = time.monotonic()
            self._active = None

    def _progress(self, job: Job) -> Callable[[ProgressEvent], None]:
        def _record(event: ProgressEvent) -> None:
            now = time.monotonic()
            with self._lock:
                job.stage_states[event.stage] = "running" if event.state == "started" else "done"
                if event.state == "started":
                    # The escalation tier re-opens `redlining` with a detail, so a
                    # second start is how the web layer learns the agent ran at
                    # all. Keep the original start time: the stage's duration is
                    # the whole of it, agent tier included.
                    if event.stage in job.stage_started:
                        job.escalated = True
                    else:
                        job.stage_started[event.stage] = now
                else:
                    opened = job.stage_started.get(event.stage)
                    if opened is not None:
                        job.stage_seconds[event.stage] = now - opened
                if event.detail:
                    job.stage_details[event.stage] = event.detail
                if event.found is not None:
                    job.found = event.found
                if event.placed is not None:
                    job.placed = event.placed

        return _record

    # -- reads -------------------------------------------------------------

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def snapshot(self, job: Job) -> dict:
        """A consistent view of a job being mutated by the worker thread."""
        with self._lock:
            now = time.monotonic()
            return {
                "job_id": job.id,
                "status": job.status,
                "contract_type": job.contract_type,
                "contract_name": job.contract_name,
                "template_supplied": job.template_supplied,
                "checklist_supplied": job.checklist_supplied,
                "stages": [
                    {
                        "name": name,
                        "label": label,
                        "state": job.stage_states[name],
                        "detail": job.stage_details.get(name, ""),
                        "seconds": _stage_seconds(job, name, now),
                    }
                    for name, label in STAGES
                ],
                "found": job.found,
                "placed": job.placed,
                "duration_seconds": (
                    job.finished_at - job.started_at
                    if job.started_at is not None and job.finished_at is not None
                    else None
                ),
                "usage": _usage_totals(job),
                "cost_usd": job.report.cost_usd if job.report else None,
                "trail": _trail(job),
                "playbook": job.report.playbook if job.report else None,
                "download_available": job.output_path is not None,
                "download_name": job.output_path.name if job.output_path else None,
                "no_output_reason": job.no_output_reason,
                "not_placed": job.not_placed or {"unanchored": [], "no_template": []},
                # The findings that landed, paired server-side, so the page shows
                # what is in the Word file without reconciling anything itself.
                "in_file": job.in_file,
                "error": job.error,
            }

    def mark_downloaded(self, job: Job) -> None:
        with self._lock:
            job.downloaded_at = time.monotonic()

    # -- cleanup -----------------------------------------------------------

    def delete(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.pop(job_id, None)
            if job is None:
                return False
            if self._active == job_id:
                self._active = None
        shutil.rmtree(job.workdir, ignore_errors=True)
        return True

    def sweep(self) -> None:
        """Drop finished jobs whose files have outlived their usefulness.

        Uploaded contracts are somebody's confidential documents, so they do not
        sit on the disk until the machine happens to stop.
        """
        now = time.monotonic()
        with self._lock:
            stale: set[str] = set()
            for job in self._jobs.values():
                if job.id == self._active or job.finished_at is None:
                    continue
                downloaded = job.downloaded_at is not None and now - job.downloaded_at > RETAIN_AFTER_DOWNLOAD
                if downloaded or now - job.finished_at > RETAIN_AFTER_FINISH:
                    stale.add(job.id)

            keep = [job for job in self._jobs.values() if job.finished_at is not None and job.id not in stale]
            if len(keep) > MAX_JOBS:
                keep.sort(key=lambda job: job.finished_at or 0.0)
                stale.update(job.id for job in keep[: len(keep) - MAX_JOBS])

            expired = [self._jobs.pop(job_id) for job_id in stale]
        for job in expired:
            shutil.rmtree(job.workdir, ignore_errors=True)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
        shutil.rmtree(self._root, ignore_errors=True)

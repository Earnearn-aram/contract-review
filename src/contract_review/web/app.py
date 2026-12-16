"""HTTP layer over `pipeline.review.run_review`.

Upload three documents, watch the run, download the redlined file. Deliberately
thin: no accounts, no history, no findings dashboard. The report JSON is served
as-is for anything that wants more than the file.
"""

import asyncio
import base64
import binascii
import contextlib
import hashlib
import hmac
import html
import logging
import secrets
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, File, Form, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from contract_review.config import Settings, get_settings
from contract_review.logs import quiet_library_logs
from contract_review.prompts.loader import list_contract_types, list_playbooks
from contract_review.web.jobs import Busy, JobManager
from contract_review.web.uploads import (
    MAX_UPLOAD_BYTES,
    UploadRejected,
    safe_stem,
    save_docx,
)

logger = logging.getLogger(__name__)

# Who is using the site, for `fly logs`. A child of uvicorn's own logger so it
# reaches the output at INFO with no logging setup here: under uvicorn an app
# logger has no handler, and anything below WARNING is silently dropped.
visitors = logging.getLogger("uvicorn.error.visitors")

STATIC_DIR = Path(__file__).parent / "static"
CHUNK = 64 * 1024

# How often finished jobs' files are checked for expiry. `reserve` also sweeps,
# but only when someone starts a review, so on its own an upload outlives its
# retention window for as long as the site sits unused. That used to be hidden:
# an idle machine stopped, and a stopped Fly machine comes back with a fresh
# disk. Always-on removed that backstop, and these are confidential documents
# the upload page promises to delete.
SWEEP_EVERY = 60.0

# The page's own files must be checked on every load. Without a Cache-Control
# header a browser falls back to heuristic freshness - about a tenth of the
# time since Last-Modified - so after a deploy it re-fetched index.html but kept
# running a day-old app.js for hours without asking: new page, old behaviour.
# `no-cache` makes the browser ask every time. Starlette's FileResponse sends an
# ETag but does not answer If-None-Match with a 304, so in practice each load
# re-downloads the files - about 50 KB for the whole page, which is the cheaper
# side of the trade against running last week's script.
_REVALIDATE = {"Cache-Control": "no-cache"}

# Presentation only, and the one place to add to. The registry is filenames, so
# a slug cannot carry its own display case; deriving it gets everything except
# acronyms, which would otherwise render as "Nda".
_ACRONYMS = {"nda", "msa", "sow", "tor", "dpa", "sla"}

# Jurisdiction suffixes spelled out, for the same reason. The slug keeps the
# code - it is the CLI flag and the prompt filename - but a bare code is not
# always obvious on a page. A suffix missing here still renders, just as its
# bare code.
_JURISDICTIONS: dict[str, str] = {}

# How the shipped types appear in the picker: the wording, and - by the order of
# the entries - the order. Presentation only, kept out of the pipeline, whose
# registry stays the prompts directory. The derived labels above could not say
# "(General)" or "Non-disclosure agreement (NDA)".
#
# Not a gate. A type with a prompt but no entry still appears, after these and
# under its derived label, so shipping a prompt file never waits on this map.
_DISPLAY: dict[str, str] = {
    "consultancy_agreement": "Consultancy agreement (General)",
    "nda": "Non-disclosure agreement (NDA)",
}

# Reachable signed out. The sign-in page needs its stylesheet; nothing in it is
# private. app.js and the API stay behind the password. Signing out only ever
# deletes a cookie, so it stays reachable for a session that has already lapsed.
_OPEN_PATHS = {"/api/health", "/login", "/logout", "/styles.css"}

SESSION_COOKIE = "clerk_session"
# Long enough that a phone is not asked again every morning, short enough that
# a borrowed laptop does not stay signed in indefinitely.
SESSION_SECONDS = 7 * 24 * 60 * 60

# Wrong passwords allowed from one address before it is refused outright, and
# how long each one counts against it. One shared password is the whole of the
# protection, and a form is easy to script against.
MAX_FAILED_SIGN_INS = 5
SIGN_IN_WINDOW_SECONDS = 15 * 60


class SignInThrottle:
    """Wrong passwords per client address, in memory.

    In memory suits the deployment: one machine, one worker. A restart forgets
    the counts, which costs an attacker a redeploy they cannot trigger.
    """

    # Addresses that stop failing are only pruned when seen again; past this
    # many, every stale one is dropped so the dict cannot grow without bound.
    _SWEEP_ABOVE = 10_000

    def __init__(
        self,
        limit: int = MAX_FAILED_SIGN_INS,
        window: float = SIGN_IN_WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limit = limit
        self.window = window
        self._clock = clock
        self._failures: dict[str, deque[float]] = {}

    def _recent(self, address: str) -> deque[float]:
        failures = self._failures.get(address, deque())
        cutoff = self._clock() - self.window
        while failures and failures[0] <= cutoff:
            failures.popleft()
        if not failures:
            self._failures.pop(address, None)
        return failures

    def blocked(self, address: str) -> bool:
        return len(self._recent(address)) >= self.limit

    def fail(self, address: str) -> None:
        if len(self._failures) > self._SWEEP_ABOVE:
            for stale in list(self._failures):
                self._recent(stale)
        self._failures.setdefault(address, deque()).append(self._clock())

    def clear(self, address: str) -> None:
        self._failures.pop(address, None)


def picker_order(slugs: list[str]) -> list[str]:
    """Named types in `_DISPLAY` order, then anything unnamed alphabetically."""
    ranked = list(_DISPLAY)
    return sorted(slugs, key=lambda slug: (ranked.index(slug) if slug in _DISPLAY else len(ranked), slug))


def contract_type_label(slug: str) -> str:
    """'consultancy_agreement_UK' -> 'Consultancy agreement (UK)'."""
    if slug in _DISPLAY:
        return _DISPLAY[slug]
    tokens = slug.split("_")
    suffix = ""
    if len(tokens) > 1 and tokens[-1].isupper():
        code = tokens.pop()
        suffix = f" ({_JURISDICTIONS.get(code, code)})"
    words = [token.upper() if token.lower() in _ACRONYMS else token for token in tokens]
    label = " ".join(words)
    return (label[:1].upper() + label[1:]) + suffix


async def _sweep_forever(manager: JobManager) -> None:
    """Expire finished jobs on a timer, not only when the next review starts."""
    while True:
        await asyncio.sleep(SWEEP_EVERY)
        try:
            # Off the event loop: `sweep` deletes directories, and a status poll
            # should not wait on the disk.
            await asyncio.to_thread(manager.sweep)
        except Exception:
            # One failed pass must not end the loop - the next one is the only
            # thing standing between an upload and the disk indefinitely.
            logger.exception("periodic sweep failed")


def _error(status: int, code: str, message: str, **extra: object) -> JSONResponse:
    return JSONResponse({"code": code, "message": message, **extra}, status_code=status)


def _visitor(request: Request) -> str:
    """'203.0.113.7 via syd': the caller and the Fly edge they came in through.

    Fly's proxy is the TCP peer, so `request.client` is always a 172.16.x.x
    address there; `Fly-Client-IP` is the real one. `Fly-Region` is the edge
    nearest the visitor - a rough location (syd, mel, sin), not a country.
    """
    return f"{_client_ip(request)} via {request.headers.get('fly-region', '-')}"


def _client_ip(request: Request) -> str:
    # Fly's proxy sets Fly-Client-IP itself, overwriting anything a client sent.
    return request.headers.get("fly-client-ip") or (request.client.host if request.client else "?")


def _session_key(settings: Settings) -> bytes:
    """What signs the session cookie, derived rather than configured.

    Keyed on the Gemini key, the one high-entropy secret the server already
    holds, so a stolen cookie cannot be brute-forced offline back to the
    password. The password is mixed in so changing it signs everyone out.
    """
    context = (
        b"clerk-session\0"
        + (settings.web_password or "").encode()
        + b"\0"
        + (settings.web_username or "").encode()
    )
    return hmac.new(settings.gemini_api_key.encode(), context, hashlib.sha256).digest()


def _sign(settings: Settings, expires: int) -> str:
    return hmac.new(_session_key(settings), str(expires).encode(), hashlib.sha256).hexdigest()


def issue_session(settings: Settings, now: float | None = None) -> str:
    expires = int(now if now is not None else time.time()) + SESSION_SECONDS
    return f"{expires}.{_sign(settings, expires)}"


def _session_valid(token: str, settings: Settings) -> bool:
    expires, _, signature = token.partition(".")
    if not expires.isdigit() or int(expires) < time.time():
        return False
    return secrets.compare_digest(signature, _sign(settings, int(expires)))


def _basic_credentials(request: Request) -> tuple[str, str] | None:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "basic":
        return None
    try:
        username, _, password = base64.b64decode(token, validate=True).decode("utf-8").partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return None
    return username, password


def _credentials_ok(settings: Settings, username: str, password: str) -> bool:
    """Both checked every time, so a wrong username costs as long as a wrong
    password and the answer never says which of the two was off."""
    password_ok = secrets.compare_digest(password, settings.web_password or "")
    username_ok = settings.web_username is None or secrets.compare_digest(username, settings.web_username)
    return password_ok and username_ok


def _has_session(request: Request, settings: Settings) -> bool:
    token = request.cookies.get(SESSION_COOKIE)
    return bool(token) and _session_valid(token, settings)


def _basic_ok(request: Request, settings: Settings) -> bool:
    supplied = _basic_credentials(request)
    return supplied is not None and _credentials_ok(settings, *supplied)


def _authorized(request: Request, settings: Settings) -> bool:
    """A session cookie from the sign-in page, or HTTP Basic.

    Basic stays for scripts and curl. It is accepted but never asked for: a
    401 carrying `WWW-Authenticate: Basic` is what makes a browser draw its own
    unstyleable prompt over the page, which the sign-in page exists to replace.
    """
    return _has_session(request, settings) or _basic_ok(request, settings)


def _safe_next(target: str | None) -> str:
    """Where to go after signing in - only ever a path on this site.

    `//evil.example` is a path to a browser's parser but another host to its
    navigation, and a backslash is read as a slash; both are refused.
    """
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    return target


def create_app(manager: JobManager | None = None) -> FastAPI:
    # Adeu's debug lines would otherwise flood the server log on every review.
    quiet_library_logs()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # `get_settings` is lru_cached and raises lazily, so without this a
        # missing GEMINI_API_KEY first surfaces minutes into someone's review.
        settings = get_settings()
        if not settings.web_password:
            logger.warning(
                "WEB_PASSWORD is not set: this server is open to anyone who can reach it. "
                "Fine on localhost; set it before deploying."
            )
        sweeper = asyncio.create_task(_sweep_forever(app.state.manager))
        yield
        sweeper.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await sweeper
        app.state.manager.shutdown()

    app = FastAPI(title="Clerk contract review", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.manager = manager or JobManager()
    app.state.sign_ins = SignInThrottle()

    @app.middleware("http")
    async def require_password(request: Request, call_next):
        """One shared password, checked on every route but the open few, so the
        download URL stays authenticated like everything else."""
        settings = get_settings()
        if not settings.web_password or request.url.path in _OPEN_PATHS or _has_session(request, settings):
            return await call_next(request)

        if "authorization" in request.headers:
            # Basic guesses count against the same limit as the form, or the
            # limit would be one header away from meaningless. While locked
            # out, even the right password is refused: answering it would tell
            # a guesser when they had hit it.
            throttle: SignInThrottle = request.app.state.sign_ins
            address = _client_ip(request)
            if throttle.blocked(address):
                return _error(429, "too_many_attempts", "Too many wrong passwords. Try again later.")
            if _basic_ok(request, settings):
                return await call_next(request)
            throttle.fail(address)
            visitors.warning("wrong username or password from %s for %s", _visitor(request), request.url.path)

        # A page is sent to sign in; the API answers 401, and the page's
        # script does the sending, with the review it was showing kept.
        if request.method in {"GET", "HEAD"} and not request.url.path.startswith("/api/"):
            target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
            return RedirectResponse(f"/login?next={quote(target, safe='')}", status_code=303)
        return _error(401, "signed_out", "Sign in to continue.")

    @app.get("/login")
    async def login_page(
        request: Request,
        target: str | None = Query(None, alias="next"),
        failed: str | None = None,
        locked: str | None = None,
    ) -> Response:
        settings = get_settings()
        if not settings.web_password or _has_session(request, settings):
            return RedirectResponse(_safe_next(target), status_code=303)
        if failed is None and locked is None:
            visitors.info("sign-in page shown to %s", _visitor(request))
        page = (STATIC_DIR / "login.html").read_text(encoding="utf-8")
        page = page.replace("__NEXT__", html.escape(_safe_next(target)))
        shown = "signin-locked" if locked is not None else "signin-error" if failed is not None else None
        if shown:
            page = page.replace(
                f'id="{shown}" class="problem" role="alert" hidden>',
                f'id="{shown}" class="problem" role="alert">',
            )
        return Response(page, media_type="text/html", headers=_REVALIDATE)

    @app.post("/login")
    async def login(request: Request) -> Response:
        settings = get_settings()
        form = await request.form()
        target = _safe_next(str(form.get("next") or ""))
        username = str(form.get("username") or "")
        password = str(form.get("password") or "")
        if not settings.web_password:
            return RedirectResponse(target, status_code=303)
        throttle: SignInThrottle = request.app.state.sign_ins
        address = _client_ip(request)
        back = quote(target, safe="")
        # Back to the page rather than rendering it here, so a reload after a
        # wrong password does not offer to resubmit the form.
        if throttle.blocked(address):
            visitors.warning("sign-in refused, too many wrong passwords from %s", _visitor(request))
            return RedirectResponse(f"/login?locked=1&next={back}", status_code=303)
        if not _credentials_ok(settings, username, password):
            throttle.fail(address)
            visitors.warning("wrong username or password from %s", _visitor(request))
            return RedirectResponse(f"/login?failed=1&next={back}", status_code=303)
        throttle.clear(address)
        visitors.info("signed in: %s", _visitor(request))
        response = RedirectResponse(target, status_code=303)
        response.set_cookie(
            SESSION_COOKIE,
            issue_session(settings),
            max_age=SESSION_SECONDS,
            httponly=True,
            # Lax keeps the cookie off cross-site POSTs, so another site cannot
            # start or delete a review in a signed-in browser. Basic auth, sent
            # automatically everywhere, never had that protection.
            samesite="lax",
            # Behind Fly the scheme comes from X-Forwarded-Proto (uvicorn runs
            # with --proxy-headers). Plain http on localhost still works.
            secure=request.url.scheme == "https",
        )
        return response

    @app.post("/logout")
    async def logout(request: Request) -> Response:
        visitors.info("signed out: %s", _visitor(request))
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(
            SESSION_COOKIE, httponly=True, samesite="lax", secure=request.url.scheme == "https"
        )
        return response

    @app.get("/api/session")
    async def session() -> dict:
        # Behind the password like the rest of the API, so a 401 here is the
        # page's way to find out it has been signed out before it follows a
        # plain link - which would otherwise save a JSON error as the download.
        # `password_required` decides whether a Sign out control means anything.
        return {"password_required": bool(get_settings().web_password)}

    @app.get("/api/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.get("/api/contract-types")
    async def contract_types() -> list[dict]:
        # `list_playbooks` is content-aware, so this agrees with the
        # `load_playbook` call inside run_review that sets `report.playbook`.
        # A filename glob would claim a blanked-out playbook still applies.
        with_playbook = set(list_playbooks())
        return [
            {
                "slug": slug,
                "label": contract_type_label(slug),
                "has_playbook": slug in with_playbook,
            }
            for slug in picker_order(list_contract_types())
        ]

    @app.post("/api/jobs")
    async def create_job(
        request: Request,
        contract_type: str = Form(...),
        contract: UploadFile = File(...),
        template: UploadFile | None = File(None),
        checklist: UploadFile | None = File(None),
    ) -> Response:
        # Membership in the registry, not just the loader's charset guard: the
        # slug reaches a filesystem path, and a form is a far more exposed source
        # for it than a CLI flag.
        if contract_type not in list_contract_types():
            return _error(400, "unknown_contract_type", f"No contract type {contract_type!r}.")

        manager: JobManager = request.app.state.manager
        try:
            job = manager.reserve(contract_type)
        except Busy as busy:
            return _error(
                409,
                "busy",
                "A review is already running. One at a time on this machine.",
                running_job_id=busy.running_job_id,
            )

        async def _save(field: str, upload: UploadFile) -> Path:
            # Size is enforced here, while reading, not after: buffering an
            # unbounded body and only then asking how big it was is how one
            # request exhausts the machine's memory.
            chunks: list[bytes] = []
            total = 0
            while data := await upload.read(CHUNK):
                total += len(data)
                if total > MAX_UPLOAD_BYTES:
                    raise UploadRejected(
                        "too_large",
                        field,
                        f"{upload.filename} is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
                    )
                chunks.append(data)
            return save_docx(field=field, filename=upload.filename, chunks=chunks, dest_dir=job.workdir)

        try:
            contract_file = await _save("contract", contract)
            template_file = await _save("template", template) if template is not None else None
            checklist_file = await _save("checklist", checklist) if checklist is not None else None
        except UploadRejected as rejected:
            manager.abandon(job)
            status = 413 if rejected.code == "too_large" else 400
            return _error(status, rejected.code, rejected.message, file=rejected.field)

        stem = safe_stem(contract.filename)
        manager.start(
            job,
            contract_path=contract_file,
            contract_name=Path(contract.filename or "contract.docx").name,
            output_path=job.workdir / f"{stem}.docx",
            template_path=template_file,
            checklist_path=checklist_file,
        )
        visitors.info("review %s (%s) started by %s", job.id, contract_type, _visitor(request))
        return JSONResponse({"job_id": job.id, "status": "queued"}, status_code=202)

    @app.get("/api/jobs/{job_id}")
    async def job_status(request: Request, job_id: str) -> Response:
        manager: JobManager = request.app.state.manager
        job = manager.get(job_id)
        if job is None:
            # Also the restart case: the registry is in-process, so a redeploy
            # forgets every run. Saying so beats polling forever.
            return _error(404, "job_not_found", "This review is no longer available.")
        return JSONResponse(manager.snapshot(job))

    @app.get("/api/jobs/{job_id}/report")
    async def job_report(request: Request, job_id: str) -> Response:
        manager: JobManager = request.app.state.manager
        job = manager.get(job_id)
        if job is None or job.report is None:
            return _error(404, "report_not_available", "No report for this review.")
        return Response(
            job.report.model_dump_json(indent=2),
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="review_report.json"'},
        )

    @app.get("/api/jobs/{job_id}/download")
    async def download(request: Request, job_id: str) -> Response:
        manager: JobManager = request.app.state.manager
        job = manager.get(job_id)
        if job is None:
            return _error(404, "job_not_found", "This review is no longer available.")
        if job.status in {"queued", "running"}:
            return _error(409, "not_ready", "The review is still running.")
        if job.status == "failed":
            return _error(409, "failed", job.error or "The review failed.")
        if job.output_path is None:
            # Not an error: `apply_findings` writes nothing when there was
            # nothing to change or nothing anchored, and offering a link that
            # 404s would be worse than saying so.
            reason = job.no_output_reason or "all_rejected"
            return _error(409, "no_output_produced", "No redlined file was produced.", reason=reason)
        manager.mark_downloaded(job)
        return FileResponse(
            job.output_path,
            filename=job.output_path.name,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )

    @app.delete("/api/jobs/{job_id}", status_code=204)
    async def discard(request: Request, job_id: str) -> Response:
        manager: JobManager = request.app.state.manager
        if not manager.delete(job_id):
            return _error(404, "job_not_found", "This review is no longer available.")
        return Response(status_code=204)

    @app.get("/")
    async def index(request: Request) -> FileResponse:
        # Past the password check, so this line means someone got in.
        visitors.info("page opened by %s", _visitor(request))
        return FileResponse(STATIC_DIR / "index.html", headers=_REVALIDATE)

    @app.get("/{asset:path}")
    async def asset(asset: str) -> Response:
        # Serves the page's own css/js only. Resolved and then checked against
        # STATIC_DIR so "../../etc/passwd" cannot climb out.
        candidate = (STATIC_DIR / asset).resolve()
        if candidate.is_file() and candidate.is_relative_to(STATIC_DIR.resolve()):
            return FileResponse(candidate, headers=_REVALIDATE)
        return _error(404, "not_found", "No such file.")

    return app


app = create_app()

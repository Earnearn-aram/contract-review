# contract-review

Reviews a contract and hands it back marked up. Give it a contract as a Word
`.docx` (optionally with your standard form and a checklist) and it returns a
redlined `.docx` with **native Word tracked changes and review comments**, plus
a JSON report of every finding.

Two contract types ship today: `nda` (non-disclosure agreement) and
`consultancy_agreement`. The model is Google Gemini, so you need your own
Gemini API key. Everything else runs on your machine.

> **Not legal advice.** The output is a first pass for a person to check. The
> text of every document you review is sent to Google's Gemini API.

---

## What you need

- **Python 3.12 or newer**
- **[uv](https://docs.astral.sh/uv/getting-started/installation/)**, which
  installs the right Python and all dependencies for you
- **A Gemini API key**, free to create at
  [Google AI Studio](https://aistudio.google.com/app/api-keys)
- **Word, LibreOffice or Google Docs** to open the result

## Quick start (about 5 minutes)

**1. Get the code and install it**

```bash
git clone https://github.com/Earnearn-aram/contract-review.git
```

```bash
cd contract-review
```

```bash
uv sync
```

**2. Add your API key**

```bash
cp .env.example .env
```

Open `.env` in any text editor and paste your key after `GEMINI_API_KEY=`.
`.env` is git-ignored, so your key stays on your machine.

**3. Check the key works** (a few seconds, no review run)

```bash
uv run python scripts/check_gemini.py
```

If this fails with a "model not found" error, your key can't reach the default
model. Set `CONTRACT_REVIEW_MODEL` in `.env` to a model your key can use (the
error usually names one) and run it again.

**4. Review the sample NDA**

The repo includes a sample Thai NDA, a blank template and a checklist in
`data/`, so you can try a full run before using your own documents:

```bash
uv run contract-review -t nda \
  --contract data/mock_nda_filled.docx \
  --template data/thai_nda_template.docx \
  --checklist data/nda_review_checklist.docx \
  --out sample_reviewed.docx
```

A run takes a few minutes. When it finishes, open `sample_reviewed_redlined.docx`
and look at the Review pane: each change is a real tracked change you can
accept or reject, and each finding has a comment explaining why.

## Review your own contract

Only the contract and its type are required:

```bash
uv run contract-review -t consultancy_agreement \
  --contract my_contract.docx \
  --out reviewed.docx
```

Add the other side's standard terms and your own checklist for a sharper
review. Departures from a standard form are where negotiation leverage is:

```bash
uv run contract-review -t consultancy_agreement \
  --contract my_contract.docx \
  --template their_standard_terms.docx \
  --checklist my_checklist.docx \
  --out reviewed.docx
```

| Option | Required | What it is |
|---|---|---|
| `-t`, `--contract-type` | yes | `nda` or `consultancy_agreement`. `--help` lists every type. |
| `--contract` | yes | The contract to review, as `.docx`. |
| `--template` | no | Your approved standard form. Without it, "departs from the standard form" findings are skipped. |
| `--checklist` | no | Points to check for this deal, as `.docx`. Added on top of the built-in playbook. |
| `-o`, `--out` | no | Where to write the result. `_redlined` is added to the name. |

What you get:

- **The redlined `.docx`**, named after `--out` with `_redlined` added.
- **A summary in the terminal**: overall risk, a signing recommendation, and
  the issues to look at first.
- **A JSON report** on standard output with every finding and what happened to
  it. Save it with `> report.json`; the summary still shows in the terminal.

Documents must be real `.docx` files with selectable text. A scanned PDF saved
as Word won't work, because there is no text to read.

## Use it in your browser

The same review, as a web page: pick a type, drag in your documents, download
the result.

```bash
uv run uvicorn contract_review.web.app:app --port 8080
```

Then open <http://localhost:8080>. With no password set, the page is open to
anyone who can reach it, which is fine on your own computer. To require a
sign-in, set `WEB_PASSWORD` (and optionally `WEB_USERNAME`) in `.env`.

One review runs at a time. Uploaded files are deleted once downloaded, or
after fifteen minutes.

## Settings

All settings live in `.env`. Only the API key is required.

| Setting | Default | What it does |
|---|---|---|
| `GEMINI_API_KEY` | (required) | Your Gemini API key. |
| `CONTRACT_REVIEW_MODEL` | `gemini-3.6-flash` | The Gemini model to use. |
| `CONTRACT_REVIEW_AUTHOR` | `Clerk AI` | The author name on tracked changes and comments in Word. |
| `WEB_PASSWORD` | (none) | Password for the web page. Set it whenever anyone else can reach the page. |
| `WEB_USERNAME` | (none) | Also require this username on the web page. |
| `USD_PER_MTOK_INPUT`, `USD_PER_MTOK_OUTPUT` | (none) | Your price per million tokens. Set both to see a cost estimate on the web page. |

## Run with Docker (optional)

If you'd rather not install Python, the included `Dockerfile` runs the web page:

```bash
docker build -t contract-review .
```

```bash
docker run --rm -p 8080:8080 --env-file .env contract-review
```

Then open <http://localhost:8080>.

## Deploy to Fly.io (optional)

To share the web page with others, the repo is set up for
[Fly.io](https://fly.io/docs/flyctl/install/). **Set a password first:** a
public page with no password lets anyone spend your Gemini quota.

```bash
fly apps create <your-app-name>
```

Put that name in `fly.toml` as `app = "<your-app-name>"`, then:

```bash
fly secrets set GEMINI_API_KEY=... WEB_USERNAME=... WEB_PASSWORD=...
```

```bash
fly deploy --ha=false
```

```bash
fly scale count 1
```

Things to know:

- **Always deploy with `--ha=false`, and keep exactly one machine.** Reviews
  are tracked in memory, so a second machine answers for reviews it has never
  seen, and the page says *"This review is no longer available"* at random. If
  you see that, run `fly scale count 1`.
- **Set the secrets before the first deploy.** Without `GEMINI_API_KEY` the app
  exits at startup.
- **Use `fly apps create`, not `fly launch`.** `launch` rewrites `fly.toml` and
  drops the comments explaining its settings.
- `fly.toml` runs one `shared-cpu-1x` machine with 1 GB of memory (512 MB runs
  out) and keeps it always on, which costs roughly $5–6 a month. Always-on means
  no slow first request, and a review keeps running if the tab is closed. To let
  it sleep when idle instead, set `auto_stop_machines = "stop"` and
  `min_machines_running = 0`, together.

## How it works

1. **Extract** (no AI): [Adeu](https://github.com/dealfluence/adeu) turns each
   `.docx` into clean text.
2. **Analyse** (AI): one Gemini call compares the contract with your template,
   the contract type's playbook and your checklist. Every finding must quote the
   exact contract text it is about.
3. **Check** (no AI): findings whose quote isn't really in the contract are
   dropped, as are "departs from the standard form" findings when no template
   was given. Proposed edits that would delete text they shouldn't are turned
   into comments instead.
4. **Redline** (no AI): Adeu writes the findings into the document as tracked
   changes and comments.
5. **Re-anchor** (AI, rarely): only if a quote matched in more than one place
   or couldn't be placed, an agent re-reads the document to place it. On a clean
   run this step doesn't run at all.

The AI agents are built with
[deepagents](https://docs.langchain.com/oss/python/deepagents/overview) on top
of Gemini. Prompts are plain Markdown files in `src/contract_review/prompts/`,
so wording can be changed without touching code.

## Adding a contract type

No code needed: a contract type exists when its prompt file does.

1. **`src/contract_review/prompts/analyze_<type>.md`** (required): the method.
   Copy an existing one. The shared sections must stay word-for-word identical
   across prompts, and a test checks this.
2. **`src/contract_review/prompts/playbooks/<type>.md`** (optional): the domain
   checks, such as which party you represent, what must be present and the
   usual risks. This is the file a lawyer would own.

A type without a playbook still works, using your template and checklist only,
and the CLI warns that the review will be less thorough.

## Development

```bash
uv run pytest
```

```bash
uv run ruff check .
```

The tests need no API key and make no network calls. `CLAUDE.md` explains the
design decisions in detail.

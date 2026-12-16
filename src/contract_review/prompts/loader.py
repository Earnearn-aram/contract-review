import re
from functools import lru_cache
from pathlib import Path

_PROMPTS_DIR = Path(__file__).parent
_ANALYST_PREFIX = "analyze_"
_PLAYBOOKS_DIR_NAME = "playbooks"

# A contract type is interpolated into a filesystem path, and it now arrives
# from user input rather than being the hardcoded literal it used to be. Without
# this, `--contract-type ../generate_redline` would load the redliner's system
# prompt into the analyst.
_CONTRACT_TYPE = re.compile(r"[A-Za-z0-9_-]+")


@lru_cache
def load_prompt(name: str, **kwargs: str) -> str:
    """Load a prompt from `prompts/<name>.md` and format it with `kwargs`.

    Kept as standalone .md files (rather than inline strings) so wording can
    be tuned for cost/behavior without touching pipeline code.
    """
    text = (_PROMPTS_DIR / f"{name}.md").read_text()
    return text.format(**kwargs) if kwargs else text


def validate_contract_type(contract_type: str) -> str:
    """Raise unless `contract_type` is safe to interpolate into a prompt path.

    Rejecting loudly rather than returning a miss: a traversing value is a bug
    or an attack, and either way silently degrading to "no such contract type"
    would hide it.
    """
    if not _CONTRACT_TYPE.fullmatch(contract_type):
        raise ValueError(f"invalid contract type {contract_type!r}: expected letters, digits, '_' or '-'")
    return contract_type


def list_contract_types() -> list[str]:
    """Sorted contract types that ship an analyst prompt.

    This is *the* registry - a contract type exists exactly when its prompt
    does, so adding one is adding a file. Not cached: it reads the directory,
    and a cached answer would go stale for any caller that writes a prompt.
    """
    return sorted(
        path.stem.removeprefix(_ANALYST_PREFIX) for path in _PROMPTS_DIR.glob(f"{_ANALYST_PREFIX}*.md")
    )


def load_analyst_prompt(contract_type: str) -> str:
    """The analyst system prompt for a contract type.

    Raises `FileNotFoundError` when the type ships no prompt, which is the
    right answer: the type does not exist. Callers that take the type from a
    user should offer `list_contract_types()` rather than relying on this.
    """
    validate_contract_type(contract_type)
    return load_prompt(f"{_ANALYST_PREFIX}{contract_type}", contract_type=contract_type)


def load_playbook(contract_type: str) -> str | None:
    """Standing domain knowledge for a contract type, or None when none ships.

    The lawyer-owned half of a contract type: which party we represent, the
    governing jurisdiction, and the risks this kind of contract repeats. Unlike
    the analyst prompt it is optional - a type is perfectly reviewable on its
    template and checklist alone, just less sharply.

    A whitespace-only file is treated as absent. An empty "Playbook" heading in
    the analyst's checklist is worse than no heading: it reads as guidance that
    was deliberately left blank.
    """
    validate_contract_type(contract_type)
    try:
        playbook = load_prompt(f"{_PLAYBOOKS_DIR_NAME}/{contract_type}")
    except FileNotFoundError:
        return None
    return playbook if playbook.strip() else None


def list_playbooks() -> list[str]:
    """Sorted contract types that ship a *usable* playbook.

    Content-aware, not a bare filename glob, so this agrees with `load_playbook`
    - both must treat a blank file as absent or they become two sources of truth.
    A caller that warned off the glob would stay silent about a blanked-out
    playbook while the review quietly proceeded without it, which is precisely
    the case the warning exists for. Not cached - see `list_contract_types`.
    """
    return sorted(
        path.stem for path in (_PROMPTS_DIR / _PLAYBOOKS_DIR_NAME).glob("*.md") if path.read_text().strip()
    )

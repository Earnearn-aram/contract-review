"""Tests for `prompts/loader.py` and the shipped prompt files.

`load_prompt` runs `str.format()` only when kwargs are passed. That conditional
is load-bearing: `generate_redline.md` contains a literal JSON example full of
braces and would raise if formatted, while every `analyze_*.md` carries a
`{contract_type}` placeholder and must be formatted. The tests below pin both halves,
since the failure mode of getting it wrong is a KeyError at agent-build time.
"""

import re
from pathlib import Path

import pytest

from contract_review.prompts.loader import (
    list_contract_types,
    list_playbooks,
    load_analyst_prompt,
    load_playbook,
    load_prompt,
)

PROMPTS_DIR = Path(__file__).resolve().parents[1] / "src" / "contract_review" / "prompts"


@pytest.mark.parametrize("contract_type", list_contract_types())
def test_analyst_prompt_substitutes_contract_type(contract_type):
    prompt = load_analyst_prompt(contract_type)
    assert "{contract_type}" not in prompt
    assert contract_type in prompt


@pytest.mark.parametrize("contract_type", list_contract_types())
def test_analyst_prompt_has_no_placeholders_beyond_contract_type(contract_type):
    """These prompts are loaded WITH kwargs, so every literal brace in them would
    need doubling. Adding an unescaped JSON example breaks agent construction at
    runtime with a KeyError — catch it at test time instead."""
    raw = (PROMPTS_DIR / f"analyze_{contract_type}.md").read_text()
    assert set(re.findall(r"\{([^{}]*)\}", raw)) == {"contract_type"}


def test_generate_redline_keeps_its_json_example_intact():
    """Loaded WITHOUT kwargs, so `.format()` is skipped and the braces in its
    worked example survive verbatim. Passing kwargs here would raise."""
    prompt = load_prompt("generate_redline")
    assert '"type": "modify"' in prompt
    assert "{" in prompt and "}" in prompt


def test_generate_redline_would_break_if_formatted():
    """Documents why the loader's `if kwargs` guard exists, so nobody 'tidies'
    it into an unconditional .format()."""
    prompt = load_prompt("generate_redline")
    with pytest.raises((KeyError, IndexError, ValueError)):
        prompt.format(anything="x")


def test_missing_prompt_raises_file_not_found():
    with pytest.raises(FileNotFoundError):
        load_prompt("no_such_prompt_exists")


@pytest.mark.parametrize("name", ["generate_redline"])
def test_shipped_prompts_are_non_empty(name):
    assert load_prompt(name).strip()


@pytest.mark.parametrize("contract_type", list_contract_types())
def test_analyst_prompts_are_non_empty(contract_type):
    assert load_analyst_prompt(contract_type).strip()


# --- the registry of contract types ---------------------------------------


def test_list_contract_types_reports_the_shipped_set():
    types = list_contract_types()
    assert types, "no analyst prompts ship; the registry cannot be empty"
    assert "nda" in types
    assert types == sorted(types)
    assert all(not t.startswith("analyze_") for t in types)


def test_unknown_contract_type_has_no_prompt():
    """A contract type exists exactly when its prompt does."""
    with pytest.raises(FileNotFoundError):
        load_analyst_prompt("no_such_contract_type")


@pytest.mark.parametrize(
    "hostile",
    ["../generate_redline", "..", "nda/../../secrets", "nda ", ""],
)
def test_contract_type_cannot_traverse_out_of_the_prompts_directory(hostile):
    """`contract_type` reaches this from the CLI and is interpolated into a path.
    Unguarded, `--contract-type ../generate_redline` would load the redliner's
    system prompt into the analyst."""
    with pytest.raises(ValueError):
        load_analyst_prompt(hostile)


# --- the cost of one prompt per contract type ------------------------------


def _section(text: str, heading: str) -> str:
    """The body under `heading`, up to the next heading of the same level."""
    body = text.split(f"\n{heading}\n", 1)[1]
    return body.split("\n## ", 1)[0]


@pytest.mark.parametrize("heading", ["## Anchoring", "## `severity` — how much risk"])
def test_shared_sections_are_identical_across_analyst_prompts(heading):
    """Per-type prompts duplicate the method sections, and drift there fails
    silently: `_ground_findings` drops findings that break the anchoring rules
    without raising, so a reworded copy shows up as findings quietly going
    missing. Pin the copies byte-for-byte instead."""
    sections = {
        contract_type: _section((PROMPTS_DIR / f"analyze_{contract_type}.md").read_text(), heading)
        for contract_type in list_contract_types()
    }
    assert len(set(sections.values())) == 1, (
        f"{heading} has drifted between analyst prompts: "
        f"{sorted(k for k, v in sections.items() if v != sections['nda'])}"
    )


# --- playbooks --------------------------------------------------------------


def test_playbooks_ship_for_every_contract_type():
    """Not required by the loader - a type reviews fine without one - but every
    type we ship today has one, and losing one silently would quietly thin out
    that type's review."""
    assert set(list_playbooks()) == set(list_contract_types())


@pytest.mark.parametrize("contract_type", list_playbooks())
def test_shipped_playbooks_are_non_empty(contract_type):
    assert list_playbooks(), "no playbooks ship; this parametrization would vacuously pass"
    assert load_playbook(contract_type).strip()


def test_playbook_is_none_for_a_type_that_ships_none():
    assert load_playbook("no_such_contract_type") is None


def test_blank_playbook_reads_as_absent(tmp_path, monkeypatch):
    """A "Playbook" heading with nothing under it is worse than no heading: it
    reads to the analyst as guidance deliberately left blank."""
    from contract_review.prompts import loader

    playbooks = tmp_path / "playbooks"
    playbooks.mkdir()
    (playbooks / "blank.md").write_text("   \n\n")
    monkeypatch.setattr(loader, "_PROMPTS_DIR", tmp_path)
    loader.load_prompt.cache_clear()
    try:
        assert loader.load_playbook("blank") is None
    finally:
        loader.load_prompt.cache_clear()


@pytest.mark.parametrize("hostile", ["../generate_redline", "..", ""])
def test_playbook_lookup_cannot_traverse(hostile):
    with pytest.raises(ValueError):
        load_playbook(hostile)


def test_list_playbooks_agrees_with_load_playbook_on_a_blank_file(tmp_path, monkeypatch):
    """Two sources of truth for "does a playbook ship?" would diverge exactly
    where it matters: cli.py warns off list_playbooks while run_review records
    load_playbook, so a filename-only glob would stay silent about a blanked-out
    playbook while the report said none was applied."""
    from contract_review.prompts import loader

    playbooks = tmp_path / "playbooks"
    playbooks.mkdir()
    (playbooks / "blank.md").write_text("   \n\n")
    (playbooks / "real.md").write_text("# Playbook\n\nSomething.\n")
    monkeypatch.setattr(loader, "_PROMPTS_DIR", tmp_path)
    loader.load_prompt.cache_clear()
    try:
        listed = loader.list_playbooks()
        assert listed == ["real"]
        assert loader.load_playbook("blank") is None
        assert ("blank" in listed) is (loader.load_playbook("blank") is not None)
    finally:
        loader.load_prompt.cache_clear()

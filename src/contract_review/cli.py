from enum import StrEnum
from pathlib import Path

import typer

from contract_review.logs import quiet_library_logs
from contract_review.prompts.loader import list_contract_types, list_playbooks

app = typer.Typer(help="Clerk AI Lab contract review CLI")

# Built from the shipped analyst prompts rather than hand-listed, so adding a
# contract type stays what it should be - dropping one .md into prompts/ - and
# `--help` can never disagree with what the package actually supports. Typer
# renders an enum as a choice list and rejects anything outside it.
ContractType = StrEnum("ContractType", {name: name for name in list_contract_types()})


@app.command()
def review(
    contract: Path = typer.Option(
        ..., exists=True, dir_okay=False, help="Path to the contract to review .docx"
    ),
    contract_type: ContractType = typer.Option(
        ..., "--contract-type", "-t", help="Which contract type's prompt and playbook to use"
    ),
    template: Path | None = typer.Option(
        None, exists=True, dir_okay=False, help="Optional approved standard form .docx"
    ),
    checklist: Path | None = typer.Option(
        None, exists=True, dir_okay=False, help="Optional reviewer checklist .docx"
    ),
    out: Path = typer.Option(
        Path("contract_redlined.docx"), "--out", "-o", help="Output redlined .docx path"
    ),
) -> None:
    """Review a contract and produce a redlined .docx with tracked changes."""
    from contract_review.pipeline.review import run_review
    from contract_review.pipeline.summary import render_summary

    # A missing playbook is a quietly thinner review rather than an error, so it
    # has to be said out loud. The likeliest cause is a type whose prompt shipped
    # without one, and the reader cannot tell from the findings that anything
    # was absent.
    #
    # `list_playbooks` is content-aware and so agrees with the `load_playbook`
    # call inside run_review that sets `report.playbook`. Warning off a bare
    # filename glob instead would stay silent about a blanked-out playbook while
    # the report recorded none - the two disagreeing in exactly the case this
    # warning exists for.
    available = list_playbooks()
    if contract_type.value not in available:
        typer.echo(
            f"warning: no playbook ships for '{contract_type.value}' - reviewing with the "
            f"template and checklist alone. Types with a playbook: {', '.join(available)}",
            err=True,
        )

    quiet_library_logs()
    report = run_review(
        contract_type=contract_type.value,
        template_path=template,
        contract_path=contract,
        checklist_path=checklist,
        output_path=out,
    )
    # Summary to stderr, report JSON to stdout: the summary is for the person
    # watching the run, the JSON is for whatever consumes it downstream, and
    # `... > report.json` should not swallow the human-readable half.
    typer.echo(render_summary(report.summary, contract.name), err=True)
    typer.echo(report.model_dump_json(indent=2))


def main() -> None:
    app()


if __name__ == "__main__":
    main()

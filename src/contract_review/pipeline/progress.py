from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel, Field

Stage = Literal["reading", "analyzing", "redlining", "finalizing"]
"""The four phases of a review a person waiting on one can distinguish.

Deliberately coarser than the pipeline's internal steps. Grounding and the
`template_deviation` drop are instant and produce no visible work, so surfacing
them would add stages that flash past unread; their effect shows up in `placed`.
"""


class ProgressEvent(BaseModel):
    """One transition in a run, for a caller rendering a progress view.

    Advisory only: a review's result is `ReviewReport`, and nothing here is
    reconstructable from these events. `run_review` treats a callback that
    raises as a broken observer, not a failed review.
    """

    stage: Stage
    state: Literal["started", "done"]
    detail: str = ""
    found: int | None = Field(
        default=None,
        description=(
            "Findings the analyst returned, before any are dropped. The denominator for "
            "`placed`, and never a post-filter count - it must not shrink between stages."
        ),
    )
    placed: int | None = Field(default=None, description="Findings that landed in the output document.")


ProgressFn = Callable[[ProgressEvent], None]

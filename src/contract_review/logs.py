"""Keep library logging off stdout and out of the user's way.

Adeu logs through structlog, and structlog's default - used whenever nobody has
configured it, which is the case when Adeu is a library rather than its own CLI -
prints every debug line to stdout. Our CLI reserves stdout for the report JSON,
so `contract-review ... > report.json` would be invalid JSON, and the terminal
would fill with debug noise. This mirrors what Adeu's own CLI does: warnings and
up, on stderr.
"""

import logging
import sys

import structlog


class _Stderr:
    """Resolves sys.stderr on every write rather than once at configure time, so
    the config stays valid if stderr is swapped later (as test runners do)."""

    def write(self, text: str) -> int:
        return sys.stderr.write(text)

    def flush(self) -> None:
        sys.stderr.flush()


def quiet_library_logs(level: int = logging.WARNING) -> None:
    structlog.configure(
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(file=_Stderr()),  # type: ignore[arg-type]
    )

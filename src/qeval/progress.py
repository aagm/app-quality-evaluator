"""Progress messages for long runs: silent unless the CLI installs a reporter (interactive stderr)."""

from __future__ import annotations

from typing import Callable

_reporter: Callable[[str], None] | None = None


def set_reporter(reporter: Callable[[str], None] | None) -> None:
    """Install (or remove, with `None`) the function that receives progress messages."""
    global _reporter
    _reporter = reporter


def report(message: str) -> None:
    """Send one progress message to the installed reporter, if any."""
    if _reporter is not None:
        _reporter(message)

"""What one check found, in two texts: one for the setup page and one for the command line."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from django.db import DatabaseError

# Added to a page text that says less than the command line.
MORE_DETAIL = "Run engage_doctor on the server for the details."

Level = Literal["ok", "info", "warn", "fail"]


@dataclass(frozen=True)
class CheckResult:
    """One finding of a check.

    Attributes:
        level: How serious the finding is. ``info`` is never counted as a problem.
        page: The text that campus staff see in a browser. It never holds a secret, an environment
            variable's value, an internal address, a file path or the text of an exception.
        command: The line that ``engage_doctor`` prints on the server. It may name those addresses
            and paths, so it must never be sent to a browser.
        network: Whether the finding comes from a request to another system.
    """

    level: Level
    page: str
    command: str
    network: bool = False


def _result(level: Level, page: str, command: str | None, network: bool) -> CheckResult:
    """Build a result whose command line is the page text unless one is given."""
    return CheckResult(level, page, page if command is None else command, network)


def ok(page: str, *, command: str | None = None, network: bool = False) -> CheckResult:
    """Report that something is right.

    Args:
        page: Text for the browser. See ``CheckResult.page`` for what it must not hold.
        command: Text for the command line, when it says more than the page may.
        network: Whether the finding comes from a request to another system.

    Returns:
        The result.
    """
    return _result("ok", page, command, network)


def info(page: str, *, command: str | None = None, network: bool = False) -> CheckResult:
    """Note a trade-off that the operator should know and that is not a problem.

    Args:
        page: Text for the browser. See ``CheckResult.page`` for what it must not hold.
        command: Text for the command line, when it says more than the page may.
        network: Whether the finding comes from a request to another system.

    Returns:
        The result.
    """
    return _result("info", page, command, network)


def warn(page: str, *, command: str | None = None, network: bool = False) -> CheckResult:
    """Report something that works but should be changed, or that may be broken.

    Args:
        page: Text for the browser. See ``CheckResult.page`` for what it must not hold.
        command: Text for the command line, when it says more than the page may.
        network: Whether the finding comes from a request to another system.

    Returns:
        The result.
    """
    return _result("warn", page, command, network)


def fail(page: str, *, command: str | None = None, network: bool = False) -> CheckResult:
    """Report something that is broken.

    Args:
        page: Text for the browser. See ``CheckResult.page`` for what it must not hold.
        command: Text for the command line, when it says more than the page may.
        network: Whether the finding comes from a request to another system.

    Returns:
        The result.
    """
    return _result("fail", page, command, network)


def exception_label(exc: Exception) -> str:
    """Describe an unexpected exception without its text, which can hold a request header.

    For the command line only: the text of a database error names the server and the role.

    Args:
        exc: The exception.

    Returns:
        The text of a database error. For anything else the class name, taken from the cause when
        urllib wrapped one (``ConnectionRefusedError``).
    """
    if isinstance(exc, DatabaseError):
        return str(exc)
    reason = getattr(exc, "reason", None)
    return type(reason if isinstance(reason, BaseException) else exc).__name__


def isolate(name: str, results: Iterator[CheckResult]) -> Iterator[CheckResult]:
    """Yield what a check finds, and report an error inside it as one more finding.

    A check that breaks is a problem of its own. It must not hide what the other checks found.

    Args:
        name: What is being checked, as the page and the command line name it.
        results: The findings of the check.

    Yields:
        The findings, then one failure if the check stopped with an error.
    """
    try:
        yield from results
    except Exception as exc:
        yield fail(
            f"{name}: this check could not finish. {MORE_DETAIL}",
            command=f"{name}: this check could not finish ({exception_label(exc)}).",
            # A request can be the cause, and a connection check keeps only network findings.
            network=True,
        )

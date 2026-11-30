"""gunicorn logger that keeps request secrets out of the access and error logs.

gunicorn's access log writes ``PATH_INFO``, and its error log writes ``req.uri``, which includes the
query string. Both would carry the bearer tokens in the app's routes into container logs. This
class redacts those values with ``engage.project.request_redaction``. Enable it with
``--logger-class engage.project.gunicorn_logging.RedactingGunicornLogger``.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from gunicorn.glogging import Logger  # type: ignore[import-untyped]

from engage.project.request_redaction import redact_request_target

# Atoms that can hold a request target or request line. The format string does not use them all,
# but a later format change must not start logging a token.
_TARGET_ATOMS: tuple[str, ...] = ("U", "r", "f", "{raw_uri}e", "{path_info}e", "{referer}i")


def _redact(value: Any) -> Any:
    """Redact a string, and return any other value unchanged.

    Args:
        value: A log message, a log argument, or an access-log atom.

    Returns:
        The redacted string, or ``value`` itself when it is not a string.
    """
    return redact_request_target(value) if isinstance(value, str) else value


class RedactingGunicornLogger(Logger):
    """gunicorn ``Logger`` that redacts bearer tokens carried in request targets.

    Access lines are redacted through ``atoms``. Error and warning messages are redacted in their
    message and in every argument, so ``Error handling request %s`` with ``req.uri`` is covered.
    Exception tracebacks are not rewritten. A traceback contains an exception's message, not the
    request target, so it is not redacted here.
    """

    def atoms(
        self, resp: Any, req: Any, environ: dict[str, Any], request_time: timedelta
    ) -> dict[str, Any]:
        """Return the access-log atoms with request-target atoms redacted.

        Args:
            resp: The gunicorn response object.
            req: The parsed gunicorn request.
            environ: The WSGI environ for the request.
            request_time: How long the request took.

        Returns:
            The atoms dictionary that gunicorn formats into the access line.
        """
        atoms = super().atoms(resp, req, environ, request_time)
        for key in _TARGET_ATOMS:
            if key in atoms:
                atoms[key] = _redact(atoms[key])
        return atoms

    def critical(self, msg: Any, *args: Any, **kwargs: Any) -> None:
        """Log at CRITICAL with the message and arguments redacted.

        Args:
            msg: The log message or template.
            *args: Arguments for the template.
            **kwargs: Logging keyword arguments, passed through unchanged.
        """
        super().critical(_redact(msg), *(_redact(arg) for arg in args), **kwargs)

    def error(self, msg: Any, *args: Any, **kwargs: Any) -> None:
        """Log at ERROR with the message and arguments redacted.

        Args:
            msg: The log message or template.
            *args: Arguments for the template.
            **kwargs: Logging keyword arguments, passed through unchanged.
        """
        super().error(_redact(msg), *(_redact(arg) for arg in args), **kwargs)

    def warning(self, msg: Any, *args: Any, **kwargs: Any) -> None:
        """Log at WARNING with the message and arguments redacted.

        Args:
            msg: The log message or template.
            *args: Arguments for the template.
            **kwargs: Logging keyword arguments, passed through unchanged.
        """
        super().warning(_redact(msg), *(_redact(arg) for arg in args), **kwargs)

    def info(self, msg: Any, *args: Any, **kwargs: Any) -> None:
        """Log at INFO with the message and arguments redacted.

        Args:
            msg: The log message or template.
            *args: Arguments for the template.
            **kwargs: Logging keyword arguments, passed through unchanged.
        """
        super().info(_redact(msg), *(_redact(arg) for arg in args), **kwargs)

    def debug(self, msg: Any, *args: Any, **kwargs: Any) -> None:
        """Log at DEBUG with the message and arguments redacted.

        Args:
            msg: The log message or template.
            *args: Arguments for the template.
            **kwargs: Logging keyword arguments, passed through unchanged.
        """
        super().debug(_redact(msg), *(_redact(arg) for arg in args), **kwargs)

    def exception(self, msg: Any, *args: Any, **kwargs: Any) -> None:
        """Log at ERROR with the traceback, with the message and arguments redacted.

        Args:
            msg: The log message or template. gunicorn may pass an exception object here.
            *args: Arguments for the template.
            **kwargs: Logging keyword arguments such as ``exc_info``, passed through unchanged.
        """
        super().exception(_redact(msg), *(_redact(arg) for arg in args), **kwargs)

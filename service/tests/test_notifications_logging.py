"""Email delivery failures never log the recipient address."""

import logging
from unittest import mock

import pytest

from engage import notifications


@pytest.mark.django_db
def test_failed_delivery_logs_no_recipient(
    caplog: pytest.LogCaptureFixture, django_capture_on_commit_callbacks: object
) -> None:
    """A failing SMTP send logs only the exception class."""
    with (
        mock.patch.object(notifications, "_email_executor") as executor,
        mock.patch.object(
            notifications.EmailMessage, "send", side_effect=ConnectionRefusedError("x@y.edu")
        ),
        caplog.at_level(logging.ERROR, logger=notifications.logger.name),
        django_capture_on_commit_callbacks(execute=True),  # type: ignore[operator]
    ):
        executor.submit.side_effect = lambda fn: fn()
        notifications.queue_email(recipient="learner@campus.edu", subject="Subject", body="Body")
    assert "ConnectionRefusedError" in caplog.text
    assert "learner@campus.edu" not in caplog.text
    assert "x@y.edu" not in caplog.text

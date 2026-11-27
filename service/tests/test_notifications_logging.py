"""Email delivery failures never log the recipient address."""

import logging
from unittest import mock

import pytest

from engage import notifications
from engage.notifications.services import EmailMultiAlternatives, process_next_outbound_email


@pytest.mark.django_db
def test_failed_delivery_logs_no_recipient(caplog: pytest.LogCaptureFixture) -> None:
    """A failing SMTP send logs only the exception class."""
    email = notifications.queue_email(
        recipient="learner@campus.edu",
        subject="Subject",
        body="Body",
    )
    assert email is not None

    with (
        mock.patch.object(
            EmailMultiAlternatives,
            "send",
            side_effect=ConnectionRefusedError("x@y.edu"),
        ),
        caplog.at_level(logging.ERROR, logger=notifications.logger.name),
    ):
        result = process_next_outbound_email("test-worker")

    assert result is not None
    assert "ConnectionRefusedError" in caplog.text
    assert "learner@campus.edu" not in caplog.text
    assert "x@y.edu" not in caplog.text

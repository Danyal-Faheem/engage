"""Adapter registry and factory for LMS connectors."""

from __future__ import annotations

from engage.connectors.models import Connector

from .base import (
    Capability,
    ConnectorAdapter,
    RemoteCourse,
    RemoteEnrollment,
    RemoteGroup,
    RemoteMember,
    RemoteSiteGroup,
    SiteGroupAdapter,
)
from .canvas import CANVAS_ALLOWLIST, CanvasConnectorAdapter
from .lti_nrps import (
    NRPS_DEFAULT_PAGE_LIMIT,
    NRPS_MEDIA_TYPE,
    NRPS_READONLY_SCOPE,
    NRPS_RESPONSE_MAX_BYTES,
    NrpsConnectorAdapter,
    nrps_course_external_id,
)
from .moodle import MOODLE_ALLOWLIST, MOODLE_FUNCTIONS, MoodleConnectorAdapter
from .openedx import OPENEDX_ALLOWLIST, OpenEdxConnectorAdapter


def get_adapter(connector: Connector) -> ConnectorAdapter:
    """Return configured ConnectorAdapter instance for a Connector.

    Args:
        connector: Connector instance.

    Returns:
        ConnectorAdapter instance.

    Raises:
        ValueError: If connector kind is unsupported.
    """
    if connector.kind == Connector.Kind.OPENEDX:
        return OpenEdxConnectorAdapter(connector)
    if connector.kind == Connector.Kind.MOODLE:
        return MoodleConnectorAdapter(connector)
    if connector.kind == Connector.Kind.CANVAS:
        return CanvasConnectorAdapter(connector)
    if connector.kind == Connector.Kind.LTI_NRPS:
        return NrpsConnectorAdapter(connector)
    raise ValueError(f"Unsupported connector kind: {connector.kind}")


__all__ = [
    "CANVAS_ALLOWLIST",
    "CanvasConnectorAdapter",
    "MOODLE_ALLOWLIST",
    "MOODLE_FUNCTIONS",
    "MoodleConnectorAdapter",
    "NRPS_DEFAULT_PAGE_LIMIT",
    "NRPS_MEDIA_TYPE",
    "NRPS_READONLY_SCOPE",
    "NRPS_RESPONSE_MAX_BYTES",
    "NrpsConnectorAdapter",
    "nrps_course_external_id",
    "RemoteSiteGroup",
    "SiteGroupAdapter",
    "OPENEDX_ALLOWLIST",
    "Capability",
    "ConnectorAdapter",
    "OpenEdxConnectorAdapter",
    "RemoteCourse",
    "RemoteEnrollment",
    "RemoteGroup",
    "RemoteMember",
    "get_adapter",
]

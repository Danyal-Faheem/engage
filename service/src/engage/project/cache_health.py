"""DatabaseCache table check shared by ``engage_doctor`` and ``/healthz/?detail=1``."""

from __future__ import annotations

from typing import TypedDict

from django.conf import settings
from django.db import connection

DATABASE_CACHE_BACKEND = "django.core.cache.backends.db.DatabaseCache"


class DatabaseCacheStatus(TypedDict):
    """Result of checking the DatabaseCache table in the default database."""

    table: str
    present: bool


def database_cache_status() -> DatabaseCacheStatus | None:
    """Report whether the DatabaseCache table exists, when DatabaseCache is the default cache.

    Returns:
        ``None`` when the default cache is not a DatabaseCache. Otherwise the configured table name
        and whether that table exists in the default database.
    """
    default_cache = settings.CACHES.get("default", {})
    if str(default_cache.get("BACKEND", "")) != DATABASE_CACHE_BACKEND:
        return None
    table = str(default_cache.get("LOCATION", ""))
    present = table in connection.introspection.table_names()
    return {"table": table, "present": present}

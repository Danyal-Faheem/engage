#!/usr/bin/env python
"""Create the least-privileged Engage database role before migrations."""

from __future__ import annotations

import os
from urllib.parse import unquote, urlparse

import psycopg
from psycopg import sql


def _url_parts(value: str) -> tuple[str, str]:
    """Extract username and database name from a PostgreSQL connection URL.

    Args:
        value: PostgreSQL connection URL string.

    Returns:
        Tuple of (username, database_name).

    Raises:
        ValueError: If URL is missing username or database name.
    """
    parsed = urlparse(value)
    user = unquote(parsed.username or "")
    database = unquote(parsed.path.lstrip("/"))
    if parsed.scheme not in {"postgres", "postgresql"} or not user or not database:
        raise ValueError("database URLs must include a PostgreSQL user and database")
    return user, database


def ensure_role(admin_url: str, app_url: str) -> None:
    """Ensure that the application database role and privileges exist in PostgreSQL.

    Args:
        admin_url: Database administrative connection URL.
        app_url: Application connection URL defining the target role credentials.

    Raises:
        ValueError: If URLs target different databases or identical user accounts.
    """
    admin_user, database = _url_parts(admin_url)
    app_user, app_database = _url_parts(app_url)
    if database != app_database:
        raise ValueError("DATABASE_ADMIN_URL and DATABASE_URL must target the same database")
    if admin_user == app_user:
        raise ValueError("the Engage database role must differ from the bootstrap admin role")

    parsed_admin = urlparse(admin_url)
    maintenance_admin_url = parsed_admin._replace(path="/postgres").geturl()

    # Connect to maintenance database first to ensure target database exists
    try:
        with psycopg.connect(maintenance_admin_url, autocommit=True) as maint_conn:
            db_exists = maint_conn.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (database,)
            ).fetchone()
            if not db_exists:
                maint_conn.execute(
                    sql.SQL("CREATE DATABASE {} OWNER {}").format(
                        sql.Identifier(database),
                        sql.Identifier(admin_user),
                    )
                )
    except Exception:
        # If connecting to /postgres fails, proceed to connect to admin_url directly
        pass

    with psycopg.connect(admin_url, autocommit=True) as connection:
        role = sql.Identifier(app_user)
        password = sql.Literal(unquote(urlparse(app_url).password or ""))
        role_exists = connection.execute(
            "SELECT 1 FROM pg_roles WHERE rolname = %s", (app_user,)
        ).fetchone()
        if role_exists:
            connection.execute(
                sql.SQL(
                    "ALTER ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}"
                ).format(role, password)
            )
        else:
            connection.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}"
                ).format(role, password)
            )

        database_name = sql.Identifier(database)
        connection.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database_name, role)
        )
        connection.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA public TO {}").format(role))
        connection.execute(
            sql.SQL("GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO {}").format(role)
        )
        connection.execute(
            sql.SQL("GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO {}").format(role)
        )


def main() -> None:
    """Execute ensure_role using DATABASE_ADMIN_URL and DATABASE_URL env vars."""
    ensure_role(os.environ["DATABASE_ADMIN_URL"], os.environ["DATABASE_URL"])


if __name__ == "__main__":
    main()

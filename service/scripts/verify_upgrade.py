#!/usr/bin/env python
"""Check that upgrading from the pre-Stage 6 baseline keeps every seeded row.

The baseline checkout is extracted with git archive, migrated into an empty PostgreSQL database,
and seeded with its own demo command. The working tree then migrates the same database. Row
counts must match exactly, and `migrate --check` must pass on the working tree.

The database must be empty, because the script creates the schema and never cleans up. Each side
runs under its own uv environment with PYTHONPATH removed, and the script confirms which engage
package actually ran, so a path leak cannot turn the check into HEAD against HEAD.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

# Last commit before Stage 6 (5c8e0d7^). There is no v0.1.0 tag yet; switch to it once it exists.
BASELINE_SHA: Final = "238bfa6b3a936653df0e522546249ba405320b2f"
REPO_ROOT: Final = Path(__file__).resolve().parents[2]
MARKER: Final = "ENGAGE_UPGRADE_SNAPSHOT="

# Runs inside each checkout with Django loaded. Models are looked up through the app registry, so
# the same snippet reads the baseline models and the working-tree models.
SNAPSHOT_CODE: Final = """
import json
import engage
from django.apps import apps
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder

targets = {
    "users": ("accounts", "User"),
    "organizations": ("organizations", "Organization"),
    "memberships": ("organizations", "Membership"),
    "events": ("events", "Event"),
    "registrations": ("events", "Registration"),
    "attendance": ("events", "Attendance"),
}
counts = {name: apps.get_model(*target).objects.count() for name, target in targets.items()}
connectors = MigrationRecorder(connection).migration_qs.filter(app="connectors").count()
print("ENGAGE_UPGRADE_SNAPSHOT=" + json.dumps({
    "engage_file": engage.__file__,
    "counts": counts,
    "connectors_migrations": connectors,
}))
"""

TABLES_CODE: Final = """
import json
from django.db import connection
print("ENGAGE_UPGRADE_SNAPSHOT=" + json.dumps(connection.introspection.table_names()))
"""


class UpgradeCheckError(Exception):
    """A step of the upgrade check failed. The message is shown to the operator."""


@dataclass(frozen=True)
class Snapshot:
    """What one checkout reports about the database it migrated.

    Attributes:
        engage_file: Path of the engage package that Django imported.
        counts: Row counts for the seeded tables.
        connectors_migrations: Applied migrations for the connectors app.
    """

    engage_file: str
    counts: dict[str, int]
    connectors_migrations: int


def find_count_changes(before: dict[str, int], after: dict[str, int]) -> list[str]:
    """List every row count that differs between the baseline and the upgraded database.

    Args:
        before: Counts taken on the baseline, after its seed.
        after: Counts taken after the working tree migrated the same database.

    Returns:
        One message per changed or missing count. The list is empty when nothing changed.
    """
    return [
        f"{name}: {before.get(name)} before, {after.get(name)} after"
        for name in sorted(before.keys() | after.keys())
        if before.get(name) != after.get(name)
    ]


def _extract_baseline(baseline_sha: str, destination: Path) -> None:
    """Extract a commit's tree into an empty directory.

    Args:
        baseline_sha: Commit to extract.
        destination: Empty directory to extract into.

    Raises:
        UpgradeCheckError: If the commit is missing from the local history.
    """
    try:
        archive = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "archive", "--format=tar", baseline_sha],
            capture_output=True,
            check=True,
        ).stdout
    except subprocess.CalledProcessError as exc:
        raise UpgradeCheckError(
            f"baseline {baseline_sha} is not in this clone; fetch full history (fetch-depth: 0). "
            f"{exc.stderr.decode(errors='replace').strip()}"
        ) from exc
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(destination, filter="data")


def _child_env(database_url: str) -> dict[str, str]:
    """Build the environment for Django commands, without any inherited Python path.

    Args:
        database_url: PostgreSQL URL of the empty database.

    Returns:
        A copy of the current environment with the Django settings the checks need.
    """
    inherited = {"PYTHONPATH", "VIRTUAL_ENV"}
    env = {key: value for key, value in os.environ.items() if key not in inherited}
    env.update(
        DATABASE_URL=database_url,
        DJANGO_DEBUG="1",
        DJANGO_SECRET_KEY="upgrade-check-only-secret",
        ENGAGE_ALLOW_INSECURE_DEV="1",
    )
    # The upgrade encrypts the seeded event check-in PINs, so the working tree needs a usable key.
    # Use the caller's key when one is set; otherwise a throwaway Fernet key for this run only.
    if not env.get("ENGAGE_SECRETS_KEY"):
        env["ENGAGE_SECRETS_KEY"] = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    return env


def _manage(checkout: Path, env: dict[str, str], *args: str) -> str:
    """Run a manage.py command in a checkout under that checkout's own uv environment.

    Args:
        checkout: Root of the checkout to run.
        env: Environment from `_child_env`.
        args: Arguments passed to manage.py.

    Returns:
        Standard output of the command.

    Raises:
        UpgradeCheckError: If the command exits non-zero.
    """
    command = [
        "uv",
        "run",
        "--locked",
        "--project",
        str(checkout),
        "--package",
        "engage-service",
        "python",
        "service/manage.py",
        *args,
    ]
    result = subprocess.run(
        command, cwd=checkout, env=env, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise UpgradeCheckError(
            f"manage.py {' '.join(args)} failed in {checkout} (exit {result.returncode}):\n"
            f"{result.stdout}{result.stderr}"
        )
    return result.stdout


def _marked_json(checkout: Path, env: dict[str, str], code: str) -> object:
    """Run Python inside Django and parse the JSON line it prints after the marker.

    Args:
        checkout: Root of the checkout to run inside.
        env: Environment from `_child_env`.
        code: Python source for `manage.py shell -c`.

    Returns:
        The decoded JSON value.

    Raises:
        UpgradeCheckError: If no marked line is printed.
    """
    output = _manage(checkout, env, "shell", "-c", code)
    for line in output.splitlines():
        if line.startswith(MARKER):
            return json.loads(line.removeprefix(MARKER))
    raise UpgradeCheckError(f"no snapshot printed by {checkout}:\n{output}")


def _snapshot(checkout: Path, env: dict[str, str]) -> Snapshot:
    """Read the row counts and migration state that a checkout sees.

    Args:
        checkout: Root of the checkout to run inside.
        env: Environment from `_child_env`.

    Returns:
        The snapshot reported by that checkout.
    """
    data = _marked_json(checkout, env, SNAPSHOT_CODE)
    if not isinstance(data, dict):
        raise UpgradeCheckError(f"unexpected snapshot from {checkout}: {data!r}")
    counts = data["counts"]
    return Snapshot(
        engage_file=str(data["engage_file"]),
        counts={str(name): int(value) for name, value in counts.items()},
        connectors_migrations=int(data["connectors_migrations"]),
    )


def _require_checkout(snapshot: Snapshot, checkout: Path, *, expect_connectors: bool) -> None:
    """Confirm the snapshot came from the expected code, not from a leaked import path.

    Args:
        snapshot: Snapshot to check.
        checkout: Checkout that should have produced it.
        expect_connectors: True once the connectors app should be migrated.

    Raises:
        UpgradeCheckError: If the engage package is from elsewhere or the migration state is wrong.
    """
    package_root = (checkout / "service" / "src").resolve()
    try:
        Path(snapshot.engage_file).resolve().relative_to(package_root)
    except ValueError as exc:
        raise UpgradeCheckError(
            f"engage imported from {snapshot.engage_file}, not from {package_root}"
        ) from exc
    if expect_connectors and snapshot.connectors_migrations == 0:
        raise UpgradeCheckError("working tree has no applied connectors migrations")
    if not expect_connectors and snapshot.connectors_migrations != 0:
        raise UpgradeCheckError("baseline already has connectors migrations; wrong baseline")


def run_upgrade_check(database_url: str, baseline_sha: str) -> tuple[Snapshot, Snapshot]:
    """Migrate, seed and upgrade one database, then return the counts from both sides.

    Args:
        database_url: PostgreSQL URL of an empty database.
        baseline_sha: Commit to upgrade from.

    Returns:
        The baseline snapshot and the working-tree snapshot.

    Raises:
        UpgradeCheckError: If any step fails or the database is not empty.
    """
    env = _child_env(database_url)
    with tempfile.TemporaryDirectory(prefix="engage-upgrade-") as scratch:
        baseline = Path(scratch) / "baseline"
        baseline.mkdir()
        _extract_baseline(baseline_sha, baseline)

        tables = _marked_json(baseline, env, TABLES_CODE)
        if tables:
            raise UpgradeCheckError(
                f"database is not empty ({len(tables)} tables); use a fresh database"
            )

        _manage(baseline, env, "migrate", "--noinput")
        _manage(baseline, env, "engage_seed_demo", "--flush")
        before = _snapshot(baseline, env)
        _require_checkout(before, baseline, expect_connectors=False)

        _manage(REPO_ROOT, env, "migrate", "--noinput")
        _manage(REPO_ROOT, env, "migrate", "--check")
        after = _snapshot(REPO_ROOT, env)
        _require_checkout(after, REPO_ROOT, expect_connectors=True)
    return before, after


def main(argv: Sequence[str] | None = None) -> int:
    """Run the upgrade check from the command line.

    Args:
        argv: Command-line arguments. Defaults to `sys.argv[1:]`.

    Returns:
        Process exit code: 0 when every seeded count is unchanged, 1 otherwise.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--database-url",
        default=os.environ.get("DATABASE_URL"),
        help="Empty PostgreSQL database URL (default: $DATABASE_URL).",
    )
    parser.add_argument(
        "--baseline",
        default=BASELINE_SHA,
        help="Commit to upgrade from (default: %(default)s).",
    )
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("set --database-url or DATABASE_URL")

    try:
        before, after = run_upgrade_check(args.database_url, args.baseline)
    except UpgradeCheckError as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1

    for name in sorted(before.counts):
        print(f"{name:>14}: {before.counts[name]} -> {after.counts.get(name)}")
    changes = find_count_changes(before.counts, after.counts)
    if changes:
        print("FAILED: seeded rows changed during the upgrade:", file=sys.stderr)
        for change in changes:
            print(f"  {change}", file=sys.stderr)
        return 1
    print("OK: every seeded count is unchanged and migrate --check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python
"""Check that upgrading from the previous release keeps every seeded row.

The baseline is the newest stable release tag before this commit, unless --baseline names another
commit. It is extracted with git archive, migrated into an empty PostgreSQL database, and seeded
with its own demo command. The working tree then migrates the same database. The row count of every
table the baseline has must match exactly, and `migrate --check` must pass on the working tree.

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

REPO_ROOT: Final = Path(__file__).resolve().parents[2]
MARKER: Final = "ENGAGE_UPGRADE_SNAPSHOT="

# Runs inside each checkout with Django loaded. Models are looked up through the app registry, so
# the same snippet reads the baseline models and the working-tree models. Both checkouts share one
# django_migrations table, so only the migrations a checkout has on disk say which code ran.
SNAPSHOT_CODE: Final = """
import json
import engage
from django.apps import apps
from django.db import connection
from django.db.migrations.loader import MigrationLoader

loader = MigrationLoader(connection)
print("ENGAGE_UPGRADE_SNAPSHOT=" + json.dumps({
    "engage_file": engage.__file__,
    "counts": {
        model._meta.label: model._base_manager.count()
        for model in apps.get_models(include_auto_created=True)
        if model.__module__.startswith("engage.")
    },
    "migrations": len(loader.applied_migrations.keys() & loader.disk_migrations.keys()),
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
        counts: Row count of every Engage model.
        migrations: Applied migrations that the checkout has on disk.
    """

    engage_file: str
    counts: dict[str, int]
    migrations: int


def find_count_changes(before: dict[str, int], after: dict[str, int]) -> list[str]:
    """List every baseline row count that differs in the upgraded database.

    A table that only the upgraded side has is new, so it is not compared.

    Args:
        before: Counts taken on the baseline, after its seed.
        after: Counts taken after the working tree migrated the same database.

    Returns:
        One message per changed or missing count. The list is empty when nothing changed.
    """
    return [
        f"{name}: {count} before, {after.get(name)} after"
        for name, count in sorted(before.items())
        if count != after.get(name)
    ]


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run a git command in a repository.

    Args:
        repo: Root of the repository.
        args: Arguments passed to git.

    Returns:
        The finished process, whatever its exit code.
    """
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=False
    )


def find_previous_release(repo: Path = REPO_ROOT) -> str:
    """Find the newest stable release tag before the checked-out commit.

    On a commit that is itself a release, the search starts at its parent, so a release is never
    compared with itself. Pre-release tags have a hyphen, such as v0.1.0-rc.1, and are skipped.

    Args:
        repo: Repository to search.

    Returns:
        The tag name.

    Raises:
        UpgradeCheckError: If no earlier release tag can be reached from the commit.
    """
    describe = ("describe", "--tags", "--abbrev=0", "--match=v*", "--exclude=*-*")
    is_release = _git(repo, *describe, "--exact-match", "HEAD").returncode == 0
    result = _git(repo, *describe, "HEAD^" if is_release else "HEAD")
    if result.returncode != 0:
        raise UpgradeCheckError(
            "no release tag found before this commit. Fetch the full history and the tags: "
            "`git fetch --tags`, with `--unshallow` in a shallow clone, or `fetch-depth: 0` for "
            "actions/checkout. Or name the commit to upgrade from with --baseline. "
            f"git said: {result.stderr.strip()}"
        )
    return result.stdout.strip()


def _extract_baseline(baseline: str, destination: Path) -> None:
    """Extract a commit's tree into an empty directory.

    Args:
        baseline: Commit or tag to extract.
        destination: Empty directory to extract into.

    Raises:
        UpgradeCheckError: If the commit is missing from the local history.
    """
    try:
        archive = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "archive", "--format=tar", baseline],
            capture_output=True,
            check=True,
        ).stdout
    except subprocess.CalledProcessError as exc:
        raise UpgradeCheckError(
            f"baseline {baseline} is not in this clone; fetch full history (fetch-depth: 0). "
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
        migrations=int(data["migrations"]),
    )


def _require_checkout(snapshot: Snapshot, checkout: Path) -> None:
    """Confirm the snapshot came from the expected code, not from a leaked import path.

    Args:
        snapshot: Snapshot to check.
        checkout: Checkout that should have produced it.

    Raises:
        UpgradeCheckError: If the engage package is from elsewhere.
    """
    package_root = (checkout / "service" / "src").resolve()
    try:
        Path(snapshot.engage_file).resolve().relative_to(package_root)
    except ValueError as exc:
        raise UpgradeCheckError(
            f"engage imported from {snapshot.engage_file}, not from {package_root}"
        ) from exc


def require_not_older(before: Snapshot, after: Snapshot) -> None:
    """Confirm the working tree is not older than the baseline, which would test nothing.

    Args:
        before: Snapshot taken by the baseline.
        after: Snapshot taken by the working tree.

    Raises:
        UpgradeCheckError: If the working tree has fewer of the applied migrations.
    """
    if after.migrations < before.migrations:
        raise UpgradeCheckError(
            f"this checkout has {after.migrations} of the applied migrations and the baseline has "
            f"{before.migrations}; the baseline is newer than this checkout"
        )


def run_upgrade_check(database_url: str, baseline_ref: str) -> tuple[Snapshot, Snapshot]:
    """Migrate, seed and upgrade one database, then return the counts from both sides.

    Args:
        database_url: PostgreSQL URL of an empty database.
        baseline_ref: Commit or tag to upgrade from.

    Returns:
        The baseline snapshot and the working-tree snapshot.

    Raises:
        UpgradeCheckError: If any step fails or the database is not empty.
    """
    env = _child_env(database_url)
    with tempfile.TemporaryDirectory(prefix="engage-upgrade-") as scratch:
        baseline = Path(scratch) / "baseline"
        baseline.mkdir()
        _extract_baseline(baseline_ref, baseline)

        tables = _marked_json(baseline, env, TABLES_CODE)
        if tables:
            raise UpgradeCheckError(
                f"database is not empty ({len(tables)} tables); use a fresh database"
            )

        _manage(baseline, env, "migrate", "--noinput")
        _manage(baseline, env, "engage_seed_demo", "--flush")
        before = _snapshot(baseline, env)
        _require_checkout(before, baseline)

        _manage(REPO_ROOT, env, "migrate", "--noinput")
        _manage(REPO_ROOT, env, "migrate", "--check")
        after = _snapshot(REPO_ROOT, env)
        _require_checkout(after, REPO_ROOT)
        require_not_older(before, after)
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
        help="Commit or tag to upgrade from (default: the newest release tag before this commit).",
    )
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("set --database-url or DATABASE_URL")

    try:
        baseline = args.baseline or find_previous_release()
        print(f"Upgrading from {baseline}.", flush=True)
        before, after = run_upgrade_check(args.database_url, baseline)
    except UpgradeCheckError as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1

    for name, count in sorted(before.counts.items()):
        if count:
            print(f"{name:>40}: {count} -> {after.counts.get(name)}")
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

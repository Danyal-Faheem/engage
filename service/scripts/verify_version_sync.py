#!/usr/bin/env python
"""Verify version synchronization across workspace packages and release tags."""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path

SEMVER_PATTERN = re.compile(r"^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?$")


def _extract_module_version(path: Path) -> str:
    """Extract __version__ from a Python module file using AST or regex fallback.

    Args:
        path: Path to the Python module file.

    Returns:
        The extracted version string.

    Raises:
        FileNotFoundError: If the module file does not exist.
        ValueError: If __version__ cannot be found in the module.
    """
    content = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(content, filename=str(path))
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    if (
                        isinstance(target, ast.Name)
                        and target.id == "__version__"
                        and isinstance(stmt.value, ast.Constant)
                        and isinstance(stmt.value.value, str)
                    ):
                        return stmt.value.value
    except Exception:
        pass

    match = re.search(r"^__version__\s*=\s*['\"]([^'\"]+)['\"]", content, re.MULTILINE)
    if match:
        return match.group(1)

    raise ValueError(f"Could not find __version__ in {path}")


def _extract_plugin_release(path: Path) -> str:
    """Extract ``$plugin->release`` from a Moodle plugin ``version.php``.

    Args:
        path: Path to the plugin's ``version.php``.

    Returns:
        The release string.

    Raises:
        FileNotFoundError: If the file does not exist.
        ValueError: If no ``$plugin->release`` assignment is found.
    """
    content = path.read_text(encoding="utf-8")
    match = re.search(
        r"^\s*\$plugin->release\s*=\s*['\"]([^'\"]+)['\"]\s*;", content, re.MULTILINE
    )
    if match:
        return match.group(1)
    raise ValueError(f"Could not find $plugin->release in {path}")


def extract_versions(repo_root: Path) -> dict[str, str]:
    """Extract declared versions across workspace packages and modules.

    Args:
        repo_root: Root directory of the repository workspace.

    Returns:
        Dictionary mapping file paths relative to repo root to their declared version strings.

    Raises:
        FileNotFoundError: If a configuration file is missing.
        KeyError: If a configuration file lacks the required version field.
        ValueError: If the module version cannot be extracted.
    """
    root_pyproject = repo_root / "pyproject.toml"
    service_pyproject = repo_root / "service" / "pyproject.toml"
    tutor_pyproject = repo_root / "tutor-plugin" / "pyproject.toml"
    frontend_package = repo_root / "frontend" / "package.json"
    tutor_init = repo_root / "tutor-plugin" / "tutorengage" / "__init__.py"
    moodle_version = repo_root / "moodle-plugin" / "local_engage" / "version.php"

    root_data = tomllib.loads(root_pyproject.read_text(encoding="utf-8"))
    service_data = tomllib.loads(service_pyproject.read_text(encoding="utf-8"))
    tutor_data = tomllib.loads(tutor_pyproject.read_text(encoding="utf-8"))
    frontend_data = json.loads(frontend_package.read_text(encoding="utf-8"))

    return {
        "pyproject.toml": str(root_data["project"]["version"]),
        "service/pyproject.toml": str(service_data["project"]["version"]),
        "tutor-plugin/pyproject.toml": str(tutor_data["project"]["version"]),
        "frontend/package.json": str(frontend_data["version"]),
        "tutor-plugin/tutorengage/__init__.py": _extract_module_version(tutor_init),
        "moodle-plugin/local_engage/version.php": _extract_plugin_release(moodle_version),
    }


def verify_versions(repo_root: Path, tag: str | None = None) -> list[str]:
    """Verify SemVer compliance and version synchronization across packages and optional tag.

    Args:
        repo_root: Root directory of the repository workspace.
        tag: Optional release tag to verify against (e.g., 'v0.1.0' or '0.1.0').

    Returns:
        List of error descriptions. An empty list indicates all versions are synchronized.
    """
    errors: list[str] = []
    try:
        versions = extract_versions(repo_root)
    except Exception as exc:
        return [f"Failed to extract package versions: {exc}"]

    for path_str, version in versions.items():
        if not SEMVER_PATTERN.match(version):
            errors.append(
                f"Version {version!r} in {path_str} is not a valid Semantic Version (SemVer)."
            )

    version_set = set(versions.values())
    if len(version_set) > 1:
        details = ", ".join(f"{k}={v}" for k, v in versions.items())
        errors.append(f"Version mismatch across packages: {details}")

    if tag is not None:
        tag_version = tag.removeprefix("v")
        if not SEMVER_PATTERN.match(tag_version):
            errors.append(f"Release tag {tag!r} does not contain a valid Semantic Version.")
        else:
            for path_str, version in versions.items():
                if version != tag_version:
                    errors.append(
                        f"Release tag version {tag_version!r} does not match "
                        f"{path_str} version {version!r}."
                    )

    return errors


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for version synchronization verification.

    Args:
        argv: Command-line arguments. Defaults to sys.argv[1:].

    Returns:
        0 if verification succeeds, 1 if any errors are encountered.
    """
    parser = argparse.ArgumentParser(
        description="Verify version synchronization across Engage packages and release tags."
    )
    parser.add_argument(
        "--tag",
        type=str,
        default=None,
        help="Git tag name to verify against (e.g., v0.1.0).",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[2],
        help="Path to repository root.",
    )
    args = parser.parse_args(argv)

    errors = verify_versions(args.repo_root, tag=args.tag)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1

    versions = extract_versions(args.repo_root)
    first_version = next(iter(versions.values()))
    if args.tag:
        print(f"Success: Tag {args.tag} matches synchronized package version {first_version}.")
    else:
        print(f"Success: All package versions synchronized at {first_version}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

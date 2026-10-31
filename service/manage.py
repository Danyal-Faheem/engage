#!/usr/bin/env python
"""Django command-line management entry point for the Engage service."""

import os
import sys
from pathlib import Path


def main() -> None:
    """Run administrative command-line tasks for the Engage service."""
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "engage.project.settings")
    os.environ.setdefault("ENGAGE_BASE_DIR", str(Path(__file__).resolve().parent))
    os.environ.setdefault("DJANGO_DEBUG", "1")
    os.environ.setdefault("DJANGO_SECRET_KEY", "local-development-only")
    from django.core.management import execute_from_command_line

    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()

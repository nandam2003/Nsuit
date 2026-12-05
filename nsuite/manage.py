#!/usr/bin/env python
"""Django's command-line utility for administrative tasks."""
import os
import sys


def main():
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.local")
    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:
        raise ImportError(
            "Couldn't import Django. Activate the venv: "
            "D:\\NSuit\\venv\\Scripts\\Activate.ps1"
        ) from exc
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()

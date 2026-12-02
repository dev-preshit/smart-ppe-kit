#!/usr/bin/env python3
"""Smart PPE web app (S8 demo, NOT in the SRS). See webapp/README.md."""
import os
import sys

if __name__ == "__main__":
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "ppeweb.settings")
    from django.core.management import execute_from_command_line
    execute_from_command_line(sys.argv)

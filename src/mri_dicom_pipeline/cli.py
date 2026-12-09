"""Installed command-line entry point."""
import argparse
import sys

from . import __version__
from .runner import main as run_phase

# cohort (0.9.0) is an optional, read-only companion of select; summarize (0.10.0) an optional companion that
# describes the whole study after convert.
COMMANDS = ("prepare", "convert", "select", "review", "cohort", "summarize")


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description="Study-agnostic DICOM intake, NIfTI conversion and scan selection")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("command", choices=COMMANDS,
                        help="Run COMMAND --help for its options")
    if not args or args[0] not in COMMANDS:
        parser.parse_args(args)
    return run_phase(args[0], args[1:])

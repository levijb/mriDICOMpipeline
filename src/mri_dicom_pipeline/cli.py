"""Installed command-line entry point."""
import argparse
import sys

from . import __version__
from .runner import main as run_phase

# summarize (0.10.0) is an optional companion that describes the whole study after convert, or (0.12.0) a select
# output folder with criteria across visits. cohort (0.9.0 to 0.11.0) became summarize --output-root: it is no
# command any more, and running it exits 2 with one line naming the replacement (runner.COHORT_GONE). export (0.18.0)
# writes a copy of a BIDS root to give away, for a collaborator or the public.
COMMANDS = ("prepare", "convert", "select", "review", "summarize", "export")


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description="Study-agnostic DICOM intake, NIfTI conversion and scan selection")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("command", choices=COMMANDS,
                        help="Run COMMAND --help for its options")
    if args and args[0] == "cohort":
        return run_phase("cohort", args[1:])
    if not args or args[0] not in COMMANDS:
        parser.parse_args(args)
    return run_phase(args[0], args[1:])

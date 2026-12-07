"""The review command (0.7.0): a review sheet for the choices select left to a person, and --apply for the answers.

Read-only toward the project apart from --apply, which appends to the overrides file after a dated backup. It
takes no lock and needs no package beyond the standard library and pydicom.
"""

from __future__ import annotations


def run(cfg, stopper):
    from . import apply, sheet
    return apply.run(cfg, stopper) if cfg.apply else sheet.run(cfg, stopper)

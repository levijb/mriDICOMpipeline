"""The runbook's words for each reason and warning, shown on the review sheet ("Reviewing selection.csv").

Every text here occurs in docs/runbook.md, whitespace aside (a test checks it), so the sheet never words a reason
differently from the runbook. A code without text is shown as the bare code.
"""

from __future__ import annotations

import re

_EVIDENCE = ("headers lack a field the rules or a requirement need (for example `--isotropic` without an "
             "acquisition matrix). Check the scans in `selection_volumes.csv`; `choose` one if it meets your "
             "criteria.")
_MAPS = ("a scanner map (ADC, EADC, minIP, processed SWI, QSM) could not be tied to one source, or two or more "
         "maps of one kind exist and the export holds no scan they could come from. `choose` one.")
_SCANNER = ("`field_strength_unknown` and `manufacturer_unknown` (outcome `review_required`) mean the headers do not "
            "say; check the scanner and run without that option for the session.")

# Reasons of review_required rows (rules.decide_ranked, rules.follow, rules.session_requirement).
REASONS = {
    "repeat_needs_review": "two or more scans of one protocol; `rule_recommendation` is the later one. Look at both "
                           "and choose.",
    "duplicate_copies_differ": "two series hold the same acquisition by their headers (usually an archive copy), but "
                               "their NIfTI files differ in voxels or geometry, or in scaling by more than 1 part in "
                               "100,000, or one could not be read (the log names its volume ID). Open both scans and "
                               "`choose` one. Series with identical parameters can be different reconstructions "
                               "rather than copies (seen on GE SWI and DWI, and once on Philips DWI), so open both "
                               "before choosing.",
    "duplicate_series": "only with `\"duplicate_policy\": \"review\"` in the profile, which sends every duplicate copy "
                        "to review; choose either.",
    "order_unreliable": "Repeats whose order is unreliable (times less than a second apart, or times and series "
                        "numbers in different orders) still go to review.",
    "unresolved_tie": "the best candidates are equal on every ranking component, and are neither copies of one "
                      "acquisition nor repeats of one protocol (their family, orientation, sequence parameters or "
                      "voxel size differ). Open them and `choose` one.",
    "undecidable_missing_field": "the best candidates tie on every ranking component the headers give for all "
                                 "eligible candidates; a component unknown for any of them (for example the native "
                                 "voxel size without an acquisition matrix) was left out, and they are neither "
                                 "copies nor repeats of one protocol. Open them and `choose` one.",
    "derived_unlinked": _MAPS,
    "parent_review": _MAPS,
    "multiple_derived_for_source": _MAPS,
    "contrast_unknown": "the T1 may be postcontrast. No bolus time, agent tag or description word says, and timing "
                        "against the post-contrast series did not decide: time and series number disagree, the scan "
                        "lies less than 5 minutes before the first post series, or the exam does not name its post "
                        "series. Open it and `choose` or `exclude`.",
    "label_parameter_conflict": "the description and the sequence parameters disagree, for example a FLAIR described "
                                "as T1. A \"T1 FLAIR\" (selected as the T1) and a dark-fluid SPACE labelled T2 "
                                "(selected as the FLAIR) are no conflict.",
    "orphan_phase": "phase images did not group with the magnitude images.",
    "override_stale": "an override names a candidate that no longer exists (its files changed), or a `none` row's "
                      "role has an eligible candidate its `seen_candidates` does not list (it appeared after the "
                      "review); update or remove the row.",
    "metadata_unavailable": _EVIDENCE, "mixed_series": _EVIDENCE, "role_conflict": _EVIDENCE,
    "multiple_outputs_same_series": _EVIDENCE, "phase_only": _EVIDENCE, "no_gradient_table": _EVIDENCE,
    "gradient_mismatch": _EVIDENCE, "native_unknown": _EVIDENCE,
    "field_strength_unknown": _SCANNER,
    "manufacturer_unknown": _SCANNER,
}
# Reasons of the other outcomes. A review_required row lists them only as counts beside an evidence reason, for
# example postcontrast(1) metadata_unavailable(1); they are shown as codes.
CODE_ONLY = frozenset({
    "excluded_by_reviewer", "b0_only", "not_a_volume", "slice_count_mismatch", "uneven_spacing", "postcontrast",
    "precontrast", "partial_coverage", "not_3d", "not_isotropic", "voxel_too_large", "too_few_directions",
    "too_coarse", "slice_gap", "family_not_enabled", "fallback_only", "source_not_selected", "field_strength",
    "manufacturer"})
# Warnings the sheet can spot-check (--warnings), in the runbook's words. Every text must occur in the runbook.
WARNINGS = {
    "contrast_timing_unconfirmed": (
        "the scan is precontrast by timing only, in an exam whose post-contrast series do not all say \"post\" in "
        "their description (or whose scan says so itself).",
        "Open each flagged scan and confirm it is precontrast; `exclude` it otherwise."),
    "contrast_by_timing": ("precontrast or postcontrast by timing (`contrast_evidence` `timing`, or `time_order` when "
                           "time alone decided).",),
    "contrast_tag_name_disagree": (
        "the contrast tags of a scan (an agent, or the time of the bolus) say one thing and its name the other, for "
        "example an agent on a `T1 W/O CONTRAST`. The tags decided.",
        "Open each flagged scan, and `exclude` one that is filed under the wrong role."),
    "burned_in_text_set_aside": (
        "a volume marked `burned_in_text` is named like a scan of this role and was not compared with the others.",
        "Look at it, because a real scan can be marked by mistake."),
    "family_by_label": ("a T1 SPACE or CUBE, a 2D T1 gradient echo or a GE CUBE FLAIR with a short inversion time, "
                        "taken by its label within the stated parameter ranges; always `selected_fallback`.",),
}
SESSION_REASONS = frozenset({"field_strength_unknown", "manufacturer_unknown"})
CONTRAST_CODES = frozenset({"contrast_unknown", "contrast_timing_unconfirmed", "contrast_by_timing",
                            "contrast_tag_name_disagree"})
_COUNT = re.compile(r"^([a-z0-9_]+)\((\d+)\)$")


def code_of(item):
    """The code of a reason as the reports give it: metadata_unavailable(2) -> metadata_unavailable."""
    m = _COUNT.match(item)
    return m[1] if m else item


def reason_text(item):
    return REASONS.get(code_of(item), "")


def warning_text(code):
    return " ".join(WARNINGS.get(code, ()))

"""Regression cases for the findings fixed in phase 4: R4-F-019, R4-F-020, R4-F-021, R4-F-028, R4-F-029, R4-F-034.

Cases and expected values: expected/catalog/regression.json, written by the testing agent from R4_FINDINGS.md and the
owner's decisions, and added with the owner's approval (2026-11-25, 2026-11-26). Every case fails at the code under
test (4d8a362) except REG-F034: its defect came with the R4-F-016 change, so it passes at 4d8a362, fails at 632b047 and
passes once fixed. The exams run with the tier 2 converter, as in test_publish.py, so CI's test jobs run them too.

regression.json is not in helpers.catalog.CATALOG_FILES, so the existing catalog tests keep their parameters.
"""

from __future__ import annotations

import os

import pytest

from helpers import catalog, e2e

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

CAT = "regression"
EXAMS = {e["id"]: e for e in catalog.load_file(CAT)["exams"]}
GENERIC = ("R-IDN-1", "R-IDN-3", "R-IDN-4", "R-IDN-6", "R-LNK-1", "R-RNK-3", "R-RNK-6", "R-REV-3")
SELECTION_CASES = [(eid, req) for eid, e in EXAMS.items() for req in e["expected"] if req in GENERIC]
BIDS_CASES = [eid for eid, e in EXAMS.items() if "BIDS-EXPORT" in e["expected"]]
NO_FALLBACK_CASES = [eid for eid, e in EXAMS.items() if "NO-FALLBACK" in e["expected"]]


def _visit(exam):
    """(subject, visit label, BIDS file-name prefix) of the exam's only visit."""
    subject, label = exam["roster_rows"][0][0], exam["sessions"][0]["label"]
    return subject, label, f"sub-{subject}_ses-{label}"


def write_override(conv, exam, path):
    """selection_overrides.csv choosing, for the expected role, the acquisition that holds the named series; its ID
    comes from the exam's report-only run. Written outside the project, so the shared exam stays unchanged."""
    want = exam["expected"]["BIDS-EXPORT"]["outcome"]["override"]
    run = conv.standard()[0]
    ids = {r["acquisition_id"] for r in e2e.rows_for(run, want["choose"])}
    if len(ids) != 1 or "" in ids:
        raise AssertionError(f"series {want['choose']}: acquisition ids {sorted(ids)}")
    subject, label, _prefix = _visit(exam)
    with open(path, "w", newline="", encoding="utf-8") as f:
        f.write(f"subject_id,session,role,action,candidate_id\n{subject},{label},{want['role']},choose,{ids.pop()}\n")


def bids_problems(conv, exam, out, overrides=None):
    """Problems of `select --bids --publish` into out against the exam's BIDS-EXPORT expectation: the exit code, the
    published visit, each listed volume's export status, reason and path (and the file), and the volumes that must not
    be exported."""
    want = exam["expected"]["BIDS-EXPORT"]["outcome"]
    args = ["--bids", "--publish"] + (["--overrides", str(overrides)] if overrides else [])
    run = conv.select(out, *args)
    subject, label, prefix = _visit(exam)
    visit = os.path.join(str(out), f"sub-{subject}", f"ses-{label}")
    problems = []
    if run.code != want["exit_code"]:
        problems.append(f"exit code {run.code}, expected {want['exit_code']}")
    if not os.path.exists(os.path.join(visit, ".selection.json")):
        problems.append("the visit was not published")
    for sel, (status, reason, path) in want.get("exports", {}).items():
        expected = (status, reason, path.replace("{P}", prefix))
        rows = e2e.rows_for(run, sel)
        if not rows:
            problems.append(f"{sel}: no report row")
        for r in rows:
            got = (r["export_status"], r["export_reason"], r["selected_path"])
            if got != expected:
                problems.append(f"{sel}: export {got}, expected {expected}")
            elif expected[2] and not os.path.exists(os.path.join(visit, *expected[2].split("/"))):
                problems.append(f"{sel}: {expected[2]} is not in the visit folder")
    for sel in want.get("not_exported", []):
        exported = [r["selected_path"] for r in e2e.rows_for(run, sel) if r["selected_path"]]
        if exported:
            problems.append(f"{sel}: exported as {exported}")
    return problems


def no_fallback_problems(conv, exam, out):
    """Problems of `select --no-fallback` against the exam's NO-FALLBACK decisions."""
    run = conv.select(out, "--no-fallback")
    return e2e.check_decisions(run, exam["expected"]["NO-FALLBACK"]["outcome"]["decisions"])


def test_r4_fix_every_expectation_is_checked():
    """No expectation in regression.json is left without a check."""
    handled = set(GENERIC) | {"BIDS-EXPORT", "NO-FALLBACK"}
    unhandled = {eid: sorted(set(e["expected"]) - handled) for eid, e in EXAMS.items() if set(e["expected"]) - handled}
    assert not unhandled, unhandled


@pytest.mark.parametrize("exam_id,req", SELECTION_CASES, ids=lambda x: str(x))
def test_r4_fix_selection(fake_exam, exam_id, req):
    """The exam's report-only, --extras and --publish runs against one requirement key (helpers.e2e.check_key)."""
    problems = fake_exam(CAT, exam_id).check(req)
    assert not problems, problems


@pytest.mark.parametrize("exam_id", BIDS_CASES)
def test_r4_fix_bids_export(fake_exam, tmp_path, exam_id):
    conv, exam = fake_exam(CAT, exam_id), EXAMS[exam_id]
    overrides = None
    if "override" in exam["expected"]["BIDS-EXPORT"]["outcome"]:
        overrides = tmp_path / "selection_overrides.csv"
        write_override(conv, exam, overrides)
    problems = bids_problems(conv, exam, tmp_path / "BIDS", overrides)
    assert not problems, problems


@pytest.mark.parametrize("exam_id", NO_FALLBACK_CASES)
def test_r4_fix_no_fallback(fake_exam, tmp_path, exam_id):
    problems = no_fallback_problems(fake_exam(CAT, exam_id), EXAMS[exam_id], tmp_path / "Selected")
    assert not problems, problems

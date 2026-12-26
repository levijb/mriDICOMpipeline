"""Command-line options and storage-root configuration."""

from __future__ import annotations

import argparse
from datetime import datetime
import os
from pathlib import Path
import re
import uuid

from . import __version__, fsutil, roster


SCHEMA_VERSION = 3


def config_parser(phase):
    if phase == "review":
        return review_parser()
    if phase == "summarize":
        return summarize_parser()
    if phase == "export":
        return export_parser()
    p = argparse.ArgumentParser(description={"prepare": "Sort, extract and cache DICOM ZIPs",
                                             "convert": "Convert prepared sessions with parallel subjects on one node",
                                             "select": "Choose one acquisition per modality folder for each converted "
                                                       "session"}[phase])
    p.add_argument("--project-root", type=Path, default=Path.cwd(), help="Study data directory; default: current working directory")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--reference-csv", type=Path, help="Session reference; default: PROJECT_ROOT/sessions.csv")
    p.add_argument("--subject-column", default="subject_id", help="Subject ID column in the reference CSV (default: subject_id)")
    p.add_argument("--date-column", default="scan_date", help="Acquisition date column in the reference CSV (default: scan_date)")
    p.add_argument("--report-root", type=Path)
    p.add_argument("--dry-run", action="store_true", help="Plan only: no project writes or converter calls; hashes files only when combined with --audit")
    p.add_argument("--audit", action="store_true", help="Explicitly hash cached outputs; prepare also re-hashes canonical ZIPs; deliberately slower")
    p.add_argument("--session", action="append", metavar="SUBJECT/SESSION", help="Limit work to this session; repeatable")
    if phase != "select":
        p.add_argument("--workers", type=int)
        p.add_argument("--limit", type=int, help="Maximum new/changed sessions to process, after cache checks")
        p.add_argument("--retry-failed", action="store_true", help="Retry unchanged failed/partial work")
        p.add_argument("--allow-unlisted-dates", action="store_true", help="Allow known IDs with dates absent from the reference")
    if phase == "prepare":
        p.add_argument("--input-root", type=Path, help="DicomUploads root (contains Uploads and SubjectsSorted)")
        p.add_argument("--output-root", type=Path, help="DicomExtracted root")
        p.add_argument("--force-reextract", action="store_true")
        p.add_argument("--accept-multi-study", action="append", metavar="SUBJECT/SESSION",
                       help="Accept this session's ZIP although it holds more than one study; repeatable")
        p.add_argument("--accept-date-mismatch", action="append", metavar="SUBJECT/SESSION",
                       help="Accept this session's ZIP although its DICOM StudyDate is more than --date-tolerance days "
                            "from the ZIP-name date; repeatable")
        p.add_argument("--date-tolerance", type=int, default=2, metavar="DAYS",
                       help="Largest gap in days between the DICOM StudyDate and the session date that only warns; "
                            "a larger gap holds the ZIP, and an unnamed ZIP takes a listed date this close "
                            "(default 2)")
    elif phase == "convert":
        p.add_argument("--dicom-root", type=Path, help="DicomExtracted root")
        p.add_argument("--output-root", type=Path, help="Niftis root")
        p.add_argument("--staging-root", type=Path, help="Optional node-local scratch; default is project/.work")
        p.add_argument("--dcm2niix-bin", default="dcm2niix")
        p.add_argument("--timeout", type=int, default=14400, help="Seconds per session")
        p.add_argument("--force-reconvert", action="store_true")
        p.add_argument("--accept-partial", action="append", metavar="SUBJECT/SESSION",
                       help="After reviewing its issue, publish this session although some of its conversion "
                            "failed; the errors are recorded; repeatable")
    else:
        p.add_argument("--dicom-root", type=Path, help="DicomExtracted root")
        p.add_argument("--nifti-root", type=Path, help="Niftis root (read only)")
        p.add_argument("--output-root", type=Path,
                       help="Folder for the selection reports and, with --publish, the selected sessions; "
                            "default: PROJECT_ROOT/Selected, or PROJECT_ROOT/BIDS with --bids")
        p.add_argument("--subjects", type=Path, metavar="CSV",
                       help="Only select sessions of subjects listed in this CSV (column --subject-column)")
        p.add_argument("--profile", type=Path, help="JSON profile merged over the built-in selection profile")
        p.add_argument("--overrides", type=Path,
                       help="Reviewer decisions; default: PROJECT_ROOT/selection_overrides.csv if present")
        p.add_argument("--publish", action="store_true",
                       help="Also copy the selected sessions into the output root")
        p.add_argument("--modalities", metavar="LIST",
                       help="Comma-separated folders to select and copy, for example T1,FLAIR; default: all")
        p.add_argument("--extras", action="store_true",
                       help="Also copy the scans that were not selected, into OTHER/<modality>/")
        p.add_argument("--complete-only", action="store_true",
                       help="Publish a session only when every modality in --modalities has a selection")
        p.add_argument("--3d-only", dest="three_d_only", action="store_true",
                       help="Only 3D scans for T1, T1_POST, T2, FLAIR, SWI, QSM and GRE")
        p.add_argument("--isotropic", action="store_true",
                       help="Only scans whose native voxel sides are within 20%% of each other")
        p.add_argument("--max-voxel-mm", type=float, metavar="MM",
                       help="Only scans whose every native voxel side is at most MM, for example 1.2")
        p.add_argument("--min-directions", type=int, metavar="N",
                       help="Only diffusion scans with at least N directions in one shell, for example 30")
        p.add_argument("--no-fallback", action="store_true",
                       help="Only scans in a preferred tier (no 2D T1, no FLAIR or T2 thicker than 3 mm)")
        p.add_argument("--field-strength", metavar="LIST",
                       help="Only sessions from scanners of these field strengths in tesla, for example 3 or 1.5,3")
        p.add_argument("--manufacturer", metavar="LIST",
                       help="Only sessions from these manufacturers, for example GE or GE,SIEMENS")
        p.add_argument("--bids", action="store_true",
                       help="Name and arrange the selection as a BIDS dataset instead of the Selected/ layout; "
                            "--publish copies the files")
        p.add_argument("--bids-contrast-agent", metavar="AGENT", type=str.lower,
                       help="With --bids: the contrast agent of post-contrast T1w files (ce-AGENT), for example "
                            "gadolinium; default: the agent the BIDS root recorded, else unknown")
    return p


def review_parser():
    p = argparse.ArgumentParser(
        description="Write a review sheet for the choices select left to a person (a page per choice, with images, "
                    "and decisions.csv to fill in), or append a filled decisions.csv to the overrides file")
    p.add_argument("--project-root", type=Path, help="Study data directory; default: current working directory")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--selection-root", type=Path,
                   help="The select output folder holding selection.csv and selection_volumes.csv; "
                        "default: PROJECT_ROOT/Selected")
    p.add_argument("--review-root", type=Path,
                   help="Folder for review sheets; each run writes a new <date_time> folder in it; "
                        "default: REPORT_ROOT/review")
    p.add_argument("--roles", metavar="LIST", help="Only these roles, for example T1,FLAIR")
    p.add_argument("--warnings", metavar="LIST",
                   help="Also selected rows that carry any of these warnings, as spot-checks, for example "
                        "contrast_timing_unconfirmed,family_by_label")
    p.add_argument("--session", action="append", metavar="SUBJECT/SESSION",
                   help="Only the visit of this session; repeatable")
    p.add_argument("--overrides", type=Path,
                   help="The reviewers' overrides file; default: PROJECT_ROOT/selection_overrides.csv, and with "
                        "--apply the file the sheet recorded")
    p.add_argument("--report-root", type=Path, help="Reports folder with the select cache; default: PROJECT_ROOT/Reports")
    p.add_argument("--nifti-root", type=Path, help="Niftis root (read only)")
    p.add_argument("--dicom-root", type=Path, help="DicomExtracted root (read only)")
    p.add_argument("--dry-run", action="store_true",
                   help="Count the rows, candidates and images (with --apply: check and show what would be "
                        "appended); write nothing")
    p.add_argument("--apply", type=Path, metavar="FILE",
                   help="Check a sheet's filled decisions.csv and append its decided lines to the overrides file, "
                        "after a dated backup")
    return p


# summarize's options named for visits until 0.23.0 (0.24.0: a session is one subject's scans on one date): the old
# names keep working, with the same meaning and destination, and are left out of --help.
OLD_SUMMARIZE_OPTIONS = {"--visits-from": "--sessions-from", "--visits-to": "--sessions-to",
                         "--min-visits": "--min-sessions"}
DATA_NAME_MOST = 60


def summarize_parser():
    p = argparse.ArgumentParser(
        description="Describe a data set with plots: by default every converted session of the study (one subject's "
                    "scans on one date), after convert (the modalities, scan quality, protocols, years and scanners; "
                    "needs no select and chooses nothing; writes select's header cache), or with --output-root the "
                    "scans a select run chose. With criteria (--require, --min-sessions, --min-interval, "
                    "--max-interval, --min-span), also count the subjects and sessions that meet them across time, "
                    "for example two 3D T1 sessions about a year apart, and write the subject list that select "
                    "--publish --subjects takes. Writes one new folder, REPORT_ROOT/summary/<date_time>/ or "
                    "OUTPUT_ROOT/summary/<date_time>/: counts, plots and their tables, and in data/ the rows behind "
                    "them as CSV files, with subject IDs and session dates")
    p.add_argument("--project-root", type=Path, help="Study data directory; default: current working directory")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--output-root", type=Path,
                   help="A select output folder (holding selection.csv and selection_run.json): describe the scans "
                        "select chose there, not the master data")
    p.add_argument("--report-root", type=Path,
                   help="Reports folder with the pipeline state and select's header cache (with --output-root, read "
                        "only for run_history.csv); default: PROJECT_ROOT/Reports")
    p.add_argument("--dicom-root", type=Path, help="DicomExtracted root (read only; not with --output-root)")
    p.add_argument("--nifti-root", type=Path, help="Niftis root (read only; not with --output-root)")
    p.add_argument("--summary-root", type=Path,
                   help="Folder for summaries; each run writes a new <date_time> folder in it; default: "
                        "REPORT_ROOT/summary, or OUTPUT_ROOT/summary with --output-root")
    p.add_argument("--modalities", metavar="LIST",
                   help="Modalities of the per-modality text and plots, and (the first 4) the timeline cells, for "
                        "example T1,FLAIR,DWI, or all (every modality present but LOCALIZER, unless named); default: "
                        "T1,FLAIR,T2,DWI,SWI,QSM and the required modalities, with timeline cells for the required "
                        "modalities, else T1,FLAIR")
    p.add_argument("--sessions-from", dest="visits_from", metavar="DATE",
                   help="Describe only sessions on or after this date (YYYYMMDD)")
    p.add_argument("--sessions-to", dest="visits_to", metavar="DATE",
                   help="Describe only sessions on or before this date (YYYYMMDD)")
    p.add_argument("--visits-from", dest="visits_from", help=argparse.SUPPRESS)  # the old names (OLD_SUMMARIZE_OPTIONS)
    p.add_argument("--visits-to", dest="visits_to", help=argparse.SUPPRESS)
    p.add_argument("--data-name", metavar="NAME",
                   help=f"The data set's name in the Included line of the summary and of every plot, 1 to "
                        f"{DATA_NAME_MOST} printable ASCII characters; default: All data, or with --output-root the "
                        "folder's name followed by cohort")
    p.add_argument("--reference-csv", type=Path, metavar="CSV",
                   help="The study's list of MRI sessions, as prepare reads it, for the timeline of the listed "
                        "sessions not processed yet (not with --output-root); default: PROJECT_ROOT/sessions.csv")
    p.add_argument("--reference-subject-column", metavar="COL",
                   help="Its subject ID column, as prepare's --subject-column (default: subject_id)")
    p.add_argument("--reference-date-column", metavar="COL",
                   help="Its date column, as prepare's --date-column (default: scan_date)")
    p.add_argument("--no-image-check", action="store_true",
                   help="Skip the image check of the master data: the numbers measured on each scan's image (noise, "
                        "signal in the air, the head at the image's edge, a dark slice) and data/flagged_scans.csv, "
                        "the scans unusual for their scan type, 2D or 3D, and field strength")
    p.add_argument("--workers", type=int, metavar="N",
                   help="Uploads whose images the image check measures at once (not with --output-root); default: "
                        "min(4, SLURM_CPUS_PER_TASK), or 1 outside Slurm")
    p.add_argument("--no-plots", action="store_true", help="Write the text and the plots' tables, but draw no plot")
    p.add_argument("--no-data", action="store_true",
                   help="Leave out data/, the CSV files with subject IDs and session dates; the folder then holds "
                        "counts only")
    p.add_argument("--dry-run", action="store_true",
                   help="Print the summary; write nothing (no cache entry, no folder, no history row) and take no lock")
    c = p.add_argument_group(
        "criteria across sessions",
        "Any of these adds each subject's qualifying chain, the result, its plots and data/qualifying_subjects.csv")
    c.add_argument("--require", metavar="LIST",
                   help="Modalities a qualifying session needs, for example T1,FLAIR; default: none on the master "
                        "data, the modalities select listed with --output-root")
    c.add_argument("--min-sessions", dest="min_visits", type=int, metavar="N",
                   help="Qualifying sessions a subject needs in one chain (1 when only other criteria are given)")
    c.add_argument("--min-visits", dest="min_visits", type=int, help=argparse.SUPPRESS)  # the old name
    c.add_argument("--min-interval", metavar="DURATION",
                   help="Shortest gap between consecutive sessions of the chain, for example 9m (d, w, m or y)")
    c.add_argument("--max-interval", metavar="DURATION",
                   help="Longest gap between consecutive sessions of the chain, for example 15m")
    c.add_argument("--min-span", metavar="DURATION", help="Shortest time from the chain's first to last session, "
                                                          "for example 5y")
    m = p.add_argument_group(
        "an outside measure (--measure)",
        "Match the tests of a CSV (a subject, a date and a value per row, for example a cognitive score) to the MRI "
        "sessions: a summary block, a plot per scan set and per minimum span, and in data/ the matched rows and in "
        "plots/ a timeline. The file and these options are checked before any header is read")
    m.add_argument("--measure", type=Path, metavar="CSV", help="The CSV of tests; turns the matching on")
    m.add_argument("--measure-column", metavar="COL", help="The column that holds the test's value (required)")
    m.add_argument("--measure-subject-column", metavar="COL", help="The subject ID column (default: subject_id)")
    m.add_argument("--measure-date-column", metavar="COL", help="The test date column (default: date)")
    m.add_argument("--measure-date-order", choices=("mdy", "dmy"),
                   help="Read dates written with the day and month (M/D/YYYY or D/M/YYYY, as Excel saves them) month "
                        "first or day first; without it, only year-first dates (YYYY-MM-DD, YYYYMMDD) are read")
    m.add_argument("--measure-name", metavar="NAME",
                   help="The test's name in the summary and the plots (default: the value column's name)")
    m.add_argument("--measure-windows", metavar="DAYS",
                   help="How close a test must be to an MRI session, in whole days; the first is the main window "
                        "(default: 90,180)")
    m.add_argument("--measure-side", choices=("either", "before", "after"),
                   help="either (default); before: the test on or before the MRI; after: on or after it")
    m.add_argument("--measure-min-years", metavar="YEARS",
                   help="Minimum spans between the two MRI sessions, in years (default: 3,5)")
    m.add_argument("--measure-sets", metavar="LIST",
                   help="The scan sets: t1 (3D T1), t1_flair (3D T1 + FLAIR), t1_flair_t2, t1_flair_swi, t1_flair_dwi, "
                        "t1_flair_qsm and t1_flair_t1post (3D T1 + FLAIR + T2, SWI, DWI, QSM or T1_POST) (default: all "
                        "seven)")
    return p


def export_parser():
    p = argparse.ArgumentParser(
        description="Write a copy of a BIDS root made by select --bids --publish to give away: NIfTI files with their "
                    "header text cleared, new tables, sessions numbered ses-01, ses-02, ... and no hidden file. "
                    "--mode dua is for a collaborator under a data use agreement (a limited data set: exact dates, "
                    "the study codes or with --renumber new labels); --mode public is de-identified (no date, new "
                    "labels, ages of 90 or more written as 90) and defaced. A leak check reads every file written "
                    "before the folder is put in place. A defaced export then waits: its sessions are on contact "
                    "sheets, or flagged with their full QC pages, and --approve releases it once every sheet and "
                    "flagged page is approved. A private report folder, REPORT_ROOT/export/<date_time>/, maps each "
                    "file to its source",
        epilog="Exit codes: 0 released, or waiting for its QC approval, approved or discarded; 1 nothing released: "
               "the leak check found something, or every scan was left out; 2 refused or failed; 130 and 143 stopped")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--mode", choices=("dua", "public"),
                   help="dua: a collaborator under a data use agreement; public: de-identified (Safe Harbor) and "
                        "defaced (required)")
    p.add_argument("--bids-root", type=Path, metavar="DIR",
                   help="The BIDS root select --bids --publish made (read only; required); only the visits of its "
                        "current selection are exported")
    p.add_argument("--output", type=Path, metavar="DIR",
                   help="The folder to write: it must not exist, or be empty (required)")
    p.add_argument("--name", help="The dataset's Name in dataset_description.json; default 'MRI <modalities>, "
                                  "collaborator release <N>' (dua) or 'MRI <modalities>, public release <N>', N one "
                                  "more than this report root's earlier releases of the mode")
    p.add_argument("--project-root", type=Path, help="Study data directory; default: current working directory")
    p.add_argument("--report-root", type=Path,
                   help="Reports folder; the private report goes in REPORT_ROOT/export/; default: PROJECT_ROOT/Reports")
    p.add_argument("--dry-run", action="store_true",
                   help="Check every input and print the counts; write nothing and take no lock")
    p.add_argument("--renumber", action="store_true",
                   help="With --mode dua: new subject labels (sub-001, ...) instead of the study codes; public mode "
                        "always renumbers")
    p.add_argument("--key", type=Path, metavar="FILE",
                   help="The private CSV that maps study codes to the new labels (study_code,export_label): read when "
                        "it exists, so each subject keeps its label, and written after the export; needed with "
                        "--renumber and in public mode")
    p.add_argument("--deface", action="store_true",
                   help="With --mode dua: deface every scan; public mode always defaces")
    p.add_argument("--workers", type=int, metavar="N",
                   help="Visits copied at once; default: min(4, SLURM_CPUS_PER_TASK), or 1 outside Slurm")
    p.add_argument("--subjects", type=Path, metavar="CSV",
                   help="Only export the subjects listed in this CSV (column --subject-column), as select does")
    p.add_argument("--subject-column", metavar="COL", help="The subject ID column of --subjects (default: subject_id)")
    q = p.add_argument_group("QC approval (defaced exports)",
                             "A defaced export waits in .awaiting_qc_<name> beside --output. Its sessions are on "
                             "contact sheets, or flagged with their full QC pages (qc/ in the private report). With "
                             "--approve, --reject, --discard, --qc-sheets or --qc-status, give --report-root or "
                             "--project-root as the export had it, and only the options named here")
    q.add_argument("--approve", metavar="RUN_ID",
                   help="With --sheet or --page: record that one contact sheet or flagged page passed. Alone: release "
                        "a waiting export once every sheet and flagged page passed: check it against its manifest, put "
                        "it in place, write the key and record the approval. Needs --approved-by")
    q.add_argument("--approved-by", metavar="NAME", help="Who looked at the QC (kept in the private report)")
    q.add_argument("--reject", metavar="RUN_ID",
                   help="With --sheet or --page and --reason: record that a contact sheet or flagged page failed. A "
                        "rejection is final: discard the run, fix it and build again")
    q.add_argument("--sheet", type=int, metavar="N", help="The contact sheet a decision is about")
    q.add_argument("--page", metavar="LABEL",
                   help="The flagged session a decision is about, by its export label (sub-001/ses-01)")
    q.add_argument("--reason", metavar="TEXT", help="Why a sheet or page failed (with --reject)")
    q.add_argument("--rejected-by", metavar="NAME", help="Who rejected it (with --reject; default: the login name)")
    q.add_argument("--qc-sheets", metavar="RUN_ID",
                   help="Make a waiting export's contact sheets and flagged pages: again, or for the first time for "
                        "one built by 0.25.0 or 0.26.0; reads its report and its waiting folder and writes only into "
                        "the report (--workers files at once)")
    q.add_argument("--qc-status", metavar="RUN_ID",
                   help="Print how many contact sheets and flagged pages are approved, rejected and waiting")
    q.add_argument("--discard", metavar="RUN_ID", help="Remove a waiting export; the key stays as it is")
    q.add_argument("--withhold", type=Path, metavar="CSV",
                   help="Leave out the scans listed in this CSV's column export_name, by their names in "
                        "--withhold-run's files.csv (its export column)")
    q.add_argument("--withhold-run", metavar="RUN_ID",
                   help="The run whose names --withhold lists: a discarded run's labels are drawn again, so its names "
                        "mean nothing without it")
    d = p.add_argument_group("demographics (--demographics)",
                             "Sex for participants.tsv and each session's age; only the rows of exported subjects are "
                             "used")
    d.add_argument("--demographics", type=Path, metavar="CSV", help="A CSV with a row per subject")
    d.add_argument("--demographics-subject-column", metavar="COL",
                   help="The subject ID column (default: subject_id)")
    d.add_argument("--sex-column", metavar="COL",
                   help="The sex column (required): male, female, other or unknown, or M, F, O, U")
    d.add_argument("--birth-date-column", metavar="COL", help="The birth date column; or --age-column")
    d.add_argument("--age-column", metavar="COL", help="An age in years, with --age-date-column, the date it was "
                                                       "recorded on")
    d.add_argument("--age-date-column", metavar="COL", help="The date of --age-column's age")
    d.add_argument("--demographics-date-order", choices=("mdy", "dmy"),
                   help="Read dates written with the day and month (M/D/YYYY or D/M/YYYY) month first or day first")
    m = p.add_argument_group("an outside measure (--measure)",
                             "The tests of exported subjects, in measures/<name>.tsv (one row per test) and "
                             "phenotype/<name>.tsv (one row per subject)")
    m.add_argument("--measure", type=Path, metavar="CSV",
                   help="The CSV of tests: a subject, a date and a value per row")
    m.add_argument("--measure-column", metavar="COL", help="The column that holds the test's value (required)")
    m.add_argument("--measure-name", metavar="NAME",
                   help="The file name of the tables (required): letters, digits, - and _")
    m.add_argument("--measure-subject-column", metavar="COL", help="The subject ID column (default: subject_id)")
    m.add_argument("--measure-date-column", metavar="COL", help="The test date column (default: date)")
    m.add_argument("--measure-date-order", choices=("mdy", "dmy"),
                   help="Read dates written with the day and month (M/D/YYYY or D/M/YYYY) month first or day first")
    return p


DEMOGRAPHICS_OPTIONS = ("demographics_subject_column", "sex_column", "birth_date_column", "age_column",
                        "age_date_column", "demographics_date_order")
MEASURE_OPTIONS = ("measure_column", "measure_name", "measure_subject_column", "measure_date_column",
                   "measure_date_order")
NAME_MOST = 100
REASON_MOST = 300
# 0.27.0: the QC actions, each with the options it takes (and --project-root and --report-root).
SETTLE_ACTIONS = {"approve": ("approved_by", "sheet", "page"), "reject": ("sheet", "page", "reason", "rejected_by"),
                  "discard": (), "qc_sheets": ("workers",), "qc_status": ()}
SETTLE_OPTIONS = ("approved_by", "sheet", "page", "reason", "rejected_by")


def _flag(name):
    return "--" + name.replace("_", "-")


def _needs(args, names, option):
    given = [_flag(name) for name in names if getattr(args, name) is not None]
    if given and getattr(args, option) is None:
        raise ValueError(f"{', '.join(given)} need{'s' if len(given) == 1 else ''} {_flag(option)}")


def _column(args, name, default=None):
    value = getattr(args, name)
    if value is None:
        return default
    if not value.strip():
        raise ValueError(f"{_flag(name)} needs a column name")
    return value.strip()


def _distinct(names, what):
    named = [n for n in names if n is not None]
    if len(set(named)) < len(named):
        raise ValueError(f"the {what} options must name different columns")


def _overlap(a, b):
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


def _printable(args, name, most):
    value = getattr(args, name)
    if value is not None:
        value = value.strip()
        if not value or len(value) > most or not value.isprintable():
            raise ValueError(f"{_flag(name)}: 1 to {most} printable characters")
        setattr(args, name, value)


def _configure_settle(args):
    """export --approve, --reject, --discard, --qc-sheets or --qc-status (0.25.0; 0.27.0 the QC decisions): nothing
    but the run, the item and where the report is. cfg.settle names the action and cfg.run the run."""
    given = [a for a in SETTLE_ACTIONS if getattr(args, a) is not None]
    if len(given) > 1:
        raise ValueError("give one of --approve, --reject, --discard, --qc-sheets and --qc-status, with one run ID")
    if not given:
        if args.approved_by is not None:
            raise ValueError("--approved-by needs --approve")
        named = [_flag(k) for k in SETTLE_OPTIONS if getattr(args, k) is not None]
        raise ValueError(f"{', '.join(named)} need{'s' if len(named) == 1 else ''} --approve or --reject")
    action = given[0]
    if (args.approve is None) != (args.approved_by is None):
        raise ValueError("--approve and --approved-by go together")
    _printable(args, "approved_by", NAME_MOST)
    _printable(args, "rejected_by", NAME_MOST)
    _printable(args, "reason", REASON_MOST)
    extra = [_flag(k) for k, v in vars(args).items()
             if k not in (action, *SETTLE_ACTIONS[action], "project_root", "report_root") and v not in (None, False)]
    if extra:
        raise ValueError(f"{_flag(action)} takes no {', '.join(extra)}")
    if args.sheet is not None and args.page is not None:
        raise ValueError("give --sheet or --page, not both: a decision is about one item")
    if action == "reject" and ((args.sheet is None and args.page is None) or args.reason is None):
        raise ValueError("--reject needs --sheet or --page, and --reason")
    if args.sheet is not None and args.sheet < 1:
        raise ValueError("--sheet: a sheet's number, 1 or more")
    if args.page is not None:
        found = re.fullmatch(r"(sub-[A-Za-z0-9]+)[/_](ses-[A-Za-z0-9]+)", args.page.strip())
        if found is None:
            raise ValueError("--page: a flagged session's export label, such as sub-001/ses-01")
        args.page = f"{found[1]}/{found[2]}"
    if action == "qc_sheets":
        _workers(args)
    args.settle, args.run = action, getattr(args, action)
    args.project_root = (args.project_root or Path.cwd()).resolve()
    args.export_reports = (args.report_root or args.project_root / "Reports").resolve() / "export"
    return args


def _workers(args):
    allocated = int(os.environ.get("SLURM_CPUS_PER_TASK", "1"))
    args.workers = args.workers if args.workers is not None else min(4, allocated)
    if args.workers < 1:
        raise ValueError("--workers must be 1 or more")
    if "SLURM_CPUS_PER_TASK" in os.environ and args.workers > allocated:
        raise ValueError("--workers exceeds SLURM_CPUS_PER_TASK")


def configure_export(args):
    """Options and paths of export (0.18.0), checked before anything is read: the refusals of the options and the
    paths. The BIDS root, the key and the CSV files are checked by export.run. The command takes select's lock on the
    BIDS root (runner.main), except in a dry run."""
    from .summarize.measure import NAME_MOST as MEASURE_NAME_MOST
    if any(getattr(args, name) is not None for name in (*SETTLE_ACTIONS, *SETTLE_OPTIONS)):
        return _configure_settle(args)
    args.settle = None
    missing = [_flag(name) for name in ("mode", "bids_root", "output") if getattr(args, name) is None]
    if missing:
        raise ValueError(f"export needs {', '.join(missing)}")
    if (args.withhold is None) != (args.withhold_run is None):
        raise ValueError("--withhold and --withhold-run go together: the names belong to one run's files.csv")
    args.run_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:8]
    public = args.mode == "public"
    # The options.
    if args.key is not None and not (args.renumber or public):
        raise ValueError("--key needs --renumber or --mode public")
    if args.key is None and (args.renumber or public):
        raise ValueError(f"{'--mode public' if public else '--renumber'} needs --key FILE, the private file that maps "
                         "the study codes to the new labels (it is made when it doesn't exist)")
    args.renumbered = args.renumber or public
    args.defacing = args.deface or public
    if args.name is not None and (not args.name.strip() or len(args.name) > NAME_MOST
                                  or any(ord(c) < 32 or ord(c) == 127 for c in args.name)):
        raise ValueError(f"--name: 1 to {NAME_MOST} characters, with no line break or other control character")
    _workers(args)
    _needs(args, ["subject_column"], "subjects")
    args.subject_column = _column(args, "subject_column", "subject_id")
    _needs(args, DEMOGRAPHICS_OPTIONS, "demographics")
    if args.demographics is not None:
        if args.sex_column is None:
            raise ValueError("--demographics needs --sex-column")
        if (args.birth_date_column is None) == (args.age_column is None):
            raise ValueError("--demographics needs either --birth-date-column, or --age-column with "
                             "--age-date-column")
        if (args.age_column is None) != (args.age_date_column is None):
            raise ValueError("--age-column and --age-date-column go together")
        args.demographics_columns = {
            key: _column(args, name, "subject_id" if key == "subject" else None)
            for key, name in (("subject", "demographics_subject_column"), ("sex", "sex_column"),
                              ("birth", "birth_date_column"), ("age", "age_column"), ("age_date", "age_date_column"))}
        _distinct(args.demographics_columns.values(), "--demographics")
    _needs(args, MEASURE_OPTIONS, "measure")
    if args.measure is not None:
        for name in ("measure_column", "measure_name"):
            if getattr(args, name) is None:
                raise ValueError(f"--measure needs {_flag(name)}")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,%d}" % MEASURE_NAME_MOST, args.measure_name):
            raise ValueError(f"--measure-name names the measure's files: letters, digits, - and _ only, at most "
                             f"{MEASURE_NAME_MOST} characters")
        args.measure_columns = {"column": _column(args, "measure_column"),
                                "subject_column": _column(args, "measure_subject_column", "subject_id"),
                                "date_column": _column(args, "measure_date_column", "date"),
                                "date_order": args.measure_date_order}
        _distinct([args.measure_columns[k] for k in ("column", "subject_column", "date_column")], "--measure")
    # The paths.
    args.project_root = (args.project_root or Path.cwd()).resolve()
    args.reports = (args.report_root or args.project_root / "Reports").resolve()
    args.bids_root = args.bids_root.resolve()
    args.output = args.output.resolve()
    args.key = args.key.resolve() if args.key is not None else None
    if args.output.exists() and (not args.output.is_dir() or any(args.output.iterdir())):
        raise ValueError(f"--output {args.output} exists and is not an empty folder")
    if fsutil.building_name(args.output).exists():
        raise ValueError(f"{fsutil.building_name(args.output)} is an unfinished export of a stopped run: delete it")
    if fsutil.waiting_name(args.output).exists():
        raise ValueError(f"{fsutil.waiting_name(args.output)} waits for its QC approval: run export --approve or "
                         "--discard with its run ID first")
    for root in (args.bids_root, args.reports, *(args.project_root / name for name in (
            "DicomUploads", "DicomExtracted", "Niftis", ".work"))):
        if _overlap(args.output, root.resolve()):
            raise ValueError(f"--output {args.output} overlaps {root}: choose a folder outside them")
    if args.reports.is_relative_to(args.bids_root):
        raise ValueError(f"The report root {args.reports} is inside the BIDS root: give another --report-root")
    if args.key is not None:
        if args.key.is_dir():
            raise ValueError("--key is a folder, not a file")
        for root, name in ((args.output, "--output"), (args.bids_root, "the BIDS root")):
            if args.key.is_relative_to(root):
                raise ValueError(f"--key is inside {name}: keep the key private, outside both")
    args.export_reports = args.reports / "export"
    args.lock_roots = [] if args.dry_run else [args.bids_root]
    return args


def _date_option(text, option):
    for pattern in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            pass
    raise ValueError(f"--{option} must be a date, YYYYMMDD or YYYY-MM-DD")


def modality_names(text, option):
    """Modality folder names from a comma-separated option, in any letter case; unknown names are refused."""
    from .selection import rules
    names = [x.strip().upper() for x in str(text).split(",") if x.strip()]
    if not names:
        raise ValueError(f"--{option} needs at least one modality")
    unknown = sorted(set(names) - set(rules.REPORT_ROLES) - ({"ALL"} if option == "modalities" else set()))
    if unknown:
        raise ValueError(f"--{option}: unknown modality {', '.join(unknown)}; modalities are "
                         f"{', '.join(rules.REPORT_ROLES)}")
    return names


def _dates(args):
    """--sessions-from and --sessions-to (--visits-from and --visits-to until 0.23.0, still read): cfg.visits_from
    and cfg.visits_to as given, date_from and date_to as dates."""
    args.date_from = _date_option(args.visits_from, "sessions-from") if args.visits_from else None
    args.date_to = _date_option(args.visits_to, "sessions-to") if args.visits_to else None
    if args.date_from and args.date_to and args.date_from > args.date_to:
        raise ValueError("--sessions-from is after --sessions-to")


def _criteria(args):
    """The criteria options (0.12.0; the cohort command's): checked, as whole days, and whether any was given."""
    from .selection import rules
    from .summarize import chain
    args.criteria = any(getattr(args, name) is not None for name in ("require", "min_visits", "min_interval",
                                                                    "max_interval", "min_span"))
    if args.min_visits is not None and args.min_visits < 1:
        raise ValueError("--min-sessions must be 1 or more")
    bounds = {}
    for name, lower in (("min_interval", True), ("max_interval", False), ("min_span", True)):
        text = getattr(args, name)
        bounds[name] = chain.bound_days(chain.parse_duration(text, "--" + name.replace("_", "-")), lower) \
            if text is not None else None
    args.bounds = bounds
    if bounds["min_interval"] is not None and bounds["max_interval"] is not None \
            and bounds["min_interval"] > bounds["max_interval"]:
        raise ValueError("--min-interval is longer than --max-interval")
    if args.require is not None:
        names = [x.strip().upper() for x in args.require.split(",") if x.strip()]
        if not names:
            raise ValueError("--require needs at least one modality")
        unknown = sorted(set(names) - set(rules.REPORT_ROLES))
        if unknown:
            raise ValueError(f"--require: unknown modality {', '.join(unknown)}; modalities are "
                             f"{', '.join(rules.REPORT_ROLES)}")
        args.required = sorted(set(names), key=rules.REPORT_ROLES.index)
    else:
        args.required = None
    args.given_min_visits = args.min_visits
    if args.criteria and args.min_visits is None:
        args.min_visits = 1


def configure_summarize(args):
    """Roots and options of summarize. On the master data it takes select's lock on DicomExtracted, Niftis and Reports
    (runner.main), and writes select's header cache, one run_history.csv row and a new folder in the summary root.
    With --output-root (0.12.0) it reads that select folder only, takes no lock, and writes only its new folder."""
    from .describe import MODALITY_ORDER, join_words
    args.run_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:8]
    args.given_roots = sorted(name for name in ("project_root", "output_root", "report_root", "dicom_root",
                                                "nifti_root", "summary_root") if getattr(args, name))
    if args.output_root is not None:
        # 0.26.0: the reference CSV's options too; the not-processed timeline is the master data's only
        # 0.31.0: the image check's options too; a select folder's scans were checked in the master data
        given = [f"--{name.replace('_', '-')}" for name in ("dicom_root", "nifti_root", "reference_csv",
                                                           "reference_subject_column", "reference_date_column",
                                                           "no_image_check", "workers")
                 if getattr(args, name)]
        if given:
            raise ValueError(f"{join_words(given)} {'is' if len(given) == 1 else 'are'} for the master data: a "
                             "select folder is read from its selection.csv")
    args.project_root = (args.project_root or Path.cwd()).resolve()
    args.output = args.output_root.resolve() if args.output_root is not None else None
    args.reports = (args.report_root or args.project_root / "Reports").resolve()
    args.dicoms = (args.dicom_root or args.project_root / "DicomExtracted").resolve()
    args.niftis = (args.nifti_root or args.project_root / "Niftis").resolve()
    args.uploads = (args.project_root / "DicomUploads").resolve()
    args.work = (args.project_root / ".work").resolve()
    # 0.26.0: the reference CSV, read by summarize.listed (a missing or unreadable file only skips its plot)
    args.reference = (args.reference_csv or args.project_root / "sessions.csv").resolve()
    args.reference_subject_column = _column(args, "reference_subject_column", "subject_id")
    args.reference_date_column = _column(args, "reference_date_column", "scan_date")
    _distinct([args.reference_subject_column, args.reference_date_column], "--reference")
    default = args.output / "summary" if args.output else args.reports / "summary"
    args.summary_root = (args.summary_root or default).resolve()
    args.audit = False  # summarize has no --audit; the header cache is read as select reads it without one
    if args.output is not None:
        a, b = args.summary_root, args.output
        if (a == b or a.is_relative_to(b) or b.is_relative_to(a)) and a != (b / "summary"):
            raise ValueError(f"The summary root {a} overlaps the output root {b}: give its summary folder, "
                             f"{b / 'summary'}, or a folder outside it as --summary-root")
    roots = [args.uploads, args.dicoms, args.niftis, args.reports, args.work]
    for i, a in enumerate(roots):
        for b in roots[i + 1:]:
            if a == b or a.is_relative_to(b) or b.is_relative_to(a):
                raise ValueError(f"Storage roots overlap: {a} and {b}")
    # The summary never goes into a folder the pipeline owns.
    for root in (args.niftis, args.dicoms, args.uploads, args.work, args.reports / ".selection_cache",
                 args.reports / ".state", args.reports / ".image_check_cache"):
        a, b = args.summary_root, root
        if a == b or a.is_relative_to(b) or b.is_relative_to(a):
            raise ValueError(f"The summary root {a} overlaps {b}: choose another --summary-root")
    names = modality_names(args.modalities, "modalities") if args.modalities is not None else []
    args.modalities_all = "ALL" in names
    args.modality_names = sorted({n for n in names if n != "ALL"}, key=MODALITY_ORDER.index)
    _dates(args)
    _criteria(args)
    args.data_name = data_name(args.data_name, "--data-name") if args.data_name is not None else None
    from .summarize import measure
    args.measure_settings = measure.settings(args)  # the file itself is read by summarize.read_measure
    args.measure_file = None
    args.image_check = not args.no_image_check  # 0.31.0 (summarize.image_check), the master data only
    _workers(args)
    args.lock_roots = [] if args.output is not None else [args.dicoms, args.niftis, args.reports]
    return args


def plain_name(name):
    """Whether a data set's name can be one (0.24.0): 1 to DATA_NAME_MOST printable ASCII characters, as summary.txt is
    ASCII only."""
    return 0 < len(name) <= DATA_NAME_MOST and all(32 <= ord(c) <= 126 for c in name)


def data_name(text, option):
    """--data-name (0.24.0): its name with the spaces around it dropped, when plain_name; ValueError otherwise."""
    name = text.strip()
    if not plain_name(name):
        raise ValueError(f"{option}: 1 to {DATA_NAME_MOST} printable ASCII characters (letters, digits, spaces and "
                         "punctuation)")
    return name


def _names(text, option, pattern):
    items = [x.strip() for x in str(text).split(",") if x.strip()]
    if not items:
        raise ValueError(f"--{option} needs at least one value")
    for item in items:
        if not re.fullmatch(pattern, item):
            raise ValueError(f"--{option}: {item!r} is not a valid name")
    return items


def _overrides_there(path):
    """A file named with --overrides must exist (0.29.2): a typing error would otherwise drop every decision. The
    default file may be absent: no decision was made yet. review --overrides may name one that --apply creates."""
    if path is not None and not path.is_file():
        raise ValueError(f"--overrides: {path} does not exist or is not a file; without --overrides, "
                         "PROJECT_ROOT/selection_overrides.csv is used if it is there")


def configure_review(args):
    """Roots and options of review. It takes no lock (lock_roots is empty): it only reads the project, and writes
    a new folder under the review root, or with --apply the overrides file."""
    args.run_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:8]
    args.lock_roots = []
    if args.apply is not None:
        given = [f"--{name.replace('_', '-')}" for name in ("project_root", "selection_root", "review_root", "roles",
                                                           "warnings", "session", "report_root", "nifti_root",
                                                           "dicom_root") if getattr(args, name)]
        if given:
            raise ValueError(f"--apply takes only --overrides and --dry-run, not {', '.join(given)}: the sheet "
                             "records where its reports are")
        args.apply = args.apply.resolve()
        args.overrides = args.overrides.resolve() if args.overrides else None
        return args
    args.project_root = (args.project_root or Path.cwd()).resolve()
    args.reports = (args.report_root or args.project_root / "Reports").resolve()
    args.dicoms = (args.dicom_root or args.project_root / "DicomExtracted").resolve()
    args.niftis = (args.nifti_root or args.project_root / "Niftis").resolve()
    args.uploads = (args.project_root / "DicomUploads").resolve()
    args.selection = (args.selection_root or args.project_root / "Selected").resolve()
    args.overrides = (args.overrides or args.project_root / "selection_overrides.csv").resolve()
    args.review_root = (args.review_root or args.reports / "review").resolve()
    # The sheet never goes into a folder the pipeline owns or the collaborator reads.
    for root in (args.selection, args.niftis, args.dicoms, args.uploads, args.reports / ".selection_cache",
                 args.reports / ".state"):
        a, b = args.review_root, root
        if a == b or a.is_relative_to(b) or b.is_relative_to(a):
            raise ValueError(f"The review root {a} overlaps {b}: choose another --review-root")
    roles = set(_names(args.roles, "roles", r"[A-Za-z0-9_]+")) if args.roles else None
    if roles:
        roles = {r.upper() for r in roles}
        from .selection import rules
        unknown = sorted(roles - set(rules.REPORT_ROLES))
        if unknown:
            raise ValueError(f"--roles: unknown role {', '.join(unknown)}; roles are {', '.join(rules.REPORT_ROLES)}")
    args.roles = roles
    args.warnings = set(_names(args.warnings, "warnings", r"[a-z0-9_]+")) if args.warnings else None
    args.sessions = {"/".join(roster.parse_key(v)) for v in args.session} if args.session else None
    return args


def configure(args, phase):
    if phase == "review":
        return configure_review(args)
    if phase == "summarize":
        return configure_summarize(args)
    if phase == "export":
        return configure_export(args)
    args.project_root = args.project_root.resolve()
    args.reports = (args.report_root or args.project_root / "Reports").resolve()
    args.reference = (args.reference_csv or args.project_root / "sessions.csv").resolve()
    args.uploads = (getattr(args, "input_root", None) or args.project_root / "DicomUploads").resolve()
    args.dicoms = ((args.output_root if phase == "prepare" else args.dicom_root) or args.project_root / "DicomExtracted").resolve()
    args.niftis = ((args.output_root if phase == "convert" else getattr(args, "nifti_root", None))
                   or args.project_root / "Niftis").resolve()
    args.work = (getattr(args, "staging_root", None) or args.project_root / ".work").resolve()
    # These roots must never contain one another. Work may be node-local.
    roots = [args.uploads, args.dicoms, args.niftis, args.reports, args.work]
    if phase == "select":
        if args.bids_contrast_agent is not None and not args.bids:
            raise ValueError("--bids-contrast-agent needs --bids")
        if args.bids_contrast_agent is not None and not re.fullmatch(r"[a-z0-9]+", args.bids_contrast_agent):
            raise ValueError("--bids-contrast-agent must be letters and digits only, for example gadolinium")
        args.output = (args.output_root or args.project_root / ("BIDS" if args.bids else "Selected")).resolve()
        _overrides_there(args.overrides)
        args.overrides = (args.overrides or args.project_root / "selection_overrides.csv").resolve()
        roots.append(args.output)
    for i, a in enumerate(roots):
        for b in roots[i+1:]:
            if a == b or a.is_relative_to(b) or b.is_relative_to(a):
                raise ValueError(f"Storage roots overlap: {a} and {b}")
    if phase == "prepare" and args.date_tolerance < 0:
        raise ValueError("date-tolerance must be 0 or more days")
    if phase == "select":
        args.workers, args.limit = 1, None
    else:
        allocated = int(os.environ.get("SLURM_CPUS_PER_TASK", "1"))
        args.workers = args.workers if args.workers is not None else min(4, allocated)
        if args.workers < 1 or (args.limit is not None and args.limit < 1):
            raise ValueError("workers and limit must be positive")
        if phase == "convert" and args.timeout < 1:
            raise ValueError("timeout must be positive")
        if "SLURM_CPUS_PER_TASK" in os.environ and args.workers > allocated:
            raise ValueError("workers exceeds SLURM_CPUS_PER_TASK")
    args.sessions = {"/".join(roster.parse_key(v)) for v in args.session} if args.session else None
    args.accept_multi_study = {"/".join(roster.parse_key(v)) for v in getattr(args, "accept_multi_study", None) or []}
    args.accept_date_mismatch = {"/".join(roster.parse_key(v)) for v in getattr(args, "accept_date_mismatch", None) or []}
    args.accept_partial = {"/".join(roster.parse_key(v)) for v in getattr(args, "accept_partial", None) or []}
    # Every root the command touches is locked (Q13).
    args.lock_roots = ([args.uploads, args.dicoms, args.reports, args.work] if phase == "prepare"
                       else [args.dicoms, args.niftis, args.reports, args.output] if phase == "select"
                       else [args.dicoms, args.niftis, args.reports, args.work])
    args.run_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:8]
    return args

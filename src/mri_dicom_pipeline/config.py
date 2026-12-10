"""Command-line options and storage-root configuration."""

from __future__ import annotations

import argparse
from datetime import datetime
import os
from pathlib import Path
import re
import uuid

from . import __version__, roster


SCHEMA_VERSION = 3


def config_parser(phase):
    if phase == "review":
        return review_parser()
    if phase == "summarize":
        return summarize_parser()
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


def summarize_parser():
    p = argparse.ArgumentParser(
        description="Describe a data set with plots: by default every converted session of the study, after convert "
                    "(the modalities, scan quality, protocols, years and scanners; needs no select and chooses "
                    "nothing; writes select's header cache), or with --output-root the scans a select run chose. With "
                    "criteria (--require, --min-visits, --min-interval, --max-interval, --min-span), also count the "
                    "subjects and visits that meet them across time, for example two 3D T1 visits about a year apart, "
                    "and write the subject list that select --publish --subjects takes. Writes one new folder, "
                    "REPORT_ROOT/summary/<date_time>/ or OUTPUT_ROOT/summary/<date_time>/: counts, plots and their "
                    "tables, and in data/ the rows behind them as CSV files, with subject IDs and visit dates")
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
    p.add_argument("--visits-from", metavar="DATE", help="Describe only visits on or after this date (YYYYMMDD)")
    p.add_argument("--visits-to", metavar="DATE", help="Describe only visits on or before this date (YYYYMMDD)")
    p.add_argument("--no-plots", action="store_true", help="Write the text and the plots' tables, but draw no plot")
    p.add_argument("--no-data", action="store_true",
                   help="Leave out data/, the CSV files with subject IDs and visit dates; the folder then holds "
                        "counts only")
    p.add_argument("--dry-run", action="store_true",
                   help="Print the summary; write nothing (no cache entry, no folder, no history row) and take no lock")
    c = p.add_argument_group(
        "criteria across visits",
        "Any of these adds each subject's qualifying chain, the result, its plots and data/qualifying_subjects.csv")
    c.add_argument("--require", metavar="LIST",
                   help="Modalities a qualifying visit needs, for example T1,FLAIR; default: none on the master data, "
                        "the modalities select listed with --output-root")
    c.add_argument("--min-visits", type=int, metavar="N",
                   help="Qualifying visits a subject needs in one chain (1 when only other criteria are given)")
    c.add_argument("--min-interval", metavar="DURATION",
                   help="Shortest gap between consecutive visits of the chain, for example 9m (d, w, m or y)")
    c.add_argument("--max-interval", metavar="DURATION",
                   help="Longest gap between consecutive visits of the chain, for example 15m")
    c.add_argument("--min-span", metavar="DURATION", help="Shortest time from the chain's first to last visit, "
                                                          "for example 5y")
    m = p.add_argument_group(
        "an outside measure (--measure)",
        "Match the tests of a CSV (a subject, a date and a value per row, for example a cognitive score) to the MRI "
        "visits: a summary block, a plot per scan set and per minimum span, and in data/ the matched rows and a "
        "timeline. The file and these options are checked before any header is read")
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
                   help="How close a test must be to an MRI visit, in whole days; the first is the main window "
                        "(default: 90,180)")
    m.add_argument("--measure-side", choices=("either", "before", "after"),
                   help="either (default); before: the test on or before the MRI; after: on or after it")
    m.add_argument("--measure-min-years", metavar="YEARS",
                   help="Minimum spans between the two MRI visits, in years (default: 3,5)")
    m.add_argument("--measure-sets", metavar="LIST",
                   help="The scan sets: t1 (3D T1), t1_flair (3D T1 + FLAIR), t1_flair_t2, t1_flair_swi, t1_flair_dwi "
                        "and t1_flair_qsm (3D T1 + FLAIR + T2, SWI, DWI or QSM) (default: all six)")
    return p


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
    args.date_from = _date_option(args.visits_from, "visits-from") if args.visits_from else None
    args.date_to = _date_option(args.visits_to, "visits-to") if args.visits_to else None
    if args.date_from and args.date_to and args.date_from > args.date_to:
        raise ValueError("--visits-from is after --visits-to")


def _criteria(args):
    """The criteria options (0.12.0; the cohort command's): checked, as whole days, and whether any was given."""
    from .selection import rules
    from .summarize import chain
    args.criteria = any(getattr(args, name) is not None for name in ("require", "min_visits", "min_interval",
                                                                    "max_interval", "min_span"))
    if args.min_visits is not None and args.min_visits < 1:
        raise ValueError("--min-visits must be 1 or more")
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
    from .describe import MODALITY_ORDER
    args.run_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:8]
    args.given_roots = sorted(name for name in ("project_root", "output_root", "report_root", "dicom_root",
                                                "nifti_root", "summary_root") if getattr(args, name))
    if args.output_root is not None:
        given = [f"--{name.replace('_', '-')}" for name in ("dicom_root", "nifti_root") if getattr(args, name)]
        if given:
            raise ValueError(f"{' and '.join(given)} {'is' if len(given) == 1 else 'are'} for the master data: a "
                             "select folder is read from its selection.csv")
    args.project_root = (args.project_root or Path.cwd()).resolve()
    args.output = args.output_root.resolve() if args.output_root is not None else None
    args.reports = (args.report_root or args.project_root / "Reports").resolve()
    args.dicoms = (args.dicom_root or args.project_root / "DicomExtracted").resolve()
    args.niftis = (args.nifti_root or args.project_root / "Niftis").resolve()
    args.uploads = (args.project_root / "DicomUploads").resolve()
    args.work = (args.project_root / ".work").resolve()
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
                 args.reports / ".state"):
        a, b = args.summary_root, root
        if a == b or a.is_relative_to(b) or b.is_relative_to(a):
            raise ValueError(f"The summary root {a} overlaps {b}: choose another --summary-root")
    names = modality_names(args.modalities, "modalities") if args.modalities is not None else []
    args.modalities_all = "ALL" in names
    args.modality_names = sorted({n for n in names if n != "ALL"}, key=MODALITY_ORDER.index)
    _dates(args)
    _criteria(args)
    from .summarize import measure
    args.measure_settings = measure.settings(args)  # the file itself is read by summarize.read_measure
    args.measure_file = None
    args.lock_roots = [] if args.output is not None else [args.dicoms, args.niftis, args.reports]
    return args


def _names(text, option, pattern):
    items = [x.strip() for x in str(text).split(",") if x.strip()]
    if not items:
        raise ValueError(f"--{option} needs at least one value")
    for item in items:
        if not re.fullmatch(pattern, item):
            raise ValueError(f"--{option}: {item!r} is not a valid name")
    return items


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

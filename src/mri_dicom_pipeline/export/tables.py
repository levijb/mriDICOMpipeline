"""The export's tables and text files (0.18.0): written new, never copied from the BIDS root.

Reading --demographics and --measure goes through summarize's reader (summarize.measure.read_table and parse): the
same encodings, delimiters, date orders and refusals. Their file-level checks (encoding, columns, date order) judge
the whole file, as summarize does; everything else judges the rows of exported subjects only, and the rows of other
subjects are never looked at again. A refusal gives counts and option names only, never a cell.

Ages are exact fractions: from a birth date, floor(days x 40 / 1461) / 10 (days / 365.25, rounded down to one
decimal); from an age and the date it was recorded on, floor(age x 10 + days x 40 / 1461) / 10. In public mode a
subject who is 90 or older at any exported session or test has every age written as 90 (Safe Harbor's "90 or older"):
their earlier ages and the days between sessions would otherwise give the later ones away. Ages go in the sessions files
only: bids-validator-deno 3.0.2 refuses an age of 89 or more in participants.tsv.
"""

from __future__ import annotations

from collections import Counter
from datetime import date
from fractions import Fraction
import json
import math

from .. import __version__
from ..review.apply import cell_number
from ..selection import bids
from ..summarize import measure

SEX = {"m": "M", "male": "M", "f": "F", "female": "F", "o": "O", "other": "O",
       "u": "n/a", "unknown": "n/a", "n/a": "n/a", "na": "n/a", "": "n/a"}
SEX_LEVELS = {"M": "male", "F": "female", "O": "other"}
PUBLIC_AGE_CAP = 900  # tenths of a year: 90.0
# The measure's outcomes in an export: summarize's (measure.OUTCOMES) and two of the export's own.
OUTCOMES = ("no_subject_id", "other_subject", "blank_value", "unreadable_date", "not_a_number", "duplicate")
OUTCOME_WORDS = {"other_subject": ("row of other subjects", "rows of other subjects"),
                 "no_subject_id": ("row without a subject ID", "rows without a subject ID"),
                 "blank_value": ("blank value", "blank values"), "unreadable_date": ("unreadable date",
                                                                                     "unreadable dates"),
                 "not_a_number": ("not a number", "not numbers"), "duplicate": ("duplicate", "duplicates")}


def _n(n, word, words=None):
    return f"{n} {word if n == 1 else words or word + 's'}"


def _match(cell, found, exported):
    """(the exported subject a cell names, or None; whether it is ambiguous): ambiguous when it matches two or more
    subjects of the root and one of them is exported."""
    matched = measure.matches(cell, found) if cell else set()
    if len(matched) > 1:
        return None, bool(matched & exported)
    subject = next(iter(matched), None)
    return (subject if subject in exported else None), False


def _ambiguous(many, option):
    return ValueError(f"{_n(many, 'subject ID')} in the {option} file "
                      f"{'matches' if many == 1 else 'each match'} more than one subject of the BIDS root (as text or "
                      "as numbers, for example after lost leading zeros): make them unique")


# ---- demographics ------------------------------------------------------------------------------------------------

def read_demographics(cfg, subjects, exported):
    """{exported code: {"sex", "birth": day or None, "age": (Fraction, day) or None}} for the exported subjects with a
    row. Refuses ambiguous subject cells, two rows of one subject that disagree, a sex value outside SEX, an age that
    is not a number and an unreadable date, each with its count."""
    columns = cfg.demographics_columns
    option = {"subject": "--demographics-subject-column", "sex": "--sex-column", "birth": "--birth-date-column",
              "age": "--age-column", "age_date": "--age-date-column"}
    wanted = {key: (name, option[key]) for key, name in columns.items() if name is not None}
    dates = tuple(key for key in ("birth", "age_date") if key in wanted)
    table = measure.read_table(measure.read_bytes(cfg.demographics, "--demographics"), "--demographics", wanted,
                               dates=dates, order=cfg.demographics_date_order, needed=("subject",))
    found, exported = measure.index(subjects), set(exported)
    rows, ambiguous = {}, set()
    bad = Counter()
    for r in table["rows"]:
        subject, many = _match(r["subject"], found, exported)
        if many:
            ambiguous.add(r["subject"])
        if subject is None:
            continue
        sex = SEX.get(r["sex"].strip().lower())
        if sex is None:
            bad["sex"] += 1
            continue
        birth = age = None
        if "birth" in wanted and r["birth"]:
            birth = r["days"]["birth"]
            bad["date"] += birth is None
        if "age" in wanted and r["age"]:
            if cell_number(r["age"]) is None:
                bad["age"] += 1
            elif r["days"]["age_date"] is None:
                bad["date"] += 1
            else:
                age = (Fraction(r["age"]), r["days"]["age_date"])
        rows.setdefault(subject, set()).add((sex, birth, age))
    if ambiguous:
        raise _ambiguous(len(ambiguous), "--demographics")
    disagree = sum(len(seen) > 1 for seen in rows.values())
    if disagree:
        raise ValueError(f"{_n(disagree, 'exported subject')} {'has' if disagree == 1 else 'have'} rows in the "
                         "--demographics file that disagree: keep one row per subject")
    if bad["sex"]:
        raise ValueError(f"{_n(bad['sex'], 'row')} of the --demographics file {'holds' if bad['sex'] == 1 else 'hold'} "
                         "a sex value that isn't male, female, other or unknown (or M, F, O, U, n/a, blank)")
    if bad["age"]:
        raise ValueError(f"{_n(bad['age'], 'age')} of exported subjects in the --demographics file "
                         f"{'is' if bad['age'] == 1 else 'are'} not a number")
    if bad["date"]:
        raise ValueError(f"{_n(bad['date'], 'date')} of exported subjects in the --demographics file can't be read "
                         "(YYYY-MM-DD, YYYYMMDD, or with --demographics-date-order M/D/YYYY or D/M/YYYY)")
    out = {}
    for subject, seen in rows.items():
        sex, birth, age = next(iter(seen))
        out[subject] = {"sex": sex, "birth": birth, "age": age}
    return out


def age_tenths(person, day):
    """A subject's age at a day in tenths of a year, rounded down, or None without a birth date or an age."""
    if person is None:
        return None
    if person["birth"] is not None:
        return math.floor(Fraction((day - person["birth"]) * 40, 1461))
    if person["age"] is not None:
        years, recorded = person["age"]
        return math.floor(years * 10 + Fraction((day - recorded) * 40, 1461))
    return None


def ages(people, visits, public, tests=None):
    """{(code, session): age text or "n/a"}, and the counts: sessions with an age, subjects written as 90. Refuses a
    session before a subject's birth. tests: the measure's {code: [(day, value)]}; since 0.29.1 a subject who reaches 90
    at an exported test is written as 90 too, since a test's days since the first visit and an exact age give the age at
    the test."""
    tenths, before = {}, 0
    for v in visits:
        t = age_tenths(people.get(v["code"]), v["day"])
        if t is not None and t < 0:
            before += 1
        tenths[(v["code"], v["session"])] = t
    if before:
        raise ValueError(f"{_n(before, 'exported session')} {'comes' if before == 1 else 'come'} before the subject's "
                         "birth by the --demographics file: check its dates and --demographics-date-order")
    reached = list(tenths.items()) + [((v["code"], None), age_tenths(people.get(v["code"]), day))
                                      for v in visits for day, _ in (tests or {}).get(v["code"], ())]
    capped = {code for (code, _), t in reached if public and t is not None and t >= PUBLIC_AGE_CAP}
    text = {}
    for (code, session), t in tenths.items():
        text[(code, session)] = "n/a" if t is None else "90" if code in capped else f"{t // 10}.{t % 10}"
    return text, {"with_age": sum(t is not None for t in tenths.values()), "capped": len(capped)}


# ---- the measure -------------------------------------------------------------------------------------------------

def read_measure(cfg, subjects, exported):
    """{"tests": {exported code: [(day, value text), ...] in date order}, "outcomes": Counter, "differing": n}.

    A row is a test when it names one exported subject, has a value that is a number, a readable date, and is the
    first of its subject and date. Otherwise its outcome (OUTCOMES) says why; a subject cell matching two subjects of
    the root, one of them exported, refuses the run."""
    s = dict(cfg.measure_columns)
    file = measure.parse(measure.read_bytes(cfg.measure, "--measure"), s)
    found, exported = measure.index(subjects), set(exported)
    tests = {code: [] for code in exported}
    outcomes, kept, ambiguous, differing = Counter(), {}, set(), 0
    for r in file["rows"]:
        subject, many = _match(r["subject"], found, exported)
        if many:
            ambiguous.add(r["subject"])
        if not r["subject"]:
            outcome = "no_subject_id"
        elif subject is None:
            outcome = "other_subject"
        elif not r["value"]:
            outcome = "blank_value"
        elif r["day"] is None:
            outcome = "unreadable_date"
        elif cell_number(r["value"]) is None:
            outcome = "not_a_number"
        elif (subject, r["day"]) in kept:
            outcome = "duplicate"
            differing += r["value"] != kept[(subject, r["day"])]
        else:
            outcome = None
            kept[(subject, r["day"])] = r["value"]
            tests[subject].append((r["day"], r["value"]))
        outcomes[outcome] += 1
    if ambiguous:
        raise _ambiguous(len(ambiguous), "--measure")
    return {"tests": {code: sorted(own) for code, own in tests.items()}, "outcomes": outcomes,
            "differing": differing, "sha256": file["sha256"]}


def measure_line(name, m):
    """The console's measure line: counts only."""
    left = [_n(m["outcomes"][k], *OUTCOME_WORDS[k]) for k in OUTCOMES if m["outcomes"][k]]
    return f"{name}: {_n(m['outcomes'][None], 'test')} of exported subjects" + (
        f"; left out: {', '.join(left)}" if left else "")


# ---- writing -----------------------------------------------------------------------------------------------------

def tsv(header, rows):
    return ("\t".join(header) + "\n" + "".join("\t".join(str(c) for c in row) + "\n" for row in rows)).encode("utf-8")


def as_json(data):
    return (json.dumps(data, indent=2, ensure_ascii=True, allow_nan=False) + "\n").encode("utf-8")


def iso(day):
    return date.fromordinal(day).isoformat()


def participants(labels, people):
    """participants.tsv: participant_id, and sex with --demographics; in label order."""
    order = sorted(labels.items(), key=lambda item: item[1])
    if people is None:
        return tsv(["participant_id"], [[f"sub-{label}"] for _, label in order])
    return tsv(["participant_id", "sex"],
               [[f"sub-{label}", (people.get(code) or {}).get("sex", "n/a")] for code, label in order])


def participants_json(with_sex):
    data = {"participant_id": {"Description": "The subject's label in this dataset"}}
    if with_sex:
        data["sex"] = {"Description": "The subject's sex, as the study recorded it", "Levels": dict(
            SEX_LEVELS, **{"n/a": "unknown or not recorded"})}
    return as_json(data)


def sessions_header(mode, with_age):
    return ["session_id", "days_since_first_visit", *(["visit_date"] if mode == "dua" else []),
            *(["age"] if with_age else []), "scanner_manufacturer", "scanner_model", "field_strength"]


def sessions_json(mode, with_age):
    data = {"session_id": {"Description": "The session: ses-01, ses-02, ... in date order"},
            "days_since_first_visit": {"Description": "Whole days from the subject's first session in this dataset "
                                                      "(0 at ses-01)", "Units": "day"}}
    if mode == "dua":
        data["visit_date"] = {"Description": "The real date of the visit, YYYY-MM-DD (a limited data set under a "
                                             "data use agreement)"}
    if with_age:
        data["age"] = {"Description": "The subject's age at the session in years, rounded down to one decimal place"
                                      + ("; 90 means 90 or older, and a subject who is 90 or older at any session "
                                         "or at a test has every age written as 90" if mode == "public" else ""),
                       "Units": "year"}
    mixed = "; mixed when the session's scans come from scanners that differ in it"
    data.update({"scanner_manufacturer": {"Description": "The scanner's manufacturer" + mixed},
                 "scanner_model": {"Description": "The scanner's model" + mixed},
                 "field_strength": {"Description": "The scanner's field strength" + mixed, "Units": "T"}})
    return as_json(data)


def scans(paths):
    """sub-<label>_ses-<nn>_scans.tsv: filename only, one row per standard data file."""
    return tsv(["filename"], [[p] for p in sorted(paths)])


def description(name, mode):
    return as_json({"Name": name, "BIDSVersion": bids.BIDS_VERSION, "DatasetType": "raw",
                    "GeneratedBy": [{"Name": "mri-dicom-pipeline", "Version": __version__,
                                     "Description": f"export --mode {mode}"}]})


def bidsignore(with_measure):
    lines = ["**/*_swi.*", "**/*_minIP.*", "**/*_QSM.*"] + (["measures"] if with_measure else [])
    return ("\n".join(lines) + "\n").encode("utf-8")


def filter_file():
    return as_json(bids.FILTER)


def measure_long(name, tests, labels, firsts, mode):
    """measures/<name>.tsv: one row per test, by subject and day: participant_id, value, days_since_first_visit
    (negative before the first session) and, in collaborator mode, test_date."""
    rows = []
    for code, label in sorted(labels.items(), key=lambda item: item[1]):
        for day, value in tests.get(code, []):
            rows.append([f"sub-{label}", value, day - firsts[code], *([iso(day)] if mode == "dua" else [])])
    header = ["participant_id", "value", "days_since_first_visit", *(["test_date"] if mode == "dua" else [])]
    return tsv(header, rows)


def _measure_columns(name, mode, suffix="", which="the test"):
    columns = {f"value{suffix}": {"Description": f"{name}: the value of {which}, as written in the source file"},
               f"days_since_first_visit{suffix}": {
                   "Description": f"Whole days from the subject's first session in this dataset to {which} (negative "
                                  "before it)", "Units": "day"}}
    if mode == "dua":
        columns[f"test_date{suffix}"] = {"Description": f"The real date of {which}, YYYY-MM-DD (a limited data set "
                                                        "under a data use agreement)"}
    return columns


def measure_long_json(name, mode):
    return as_json({"MeasurementToolMetadata": {"Description": name},
                    "participant_id": {"Description": "The subject's label in this dataset"},
                    **_measure_columns(name, mode)})


def _ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def phenotype(tests, labels, firsts, mode):
    """phenotype/<name>.tsv: one row per exported subject, in participants.tsv's order, each test in date order as
    value_N, days_since_first_visit_N and, in collaborator mode, test_date_N, up to the most tests any subject has; n/a
    where a subject has fewer."""
    most = max([0] + [len(tests.get(code, [])) for code in labels])
    parts = ["value", "days_since_first_visit", *(["test_date"] if mode == "dua" else [])]
    header = ["participant_id"] + [f"{p}_{k}" for k in range(1, most + 1) for p in parts]
    rows = []
    for code, label in sorted(labels.items(), key=lambda item: item[1]):
        row = [f"sub-{label}"]
        own = tests.get(code, [])
        for k in range(most):
            if k < len(own):
                day, value = own[k]
                row += [value, day - firsts[code], *([iso(day)] if mode == "dua" else [])]
            else:
                row += ["n/a"] * len(parts)
        rows.append(row)
    return tsv(header, rows), most


def phenotype_json(name, mode, most):
    data = {"MeasurementToolMetadata": {"Description": name},
            "participant_id": {"Description": "The subject's label in this dataset"}}
    for k in range(1, most + 1):
        data.update(_measure_columns(name, mode, f"_{k}", f"the subject's {_ordinal(k)} test in date order"))
    return as_json(data)


def defaced_lines(versions):
    """The README's Defacing section for a defaced export: the tools, their versions and the files' SHA-256
    (fsl.FslTools.versions), and the rules. No date and no path."""
    return [f"Every scan was defaced with the face mask of pydeface {versions['pydeface']}, registered with FSL's "
            f"`flirt` (FSL {versions['fsl']}, {versions['flirt']}). The voxels under the mask, the face, were set to "
            "0; every other voxel is unchanged.", "",
            "* **Per visit:** pydeface's template was registered to one structural scan (T1, T2 or FLAIR), and that "
            "scan rigidly to each other scan's grid; the mask went through both registrations into each grid. A visit "
            "without a structural scan had the template registered to each of its scans.",
            "* **Every scan,** structural or not, was defaced, since most head scans show the face.",
            "* **Left out:** a scan whose defacing failed a check (a mask that removed nothing or most of the head, "
            "or was not at the face, or a registration that moved the head implausibly far), the other parts or "
            "echoes of its set, and projections (`rec-mip`), which can't be masked.",
            f"* **The files:** pydeface's template, SHA-256 `{versions['template_sha256']}`; its face mask, SHA-256 "
            f"`{versions['facemask_sha256']}`."]


def readme(mode, renumbered, people, measure_name, defaced=None, conventional=True):
    """The README: the mode, what was kept, removed or changed, defacing, and the rules for days and ages. It holds no
    study code, no date and no path. defaced: defaced_lines' lines for a defaced export; conventional: whether an
    SWI, minIP or QSM file is exported (the Not standard BIDS section)."""
    dua = mode == "dua"
    lines = ["# About this dataset", "",
             f"This copy was written by mri-dicom-pipeline {__version__} (`export --mode {mode}`) from a BIDS dataset "
             "that `select --bids --publish` made.",
             "It is for a collaborator under a data use agreement: a HIPAA limited data set, which holds real dates."
             if dua else "It is de-identified: it holds no date, and the subjects have new labels.", "",
             "## What was kept, removed or changed", ""]
    if renumbered:
        lines.append("* **Subjects** have new labels (`sub-` and a number), given in a random order. The key that maps "
                     "them to the study's own codes stays with the sender.")
    else:
        lines.append("* **Subjects** keep the study's own codes (`sub-<code>`).")
    lines += ["* **Sessions** are numbered `ses-01`, `ses-02`, ... in date order. Each subject's sessions file gives "
              "`days_since_first_visit`, whole days from the subject's first session in this dataset"
              + (", and `visit_date`, the real date." if dua else "."),
              ("* **Images** are NIfTI files whose voxel data are unchanged except the face, set to 0 (Defacing, "
               "below)." if defaced else "* **Images** are NIfTI files with their voxel data unchanged.")
              + " The text fields of each NIfTI header (where the converter writes the time of day) are cleared, and "
              "its extensions removed.",
              "* **Sidecars** keep technical acquisition fields only.",
              "* **Not included:** the DICOM files, the pipeline's records and reports, and any table or text added "
              "to the source dataset.", ""]
    lines += ["## Defacing", ""]
    if defaced:
        lines += defaced
    else:
        lines.append("The scans are not defaced: a face can be reconstructed from the head scans.")
    lines.append("")
    if people:
        lines += ["## Ages", "",
                  "`participants.tsv` gives each subject's sex. Each sessions file gives the subject's `age` at the "
                  "session, in years, rounded down to one decimal place: the days since the birth date divided by "
                  "365.25, or an age the study recorded plus the days since it was recorded, divided by 365.25."]
        if not dua:
            lines.append("An age of 90 means 90 or older: a subject who is 90 or older at any session or at a "
                         "test has every age written as 90.")
        lines.append("")
    if measure_name:
        lines += [f"## {measure_name}", "",
                  f"* `measures/{measure_name}.tsv`: one row per test, with `value`, `days_since_first_visit` "
                  "(negative before the first session)" + (" and `test_date`" if dua else "") + ". It is outside "
                  "BIDS, and listed in `.bidsignore`: BIDS's phenotype tables allow one row per participant.",
                  f"* `phenotype/{measure_name}.tsv`: the same tests, one row per participant: `value_1`, "
                  "`days_since_first_visit_1`" + (", `test_date_1`" if dua else "") + ", `value_2` and so on, in "
                  "date order, `n/a` where a subject has fewer tests.", ""]
    if conventional:
        lines += ["## Not standard BIDS", "",
                  "The scanner's processed SWI (`_acq-swi_swi`), minimum-intensity projections (`_acq-swi_minIP`) and "
                  "QSM maps (`_acq-qsm_QSM`) are listed in `.bidsignore`: BIDS has no names for them yet.", ""]
    return "\n".join(lines).encode("utf-8")

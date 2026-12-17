"""summarize --measure (0.11.0): an outside test, any measure with a subject, a date and a value (a cognitive score, a
disability scale, a blood test), matched to the described MRI sessions (visits until 0.23.0: the code keeps that
word; since 0.24.0 every column, plot and line of words says session: test_fields and subject_fields).

The file is read once, before the lock and before any header (read), so a problem with it or with the --measure
options stops the run at once: a first run reads headers for hours. One check needs the pipeline's subject IDs and runs
after the state is loaded, still before any header (check_subjects). A test's value is kept as text: nothing is
computed from it.

What the match gives (match):
- counts only, for the summary block, criteria.json and the tables of the measure_pairs and measure_spans plots
  (plots.tables): no subject ID, no date, no value, no file name or path;
- data/measure_tests.csv and data/measure_subjects.csv (write_data), which hold subject IDs, dates and values, as
  summarize's other data/ files hold IDs and dates. A row of the file whose subject matches no described subject
  keeps only its row number and outcome there: the summary is not about that person;
- the measure timeline (timeline_plot), with subject IDs and dates and no value: since 0.17.0 in plots/, beside the
  timelines labelled by subject ID, and never in plots/deidentified/; until 0.16.1 in data/.

The rule, for one scan set and a window of W days (a gap is the test's day minus the visit's):
- a test is near a visit when |gap| <= W (side either), -W <= gap <= 0 (before) or 0 <= gap <= W (after);
- a visit's paired test is its nearest near test; of two equally near, the earlier;
- the earlier visit is the subject's first visit with the set, the later visit its latest visit with the set that
  has a near test; the subject qualifies when the later comes after the earlier. The earlier visit needs no test.
- since 0.12.0 there are six sets (seven since 0.15.0), which don't nest; the timeline groups each subject by the
  first set it qualifies with in group_order (3D T1 + FLAIR, then 3D T1, then the others), and names the other sets it
  qualifies with.
  With a minimum span of N years, the later visit must also be floor(N x 365.25) days or more after the earlier.
  The later visit is the latest possible and the earlier the first, so the span is the longest of any such pair.
"""

from __future__ import annotations

import codecs
from collections import Counter
import csv
from datetime import date
import hashlib
import io
import math
from pathlib import Path
import re

from .. import fsutil, reports
from ..describe import MODALITY_ORDER, SPAN_STEPS, join_words, number, span_steps
from ..plots.tables import MEASURE_SET_NAMES, MEASURE_SETS, YEAR_DAYS, Plot, measure_holds, measure_visit_sets
from ..review.apply import cell_number, decode, delimiter
from ..selection.command import fmt

SIDES = ("either", "before", "after")
DATE_ORDERS = ("mdy", "dmy")
SENSITIVITY_DAYS = (30, 60, 90, 180, 365)
DEFAULTS = {"subject_column": "subject_id", "date_column": "date", "windows": "90,180", "side": "either",
            "min_years": "3,5", "sets": ",".join(key for key, _, _ in MEASURE_SETS)}
OPTIONS = ("column", "subject_column", "date_column", "date_order", "name", "windows", "side", "min_years", "sets")
MOST = 4  # windows, and minimum spans: every panel stays readable
NAME_MOST = 40
OUTCOMES = ("blank_value", "no_subject_id", "unreadable_date", "duplicate")
# The span steps' flags (0.17.0), measure_subjects.csv's <set>_span_<flag> columns: "at least", as describe.SPAN_STEPS.
# Until 0.16.1 the bins' (SPAN_FLAGS): under_1y, 1_2y, 2_5y and 5y_plus, which meant what it means now.
SPAN_STEP_FLAGS = dict(zip(SPAN_STEPS, ("any", "1y_plus", "2y_plus", "5y_plus")))
VISIT_STEPS = (1, 2, 3, 4, 5)  # the funnel's bars after all subjects: 1+ to 5+ sessions with the set (0.13.0)
FILES =("measure_tests.csv", "measure_subjects.csv")
UNICODE_TEXT = "the --measure file is not text saved as UTF-8 or Windows-1252 (Excel's \"Unicode Text\" is UTF-16): " \
               "save it as CSV"


def unicode_text(option):
    """UNICODE_TEXT for the file of another option (export's --demographics and --key, 0.18.0)."""
    return UNICODE_TEXT.replace("--measure", option, 1)

COMPACT = re.compile(r"([0-9]{4})([0-9]{2})([0-9]{2})")
YEAR_FIRST = re.compile(r"([0-9]{4})([-/.])([0-9]{1,2})\2([0-9]{1,2})")
DAY_MONTH = re.compile(r"([0-9]{1,2})([-/.])([0-9]{1,2})\2([0-9]{4})")


# ---- the options -------------------------------------------------------------------------------------------------

def _option(key):
    return "--measure-" + key.replace("_", "-")


def min_days(years):
    """N years as whole days, as the span bins count them (describe.SPAN_LIMITS): 3 y is 1095 d, 5 y 1826 d."""
    return math.floor(years * YEAR_DAYS + 1e-9)


def _plain(name):
    return 0 < len(name) <= NAME_MOST and all(32 <= ord(c) <= 126 for c in name)


def _once(values, option, word, show=str):
    seen = set()
    for value in values:
        if value in seen:
            raise ValueError(f"{option}: {show(value)} is given twice")
        seen.add(value)
    if len(values) > MOST:
        raise ValueError(f"{option} takes at most {MOST} {word}")
    return values


def _windows(text):
    items = [x.strip() for x in text.split(",")]
    if not all(re.fullmatch(r"[0-9]+", x) for x in items):
        raise ValueError("--measure-windows: a comma-separated list of whole days, for example 90,180")
    return _once([int(x) for x in items], "--measure-windows", "windows")


def _years(text):
    items = [x.strip() for x in text.split(",")]
    if not all(re.fullmatch(r"[0-9]+(\.[0-9]+)?", x) for x in items):
        raise ValueError("--measure-min-years: a comma-separated list of years, for example 3,5")
    return sorted(_once([float(x) for x in items], "--measure-min-years", "minimum spans", number))


def _sets(text):
    keys = {x.strip().lower() for x in text.split(",") if x.strip()}
    if not keys:
        raise ValueError("--measure-sets needs at least one set")
    unknown = sorted(keys - set(MEASURE_SET_NAMES))
    if unknown:
        raise ValueError(f"--measure-sets: unknown set {', '.join(unknown)}; sets are "
                         f"{join_words(list(MEASURE_SET_NAMES))}")
    return [key for key, _, _ in MEASURE_SETS if key in keys]  # the sets' own order, whatever the order given


def settings(args):
    """The --measure settings from summarize's options, or None without --measure. Checks the option values only;
    read() checks the file."""
    given = {key: getattr(args, "measure_" + key) for key in OPTIONS}
    named = [_option(key) for key, value in given.items() if value is not None]
    if args.measure is None:
        if named:
            raise ValueError(f"{join_words(named)} need{'s' if len(named) == 1 else ''} --measure")
        return None
    for key in ("column", "subject_column", "date_column"):
        if given[key] is not None and not given[key].strip():
            raise ValueError(f"{_option(key)} needs a column name")
    if given["column"] is None:
        raise ValueError("--measure needs --measure-column, the column that holds the test's value")
    column = given["column"].strip()
    subject = (given["subject_column"] or DEFAULTS["subject_column"]).strip()
    day = (given["date_column"] or DEFAULTS["date_column"]).strip()
    if len({column, subject, day}) < 3:
        raise ValueError("--measure-column, --measure-subject-column and --measure-date-column must name three "
                         "different columns")
    if given["name"] is not None:
        name = given["name"].strip()
        if not _plain(name):
            raise ValueError(f"--measure-name: plain ASCII letters, digits and punctuation, at most {NAME_MOST} "
                             "characters")
    elif _plain(column):
        name = column
    else:
        raise ValueError(f"the value column's name is not plain ASCII of at most {NAME_MOST} characters: give "
                         "--measure-name")
    windows = _windows(given["windows"] if given["windows"] is not None else DEFAULTS["windows"])
    years = _years(given["min_years"] if given["min_years"] is not None else DEFAULTS["min_years"])
    return {"given": {"measure": True, **given}, "column": column, "subject_column": subject, "date_column": day,
            "date_order": given["date_order"], "name": name, "windows": windows, "main": windows[0],
            "widest": sorted(windows, reverse=True), "side": given["side"] or DEFAULTS["side"],
            "min_years": years, "min_days": [min_days(y) for y in years],
            "sets": _sets(given["sets"] if given["sets"] is not None else DEFAULTS["sets"]),
            "sensitivity": sorted(set(SENSITIVITY_DAYS) | set(windows))}


# ---- reading the file --------------------------------------------------------------------------------------------

def _day(year, month, day):
    try:
        return date(int(year), int(month), int(day)).toordinal()
    except ValueError:
        return None


def read_date(text, order=None):
    """(day number or None, written as day and month, contradicts the order) of a date cell.

    Always read: YYYYMMDD, and the year first with -, / or . between the parts (month and day of 1 or 2 digits).
    A/B/YYYY (with /, . or -) is day and month: read only with an order, mdy (A is the month) or dmy (A is the day).
    It contradicts the order when it is a real date only the other way round. Anything else is unreadable."""
    found = COMPACT.fullmatch(text)
    if found:
        return _day(*found.groups()), False, False
    found = YEAR_FIRST.fullmatch(text)
    if found:
        return _day(found[1], found[3], found[4]), False, False
    found = DAY_MONTH.fullmatch(text)
    if not found:
        return None, False, False
    if order is None:
        return None, True, False
    month_first, day_first = _day(found[4], found[1], found[3]), _day(found[4], found[3], found[1])
    mine, other = (month_first, day_first) if order == "mdy" else (day_first, month_first)
    return mine, True, mine is None and other is not None


def _encoding(raw):
    """The encoding review.apply.decode reads these bytes with."""
    try:
        raw.decode("utf-8-sig")
        return "utf-8-sig" if raw.startswith(codecs.BOM_UTF8) else "utf-8"
    except UnicodeDecodeError:
        pass
    try:
        raw.decode("cp1252")
        return "cp1252"
    except UnicodeDecodeError:
        return "latin-1"


def _plural_verb(n, word):
    return f"{n} {word}{'' if n == 1 else 's'} in"


def read_table(raw, option, columns, dates=(), order=None, needed=()):
    """The rows of a CSV file from its bytes, read as review --apply reads what Excel and Calc save: UTF-8 with or
    without a byte order mark, else Windows-1252; commas, or semicolons when the first line holds more of them. The
    measure file's reader (parse), and since 0.18.0 also export's --demographics and --key files.

    option names the file in messages (--measure). columns: {key: (column name, the option that names it)}, checked
    in their order. dates: the keys whose cells are dates (read_date with order); a date cell counts toward the
    day-and-month checks only in a row where every key of needed has a cell. Refuses, naming a column only by the name
    given and never a cell, what can't be read. Returns {"header", "rows", "sha256", "encoding", "delimiter"}; a row is
    {"file_row", <key>: its cell, stripped, ..., "days": {<date key>: day number or None}}."""
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) or b"\x00" in raw:
        raise ValueError(unicode_text(option))
    text = decode(raw)
    separator = delimiter(text)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=separator)
    try:
        lines = list(reader)
    except csv.Error:
        raise ValueError(f"the {option} file can't be read as CSV at line {reader.line_num}") from None
    # Numbered as a spreadsheet numbers its rows, the header 1; a blank line is a row there, but not a row read.
    numbered = [(k + 1, line) for k, line in enumerate(lines) if line]
    if len(numbered) < 2:
        raise ValueError(f"the {option} file has no rows")
    header = [name.strip() for name in numbered[0][1]]
    where = {}
    for key, (name, named_by) in columns.items():
        if header.count(name) == 0:
            raise ValueError(f"the {option} file has no column \"{name}\" ({named_by}); names must match "
                             "exactly, letter case included")
        if header.count(name) > 1:
            raise ValueError(f"the {option} file has the column \"{name}\" twice")
        where[key] = header.index(name)
    rows, written, contradicting = [], dict.fromkeys(dates, 0), dict.fromkeys(dates, 0)
    for file_row, line in numbered[1:]:
        row = {key: line[where[key]].strip() if where[key] < len(line) else "" for key in columns}
        row["days"] = {}
        for key in dates:
            row["days"][key], day_month, contradicts = read_date(row[key], order)
            if all(row[k] for k in needed):
                written[key] += day_month
                contradicting[key] += contradicts
        rows.append(dict(row, file_row=file_row))
    for key in dates:
        column = columns[key][0]
        if written[key] and order is None:
            raise ValueError(f"{_plural_verb(written[key], 'date')} \"{column}\" "
                             f"{'is' if written[key] == 1 else 'are'} written as day and month (M/D/YYYY or "
                             f"D/M/YYYY): give {option}-date-order mdy (month first) or dmy (day first)")
        if contradicting[key]:
            raise ValueError(f"{option}-date-order {order}, but {_plural_verb(contradicting[key], 'date')} "
                             f"\"{column}\" can only be {'day' if order == 'mdy' else 'month'} first: check the order")
    return {"header": header, "rows": rows, "sha256": hashlib.sha256(raw).hexdigest(), "encoding": _encoding(raw),
            "delimiter": separator}


def parse(raw, s):
    """The measure file's rows from its bytes (read_table). Each row has its outcome: None for a test, else why the
    row is no test. Refuses a file without a single test."""
    keys = ("column", "subject_column", "date_column")
    table = read_table(raw, "--measure", {key: (s[key], _option(key)) for key in keys}, dates=("date_column",),
                       order=s["date_order"], needed=("column", "subject_column"))
    rows = []
    for r in table["rows"]:
        value, subject, text_date, day = r["column"], r["subject_column"], r["date_column"], r["days"]["date_column"]
        outcome = ("blank_value" if not value else "no_subject_id" if not subject
                   else "unreadable_date" if day is None else None)
        rows.append({"file_row": r["file_row"], "subject": subject, "date": text_date, "value": value, "day": day,
                     "outcome": outcome})
    if not any(r["outcome"] is None for r in rows):
        raise ValueError(f"no row of the --measure file has a subject ID, a readable date and a value in "
                         f"\"{s['column']}\"")
    return {"rows": rows, "sha256": table["sha256"], "encoding": table["encoding"], "delimiter": table["delimiter"]}


def read_bytes(path, option):
    """A file's bytes for read_table. Messages name the option, never the path."""
    path = Path(path)
    if path.is_dir():
        raise ValueError(f"{option} is a folder, not a file")
    if not path.is_file():
        raise ValueError(f"{option}: no such file")
    try:
        return fsutil.retry_locked(path.read_bytes)
    except OSError as e:
        raise ValueError(f"{option}: the file can't be read ({e.strerror or type(e).__name__})") from None


def read(s, path):
    """The measure file, read and checked (parse). Messages never name its path."""
    return parse(read_bytes(path, "--measure"), s)


# ---- subjects ----------------------------------------------------------------------------------------------------

def index(subjects):
    """Subject IDs by text and by the number they hold, for matches()."""
    numbers = {}
    for subject in subjects:
        value = cell_number(subject)
        if value is not None:
            numbers.setdefault(value, set()).add(subject)
    return set(subjects), numbers


def matches(cell, found):
    """The subjects a cell matches: equal as text, or both numbers and equal (review.apply.same)."""
    text, numbers = found
    out = {cell} & text
    value = cell_number(cell)
    if value is not None:
        out |= numbers.get(value, set())
    return out


def _ambiguous(many):
    return ValueError(f"{many} subject ID{'' if many == 1 else 's'} in the --measure file "
                      f"{'matches' if many == 1 else 'each match'} more than one subject of the pipeline (as text or "
                      "as numbers, for example after lost leading zeros): make them unique")


def limit_sets(s, listed):
    """On a select folder (0.12.0): a set with a modality select did not list can't be counted. With --measure-sets
    given, that refuses the run; by default the set is left out, and s["left_out"] names it with the modalities."""
    absent = {key: [m for m in ("T1", *others) if m not in listed] for key, _, others in MEASURE_SETS
              if key in s["sets"]}
    bad = [key for key, missing in absent.items() if missing]
    if not bad:
        return s
    missing = sorted({m for key in bad for m in absent[key]}, key=MODALITY_ORDER.index)
    if s["given"].get("sets") is not None:
        raise ValueError(f"--measure-sets: select did not list {join_words(missing)}, so {join_words(bad)} can't be "
                         "counted: leave them out, or run select with them listed")
    s["sets"] = [key for key in s["sets"] if key not in bad]
    if not s["sets"]:
        raise ValueError("--measure: select did not list T1, so no scan set can be counted")
    s["left_out"] = [(MEASURE_SET_NAMES[key], absent[key]) for key in bad]
    return s


def check_subjects(file, subjects):
    """Refuses when a subject cell matches two or more of the pipeline's subjects (counts only)."""
    found = index(subjects)
    many = sum(len(matches(cell, found)) > 1 for cell in {r["subject"] for r in file["rows"] if r["subject"]})
    if many:
        raise _ambiguous(many)


# ---- the rule ----------------------------------------------------------------------------------------------------

def near(gap, window, side):
    """Whether a test gap days from a visit (test minus visit) is near it."""
    if side == "before":
        return -window <= gap <= 0
    if side == "after":
        return 0 <= gap <= window
    return abs(gap) <= window


def paired(tests, day, window, side):
    """A visit's paired test: its nearest near test (day, value, file row); of two equally near, the earlier."""
    found = [t for t in tests if near(t[0] - day, window, side)]
    return min(found, key=lambda t: (abs(t[0] - day), t[0], t[2]), default=None)


def pick(days, tests, window, side):
    """One subject's pair for one set and window, or None: days are its visits with the set, sorted."""
    for later in reversed(days):
        test = paired(tests, later, window, side)
        if test is None:
            continue
        if later == days[0]:
            return None
        return {"later": later, "span": later - days[0], "test": test, "gap": test[0] - later,
                "near_earlier": paired(tests, days[0], window, side) is not None}
    return None


def pair_step(days, bound):
    """Two visits with the set at least bound days apart (and more than 0): the first and the last. No test."""
    return len(days) >= 2 and days[-1] - days[0] >= max(bound, 1)


def nearest_visit(days, test_day, window, side):
    """The nearest visit of days that a test is near; of two equally near, the earlier. None if none."""
    found = [d for d in days if near(test_day - d, window, side)]
    return min(found, key=lambda d: (abs(test_day - d), d), default=None)


def flags(record, s):
    """One subject's flags, one per plotted step: every bar of the measure plots is a column sum of them, and the
    funnel's first bar is the number of subjects."""
    out = {}
    for key in s["sets"]:
        days, picks = record["sets"][key]["days"], record["sets"][key]["picks"]
        for n in VISIT_STEPS:  # 1+ to 5+ sessions with the set (0.13.0: 3+, 4+ and 5+ join)
            out[f"{key}_sessions_{n}plus"] = len(days) >= n  # 0.24.0: <set>_visits_<n>plus until 0.23.0
        for w in s["sensitivity"]:
            out[f"{key}_w{w}"] = picks[w] is not None
        main = picks[s["main"]]
        reached = span_steps(main["span"]) if main is not None else []
        for step, flag in SPAN_STEP_FLAGS.items():
            out[f"{key}_span_{flag}"] = step in reached
        for years, bound in zip(s["min_years"], s["min_days"]):
            out[f"{key}_ge{number(years)}y"] = pair_step(days, bound)
            for w in s["widest"]:
                out[f"{key}_ge{number(years)}y_w{w}"] = picks[w] is not None and picks[w]["span"] >= bound
    return out


def _record(visits, tests, s):
    sets = {}
    for key in s["sets"]:
        days = [v["day"] for v in visits if key in measure_visit_sets(v)]
        sets[key] = {"days": days, "picks": {w: pick(days, tests, w, s["side"]) for w in s["sensitivity"]}}
    return sets


LEADS = ("t1_flair", "t1")
ADDED = {key: others[-1] for key, _, others in MEASURE_SETS if len(others) > 1}  # the modality a set adds: T2, SWI...


def group_order(sets):
    """The order of the timeline's groups (0.12.0): 3D T1 + FLAIR, then 3D T1, then the other given sets, in their
    order. Every set that adds a modality to 3D T1 + FLAIR is inside it, so a subject who qualifies with one of them
    qualifies with 3D T1 + FLAIR too, and is in its group whenever it is given."""
    lead = [key for key in LEADS if key in sets]
    return lead + [key for key in sets if key not in lead]


def lead_sets(sets):
    """The sets that can be a group, a visit's circle or a pair line: 3D T1 + FLAIR and 3D T1 when given; with 3D T1
    + FLAIR given, no visit or subject reaches the sets inside it first. Without either, every given set."""
    lead = [key for key in LEADS if key in sets]
    if "t1_flair" in sets:
        return lead
    return lead or list(sets)


def match(s, file, visits):
    """The tests matched to the described visits: every row with its outcome and subject, and every described subject
    with its tests, its pairs and flags, its timeline row and group, in timeline order."""
    by_subject = {}
    for v in visits:
        by_subject.setdefault(v["subject"], []).append(v)
    found = index(by_subject)
    rows, kept, tests = [], {}, {subject: [] for subject in by_subject}
    for r in file["rows"]:
        subjects = matches(r["subject"], found) if r["subject"] else set()
        if len(subjects) > 1:
            raise _ambiguous(1)  # check_subjects refused this already: described subjects are pipeline subjects
        subject = next(iter(subjects), None)
        outcome, differs = r["outcome"], False
        if outcome is None:
            # Duplicates by subject: two spellings of one subject (a lost leading zero) on one date are one test.
            key = (subject if subject is not None else ("cell", r["subject"]), r["day"])
            if key in kept:
                outcome, differs = "duplicate", r["value"] != kept[key]["value"]
            else:
                kept[key] = r
        rows.append(dict(r, outcome=outcome, matched=subject, differs=differs))
        if outcome is None and subject is not None:
            tests[subject].append((r["day"], r["value"], r["file_row"]))
    records = []
    for subject, own in by_subject.items():
        own.sort(key=lambda v: v["day"])
        mine = sorted(tests[subject])
        record = {"subject": subject, "visits": own, "tests": mine, "sets": _record(own, mine, s)}
        order = group_order(s["sets"])
        qualifying = [key for key in order if record["sets"][key]["picks"][s["main"]] is not None]
        record["group"] = qualifying[0] if qualifying else None
        record["extras"] = [key for key in qualifying if key not in (record["group"], "t1")]
        record["flags"] = flags(record, s)
        records.append(record)
    rank = group_order(s["sets"])
    records.sort(key=lambda r: (rank.index(r["group"]) if r["group"] else len(rank), r["visits"][0]["day"],
                                r["subject"]))
    for k, record in enumerate(records, 1):
        record["row"] = k
    return {"settings": s, "file": file, "rows": rows, "subjects": records}


# ---- counts only -------------------------------------------------------------------------------------------------

def read_counts(result):
    """The file's counts: rows by outcome, and subjects matched to a described subject or not."""
    rows, records = result["rows"], result["subjects"]
    outcomes = Counter(r["outcome"] for r in rows)
    matched = {r["matched"] for r in rows if r["matched"] is not None}
    unmatched = {r["subject"] for r in rows if r["subject"] and r["matched"] is None}
    return {"rows": len(rows), "tests": outcomes[None], **{name: outcomes[name] for name in OUTCOMES},
            "differing": sum(r["differs"] for r in rows), "subjects": len(matched) + len(unmatched),
            "matched": len(matched), "unmatched": len(unmatched), "described": len(records),
            "without_test": sum(not r["tests"] for r in records),
            "described_tests": sum(len(r["tests"]) for r in records),
            "with_test": sum(bool(r["tests"]) for r in records)}


def counts(result):
    """Every number of the measure plots and the summary block: column sums of the subjects' flags."""
    s, records = result["settings"], result["subjects"]
    sums = Counter()
    for record in records:
        sums.update({k: int(v) for k, v in record["flags"].items()})
    sets = []
    for key in s["sets"]:
        sets.append({"key": key, "name": MEASURE_SET_NAMES[key], "subjects": len(records),
                     **{f"visits_{n}plus": sums[f"{key}_sessions_{n}plus"] for n in VISIT_STEPS},
                     "windows": {w: sums[f"{key}_w{w}"] for w in s["sensitivity"]},
                     "spans": {step: sums[f"{key}_span_{flag}"] for step, flag in SPAN_STEP_FLAGS.items()},
                     "min_spans": [{"years": y, "days": d, "pair": sums[f"{key}_ge{number(y)}y"],
                                    "windows": {w: sums[f"{key}_ge{number(y)}y_w{w}"] for w in s["widest"]}}
                                   for y, d in zip(s["min_years"], s["min_days"])]})
    return {"settings": s, "subjects": len(records), "with_test": sum(bool(r["tests"]) for r in records),
            "two_visits": any(c["visits_2plus"] for c in sets), "sets": sets}


def skip(m):
    """Why the measure plots are not drawn, or ''."""
    if not m["subjects"]:
        return "no subject"
    if not m["with_test"]:
        return "no subject has a test"
    return "" if m["two_visits"] else "no subject has two sessions with a scan set"


def timeline_skip(m):
    """Why the measure timeline is not drawn, or ''."""
    if not m["subjects"]:
        return "no subject"
    return "" if m["with_test"] else "no subject has a test"


def criteria(result):
    """criteria.json's measure key: the options as given and resolved, and the file's digest and counts. Not its
    path or name."""
    s, file, c = result["settings"], result["file"], read_counts(result)
    resolved = {k: s[k] for k in ("column", "subject_column", "date_column", "date_order", "name", "windows")}
    resolved.update(main_window=s["main"], side=s["side"], min_years=s["min_years"], min_days=s["min_days"],
                    sets=s["sets"], sensitivity_windows=s["sensitivity"])
    return {"given": s["given"], "resolved": resolved,
            "file": {"sha256": file["sha256"], "encoding": file["encoding"], "delimiter": file["delimiter"],
                     "rows": c["rows"], "tests": c["tests"], "blank_values": c["blank_value"],
                     "no_subject_id": c["no_subject_id"], "unreadable_dates": c["unreadable_date"],
                     "duplicates": c["duplicate"], "duplicates_differing": c["differing"], "subjects": c["subjects"],
                     "matched_subjects": c["matched"], "unmatched_subjects": c["unmatched"],
                     "described_without_test": c["without_test"]}}


# ---- data/ -------------------------------------------------------------------------------------------------------

def _iso(day):
    return date.fromordinal(day).isoformat() if day is not None else None


# 0.24.0: the measure files' columns say session where they said visit (measure_tests.csv's <set>_w<W>_session;
# measure_subjects.csv's sessions, <set>_sessions, <set>_first_session, <set>_last_session, <set>_w<W>_later_session
# and the flags <set>_sessions_<n>plus).
def test_fields(s):
    return ["file_row", "counted", "reason", "matched", "subject_id", "matched_subject", "date", "test_date",
            "value", *[f"{key}_w{w}_{part}" for key in s["sets"] for w in s["widest"]
                       for part in ("session", "gap_days")]]


def subject_fields(s):
    names = ["row", "subject_id", "group", "sessions", "tests"]
    for key in s["sets"]:
        names += [f"{key}_sessions", f"{key}_first_session", f"{key}_last_session", f"{key}_first_to_last_days"]
    for key in s["sets"]:
        names += [f"{key}_w{w}_{part}" for w in s["widest"]
                  for part in ("later_session", "span_days", "test_date", "gap_days", "value", "test_near_earlier")]
    empty = {"sets": {key: {"days": [], "picks": {w: None for w in s["sensitivity"]}} for key in s["sets"]}}
    return names + list(flags(empty, s))


def test_rows(result):
    """measure_tests.csv: one row per row of the file, in file order. A row whose subject matches no described
    subject keeps only its row number, outcome and matched (false)."""
    s = result["settings"]
    by_subject = {r["subject"]: r for r in result["subjects"]}
    out = []
    for r in result["rows"]:
        row = {"file_row": r["file_row"], "counted": r["outcome"] is None, "reason": r["outcome"] or "",
               "matched": r["matched"] is not None}
        if r["matched"] is not None:
            row.update(subject_id=r["subject"], matched_subject=r["matched"], date=r["date"], test_date=_iso(r["day"]),
                       value=r["value"])
            if r["outcome"] is None:
                record = by_subject[r["matched"]]
                for key in s["sets"]:
                    for w in s["widest"]:
                        visit = nearest_visit(record["sets"][key]["days"], r["day"], w, s["side"])
                        if visit is not None:
                            row[f"{key}_w{w}_session"] = _iso(visit)
                            row[f"{key}_w{w}_gap_days"] = r["day"] - visit
        out.append({k: fmt(row.get(k)) for k in test_fields(s)})
    return out


def subject_rows(result):
    """measure_subjects.csv: one row per described subject, in timeline order: row is its row of the timeline,
    which 0.12.1 labels with its subject ID."""
    s = result["settings"]
    out = []
    for record in result["subjects"]:
        row = {"row": record["row"], "subject_id": record["subject"], "group": record["group"] or "none",
               "sessions": len(record["visits"]), "tests": len(record["tests"])}
        for key in s["sets"]:
            days = record["sets"][key]["days"]
            row[f"{key}_sessions"] = len(days)
            if days:
                row.update({f"{key}_first_session": _iso(days[0]), f"{key}_last_session": _iso(days[-1]),
                            f"{key}_first_to_last_days": days[-1] - days[0]})
            for w in s["widest"]:
                p = record["sets"][key]["picks"][w]
                if p:
                    row.update({f"{key}_w{w}_later_session": _iso(p["later"]), f"{key}_w{w}_span_days": p["span"],
                                f"{key}_w{w}_test_date": _iso(p["test"][0]), f"{key}_w{w}_gap_days": p["gap"],
                                f"{key}_w{w}_value": p["test"][1], f"{key}_w{w}_test_near_earlier": p["near_earlier"]})
        row.update(record["flags"])
        out.append({k: fmt(row.get(k)) for k in subject_fields(s)})
    return out


def timeline(result):
    """The measure timeline's lanes, in row order: visits (day, icon: the first set in group_order the visit has,
    'other' for a T1 or FLAIR with no given set, or None, not drawn), tests (day, paired), the pair at the main window
    of the subject's group set (earlier day, later day), and the modalities its other qualifying sets add (extras).
    Days and (0.12.1) each row's subject ID, its label, so it is drawn only beside the other figures with IDs: into
    data/ until 0.16.1, into plots/ since 0.17.0 (timeline_plot), never into plots/deidentified/."""
    s = result["settings"]
    order = group_order(s["sets"])
    lanes = []
    for record in result["subjects"]:
        visits = []
        for v in record["visits"]:
            keys = [k for k in order if k in measure_visit_sets(v)]
            other = v["modalities"].get("T1") or v["modalities"].get("FLAIR")
            visits.append((v["day"], keys[0] if keys else "other" if other else None))
        group = record["group"]
        p = record["sets"][group]["picks"][s["main"]] if group else None
        lanes.append({"row": record["row"], "subject": record["subject"], "group": group, "visits": visits,
                      "tests": [(t[0], p is not None and t == p["test"]) for t in record["tests"]],
                      "pair": (record["sets"][group]["days"][0], p["later"]) if p else None,
                      "extras": [ADDED[k] for k in record["extras"] if k in ADDED]})
    return {"lanes": lanes, "sets": order, "leads": lead_sets(s["sets"]), "name": s["name"], "main": s["main"],
            "side": s["side"]}


def timeline_plot(result, m, head=()):
    """The measure timeline as one of summarize's plots (0.17.0): plots.write draws it into plots/ beside the
    timelines labelled by subject ID (measure_timeline.write: a PNG per page and one PDF), and never into
    plots/deidentified/; --no-data leaves it out with them. Its data are timeline's lanes and (0.24.0) head,
    summarize's head lines, which start its subtitle; no table. Skipped with timeline_skip's reason. Until 0.16.1
    write_data drew it into data/."""
    lanes = timeline(result)
    holds = measure_holds(lanes["lanes"], result["settings"]["name"])  # 0.26.0: after the Included line
    return Plot("measure_timeline", "measure_timeline", "measure timeline", f"{result['settings']['name']}: MRI "
                "sessions and tests", "", None, [], timeline_skip(m), dict(lanes, head=list(head), holds=holds))


def write_data(folder, result):
    """data/'s measure files: the two CSVs (0.17.0: the measure timeline is drawn into plots/, timeline_plot)."""
    s = result["settings"]
    reports.write_csv(folder / FILES[0], test_rows(result), test_fields(s))
    reports.write_csv(folder / FILES[1], subject_rows(result), subject_fields(s))

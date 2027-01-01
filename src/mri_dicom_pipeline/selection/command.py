"""The select command: one acquisition per modality folder (design: scan selection, section 7).

Reads prepared and converted sessions, never changes them, and writes its own
reports (selection.csv, selection_volumes.csv) to the output root. With
--publish it also builds the output tree: each modality folder holds one
acquisition, and every other volume goes to OTHER/<modality>/ or
OTHER/UNCLASSIFIED/. Files are copies of the published NIfTI outputs.

The sessions of one subject on one date (20260725, 20260725_2) are one visit:
their scans are ranked together and published to Selected/Subjects/<id>/<date>/
(owner request, 2026-11-19).

With --bids the same decisions are named and arranged as a BIDS dataset instead,
sub-<id>/ses-<date>/ under PROJECT_ROOT/BIDS (bids.py; design: BIDS output).
"""

from __future__ import annotations

import csv
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import signal
import time
import uuid

from .. import __version__, burned_in, config, convert, fsutil, nifti, receipts, recovery, reports, roster
from . import bids, identity
from . import metadata as meta
from . import rules
from ..state import State, refuse_moved_project

OVERRIDE_ROLES = set(rules.RANKED) | set(rules.FOLLOWING)
# SELECTOR_VERSION is in every selection manifest, so changing it republishes every visit. It is built from
# SELECTION_RELEASE, not from the package version: set SELECTION_RELEASE to the release's package version
# whenever a change can alter what select writes (decisions, manifests, exported files, the decision columns
# of the reports). A release that changes none of these, such as 0.4.0 (prepare only), keeps it. 0.5.0: a
# structural role folder holds one image (rules.withheld). 0.6.0: rules revision 5 (fewer review choices).
# 0.7.0 (the review command, which only reads what select wrote) keeps it, and so does 0.8.0 (the review pages and
# prepare's duplicates), and 0.9.0 (selection_run.json beside the reports, and the cohort command, which only reads
# them: the run record is no input to any decision, manifest, receipt or "unchanged" check). 0.10.0 keeps it too: the
# summarize command reads what select reads and fills its header cache through select's own function, and the plots
# read select's reports; the steps moved out of _run (visits_in_state, read_visit, merge_visit, analyze_visit) are
# unchanged; and so does 0.10.1, which changes only how the plots and the summary text show what was counted, and
# 0.11.0, which adds summarize --measure and changes nothing select reads or writes, and 0.12.0, which folds cohort
# into summarize: it reads select's reports as cohort did and writes summary/ beside them, which .bidsignore lists;
# and 0.12.1, which draws a copy of summarize's timelines into its data/ folder, labelled with the subject IDs; and
# 0.13.0, which changes only how summarize's plots look and adds a timeline per scan set, and 0.13.1, which
# marks only the main window in the measure plots. 0.14.0: rules revision 6 (3D T1 slices up to 1.5 mm), so every
# visit is republished once. 0.15.0 changes only summarize (a scan set with T1_POST, T1_POST among its default
# modalities, a timeline of seven modalities), and keeps it. 0.16.0 changes only summarize (the plots of what holds
# data back and of select's outcomes, read from what summarize already reads); prepare's texts are unchanged (two of
# them moved into functions, byte for byte), and it keeps it. 0.16.1 changes only how summarize's timelines are drawn
# (a colour per modality, the review box's outline, the problem and measure timelines' fixes), and keeps it, and so
# does 0.17.0, which changes only summarize's folder layout and plots (plots/ with the subject IDs and
# plots/deidentified/ to share, calendar years, the box fill, the set timelines' visits, the span panel). 0.18.0 adds
# the export command, which only reads a BIDS root, and keeps it; its one change to select is .bidsignore's folder
# lines (cohort and summary, without a trailing slash), a dataset file that no manifest or receipt records. 0.19.0:
# rules revision 7 (one sitting in several ZIPs: the sessions of one sitting share a clock and the scanner's series
# numbers, and are one exam for duplicates, contrast and linking), so every visit is republished once. 0.20.0 changes
# only where prepare sets ZIPs aside (Subjects/<ID>/ in HELD_FOR_REVIEW, CORRUPTED_FILE and DUPLICATES, with a CSV
# each), which select never reads, and keeps it. 0.21.0: rules revision 8 (a session's clock across midnight, one
# sitting needs one scanner, a reviewer's none goes stale when a new eligible candidate appears, and the warnings
# sessions_one_sitting and new_candidates_since_review), so every visit is republished once.
# 0.22.0 adds recovered exam dates to prepare's damaged ZIP report, which select never reads, and keeps it.
# 0.23.0 republishes descriptions through changed conversion receipts and keeps it. 0.29.2: rules revision 9 (a
# reviewer's exclude row holds for derived maps), so every visit is republished once. 0.29.3: rules
# revision 10 (a series in two sessions of a visit, and a field map from another session), the same.
# 0.29.4: rules revision 11 (a QSM map waits for its source's review), the same.
# 0.29.5: rules revision 12 (more on exams in several uploads), the same.
# 0.29.6: rules revision 13 (contrast words in series names), the same.
# 0.30.0 keeps it: protocol_change also compares TR, TE, TI and the flip angle. The column is worked out after the
# visits are published, from the rows of one run, and is in no manifest, receipt or "unchanged" check; and summarize's
# protocol check only reads.
# 0.32.0 keeps rules revision 13 and changes what select writes: a volume marked as a screenshot, secondary capture or
# scanned document (burned_in.py) carries the warning burned_in_text, on its volume row and on the role row it is
# selected for, and a BIDS root never holds it (bids.EXPORTER_REVISION 3: omitted, burned_in_text). No decision
# changes; every visit is republished once.
# 0.33.2: rules revision 14 (W_O, W O and W/0 say without contrast), and a workstation's capture stored as an MR image
# is marked and left out of a BIDS root like the others (bids.EXPORTER_REVISION 4). Every visit is republished once.
# 0.33.3 keeps it: only a BIDS root's manifests change (bids.EXPORTER_REVISION 5), so the default layout stays as it is.
# 0.33.4: rules revision 15 (a marked picture no longer takes part where a real scan can be chosen: decide_visit; and a
# reformat or a projection of a map is no second map), the warnings burned_in_text_set_aside and
# contrast_tag_name_disagree, and a BIDS root's manifests as bids.EXPORTER_REVISION 6. Every visit is republished once.
# 0.33.5: rules revision 16 (the names decide the contrast where every series of an exam has the agent tag, and more
# and fewer contrast words in them), the same. bids.EXPORTER_REVISION stays: export still takes a root of 0.33.4.
SELECTION_RELEASE = "0.33.5"
SELECTOR_VERSION = f"{SELECTION_RELEASE}+rules{rules.RULES_REVISION}"
SELECTION_FIELDS = [
    "subject_id", "session", "sessions", "role", "outcome", "decided_by", "candidate_id", "source", "n_files",
    "rule_recommendation", "runner_up", "n_candidates", "n_eligible", "reasons", "warnings", "series_numbers",
    "family", "tier", "contrast_phase", "contrast_evidence", "orientation", "mr_acq", "native_mm", "n_echoes",
    "has_phase", "n_dirs", "b_max", "link_rung", "manufacturer", "model", "field_t", "software", "protocol_change",
    "profile", "profile_version", "profile_sha256", "selector_version"]
VOLUME_FIELDS = [
    "subject_id", "session", "volume_id", "source", "folder", "role", "role_rule", "family", "kind", "part",
    "echo_te_ms", "acquisition_id", "duplicate_of", "derived_group_id", "link_state", "link_rung", "link_parent",
    "link_candidates", "candidate_id", "tier", "eligible", "exclusion_reasons", "rank", "fate", "selected_path",
    "export_status", "export_reason", "published",
    "series_number", "image_type", "mr_acq", "scan_seq", "seq_var", "seq_name", "tr_ms", "te_ms", "ti_ms",
    "flip_deg", "orientation", "grid_mm", "native_mm", "gap_mm", "n_slices", "n_volumes", "extent_mm",
    "uniform_spacing", "eq_companion", "b0", "shells", "b_max", "n_dirs", "pe_dir", "contrast_phase",
    "contrast_evidence", "desc_tokens", "manufacturer", "model", "field_t", "software", "variant",
    "has_acq_matrix", "has_phase_dir", "has_image_type_text", "warnings"]
CHANGE_FIELDS = ("manufacturer", "model", "field_t", "family", "mr_acq")
# The protocol check (0.30.0): the four sequence settings protocol_change compares besides CHANGE_FIELDS and the voxel
# size, under the names selection_volumes.csv gives them, and how far two values may be apart and still be one value
# (a share of the larger one). summarize's odd settings (summarize.settings) use both, so a difference that is a
# change between two sessions is a difference between two scans of a type too.
CHANGE_SETTINGS = ("tr_ms", "te_ms", "ti_ms", "flip_deg")
SETTING_TOLERANCE = 0.05
# How the run that wrote selection.csv ran, for the cohort command (0.9.0; summarize --output-root since 0.12.0).
# Written after selection.csv, never read back by select.
RUN_RECORD = "selection_run.json"
RUN_RECORD_FORMAT = 1
# Header times are seconds after each session's first scan. In a visit, each later sitting's times and series
# numbers are moved past the earlier ones', so timing rules (contrast phase, repeat order) see the _2 study as the
# later one, as preparation names it, without storing times of day. The sessions of one sitting share its clock and
# keep the scanner's series numbers (visit_series).
VISIT_GAP_S = 86400
VISIT_NUMBER_GAP = identity.VISIT_NUMBER_GAP  # rule 5 needs it to tell a session's series number 0


def session_order(label):
    """Position of a session within its date: 20260725 is 1, 20260725_2 is 2."""
    _, _, suffix = label.partition("_")
    return int(suffix) if suffix.isdigit() else 1


def session_sitting(series):
    """(sitting_key, t0_after_study_s) shared by every record of one session, or None (metadata.read_series).
    summarize counts the sitting keys found under more than one subject from it (0.21.0)."""
    found = {(r.get("sitting_key"), r.get("t0_after_study_s")) for r in series.values()}
    if len(found) != 1:
        return None
    [(key, offset)] = found
    return None if key is None or offset is None else (key, offset)


def session_scanners(series):
    """The (manufacturer, model, field strength) tuples of a session's records that have a model and ORIGINAL in their
    image type (0.21.0): the scanner a sitting's sessions must share. A derived series can carry another field
    strength or model in a genuine split export, so derived records do not count."""
    return {(r.get("manufacturer"), r.get("model"), r.get("field_t")) for r in series.values()
            if r.get("model") and "ORIGINAL" in (r.get("image_type") or [])}


def visit_sittings(parts):
    """The sitting number of each session of a visit, in session order (visit_series).

    Sessions whose records share one sitting_key are one sitting when they share a scanner (0.21.0, rules revision
    8): each session joins the first earlier sitting with its key that shares at least one of its scanner tuples
    (session_scanners), or the first one with its key when either side has no such tuple (as 0.19.0 joined them all).
    A session that shares no tuple with any sitting of its key starts a sitting of its own, as a different exam does.
    Before that, a session that holds a series of an earlier one (the archive kept its SeriesInstanceUID) is of that
    one's sitting, whatever its key and scanner (0.29.3): the same series is the same scan. A session that belongs to
    two earlier sittings, by its series or by its key, shows that they are one, and joins them (0.29.5).
    Any other session without a sitting is a sitting of its own.
    Sittings are numbered in session order, by first appearance
    ([a, b, a] gives 0, 1, 0).
    """
    found, sittings = [], []  # found: [keys, the scanner tuples of its sessions] per sitting number
    for k, series in enumerate(parts):
        sitting, scanners = session_sitting(series), session_scanners(series)
        same = {sittings[j] for j in range(k) if series.keys() & parts[j].keys()}
        if sitting and not any(sitting[0] in found[n][0] for n in same):
            same.update([n for n, (keys, tuples) in enumerate(found) if sitting[0] in keys
                         and (not tuples or not scanners or tuples & scanners)][:1])
        number = min(same, default=len(found))
        if not same:
            found.append((set(), set()))
        for n in same - {number}:
            for mine, theirs in zip(found[number], found[n]):
                mine |= theirs
                theirs.clear()
            sittings = [number if s == n else s for s in sittings]
        if sitting:
            found[number][0].add(sitting[0])
        found[number][1].update(scanners)
        sittings.append(number)
    order = list(dict.fromkeys(sittings))
    return [order.index(s) for s in sittings]


def _offset(a, b):
    """The seconds to add to session b's times to have them on session a's clock, by the time field of a series that
    both hold (the acquisition time, else the series time), or None."""
    for field in ("acq_rel_s", "series_rel_s"):
        for key in sorted(a.keys() & b.keys()):
            if None not in (a[key].get(field), b[key].get(field)):
                return a[key][field] - b[key][field]
    return None


def _clock_shifts(parts, sittings):
    """The seconds to add to each session's times, so that a sitting's sessions share one clock from its first series:
    by their t0_after_study_s when two sessions have one sitting key, else by a series that both hold (0.29.3).

    None for a session that nothing aligns with the others of its sitting (0.29.5): its times can't be compared with
    theirs. The sessions that keep their times are the aligned ones with the most series."""
    own = [session_sitting(series) for series in parts]
    result = [None] * len(parts)
    for number in dict.fromkeys(sittings):
        waiting = [k for k, s in enumerate(sittings) if s == number]
        clocks = []  # {session: its shift} per group of sessions that align with one another
        while waiting:
            clock = {waiting.pop(0): 0}
            while True:
                by_key = ((k, clock[j] + own[k][1] - own[j][1]) for k in waiting for j in clock
                          if own[k] and own[j] and own[k][0] == own[j][0])
                by_series = ((k, clock[j] + offset) for k in waiting for j in clock
                             if (offset := _offset(parts[j], parts[k])) is not None)
                k, shift = next(by_key, None) or next(by_series, (None, None))
                if k is None:
                    break
                clock[k] = shift
                waiting.remove(k)
            clocks.append(clock)
        kept = max(clocks, key=lambda clock: sum(len(parts[k]) for k in clock))
        for k, shift in kept.items():
            result[k] = round(shift - min(kept.values()), 3)
    return result


def one_sitting(series):
    """True when two or more sessions of a visit's merged records (visit_series) are one sitting: its role rows carry
    the warning sessions_one_sitting (0.21.0)."""
    parts = {}
    for r in series.values():
        if r.get("visit_sitting") is not None:
            parts.setdefault(r["visit_sitting"], set()).add(r.get("visit_part"))
    return any(len(found) > 1 for found in parts.values())


def visit_series(parts):
    """One visit's series records, from each session's records in session order. The records are not changed: a
    multi-session visit's are copies.

    A sitting is one exam on the scanner. Separate exports of one exam (scans downloaded one at a time) are separate
    studies to the archive, so preparation makes each a session, but they keep the exam's StudyDate and StudyTime:
    sessions whose records share one sitting_key and a scanner, or a series, are one sitting (visit_sittings). Any
    other session without a sitting is a sitting of its own.

    Each record of a multi-session visit names its session's position as visit_part and its sitting's as
    visit_sitting. Session k in sitting s gets s x VISIT_GAP_S added to its times, plus its t0_after_study_s minus
    the smallest among that sitting's sessions, so a sitting's sessions share one clock from its first series; and
    s x VISIT_NUMBER_GAP added to its series numbers, so they keep the scanner's numbers within the sitting. When
    every session is its own sitting, s is k and every number is 0.18.0's. A session whose clock can't be aligned with
    its sitting's (_clock_shifts) has no times; what its bolus times say is kept as bolus_phase, and its acquisition
    times as own_rel_s, for comparing its series with one another (identity.seconds_between).

    A series can be in two sessions (0.29.3): a scan downloaded alone, then again with the whole exam, where the
    archive kept its SeriesInstanceUID. Each keeps a record, the later ones under KEY@<part> (series_ref), so the rules
    for duplicate copies see two acquisitions; a session's references (ref_series_keys) are to its own records.
    """
    if len(parts) == 1:
        return parts[0]
    sittings = visit_sittings(parts)
    shifts = _clock_shifts(parts, sittings)
    merged = {}
    for k, series in enumerate(parts):
        s = sittings[k]
        delta = shifts[k]
        renamed = {key: f"{key}@{k}" for key in series if key in merged}
        for key, record in series.items():
            record = dict(record, visit_part=k, visit_sitting=s)
            if renamed:
                record["series_key"] = renamed.get(key, record.get("series_key"))
                if record.get("ref_series_keys"):
                    record["ref_series_keys"] = [renamed.get(ref, ref) for ref in record["ref_series_keys"]]
            if delta is None and None not in (record.get("bolus_rel_s"), record.get("acq_rel_s")):
                record["bolus_phase"] = identity.bolus_phase(record)
            if delta is None:
                record["own_rel_s"] = record.get("acq_rel_s")
            for field in ("acq_rel_s", "series_rel_s", "bolus_rel_s"):
                if delta is None:
                    record[field] = None
                elif record.get(field) is not None:
                    if delta:
                        record[field] = round(record[field] + delta, 3)
                    if s:
                        record[field] += s * VISIT_GAP_S
            if s and record.get("series_number") is not None:
                record["series_number"] += s * VISIT_NUMBER_GAP
            merged[renamed.get(key, key)] = record
    return merged


def series_ref(series, key, part):
    """The key in visit_series's records of the series key of session part."""
    renamed = f"{key}@{part}"
    return renamed if renamed in series else key


class SourceChanged(ValueError):
    """A published NIfTI output no longer matches its conversion inventory."""


def fmt(value):
    """Fixed formatting for CSV cells: no exponent noise, booleans as true/false."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return ("%.3f" % value).rstrip("0").rstrip(".")
    if isinstance(value, (list, tuple, set)):
        return ";".join(fmt(x) for x in value)
    return str(value)


def load_subjects(path, column):
    """Subject IDs from a CSV with a header row (7.1, --subjects)."""
    with Path(path).open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if column not in (reader.fieldnames or []):
            raise ValueError(f"Subject list {path} has no {column!r} column")
        found = set()
        for line, row in enumerate(reader, 2):
            subject = (row.get(column) or "").strip()
            if not subject:
                continue
            if not roster.valid_id(subject):
                raise ValueError(f"Subject list row {line}: invalid {column}")
            found.add(subject)
    if not found:
        raise ValueError(f"Subject list {path} contains no subject IDs")
    return found


CANDIDATE_ID = re.compile(r"[0-9a-f]{12}")
# The overrides file's optional last column (0.21.0): the candidate IDs a review sheet's row showed, separated by
# spaces, which review --apply writes for every choose and none.
SEEN = "seen_candidates"


def load_overrides(path):
    """{(subject, session): {role: {"choose", "none", "exclude", "seen"}}} from the reviewers' CSV (6.8).

    seen (0.21.0): the candidate IDs of the choose or none row's seen_candidates cell, a frozenset, or None when the
    cell is empty or the column absent (a hand-written row: no stale check, as before 0.21.0). An exclude row's cell
    is checked and not used. A candidate that one row chooses and another excludes is refused (in either order).
    """
    path = Path(path)
    if not path.exists():
        return {}
    result, chosen, excluded = {}, {}, {}
    with path.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        needed = {"subject_id", "session", "role", "action", "candidate_id"}
        if not needed <= set(reader.fieldnames or []):
            raise ValueError(f"Overrides file {path} needs columns: {', '.join(sorted(needed))}")
        for line, row in enumerate(reader, 2):
            values = {k: (row.get(k) or "").strip() for k in needed}
            if not any(values.values()):
                continue

            def fail(message):
                raise ValueError(f"Overrides file {path}, row {line}: {message}")

            try:
                key = roster.parse_key(f"{values['subject_id']}/{values['session']}")
            except ValueError:
                fail("invalid subject_id or session")
            role, action, candidate = values["role"], values["action"], values["candidate_id"]
            if role not in OVERRIDE_ROLES:
                fail(f"role must be one of {', '.join(sorted(OVERRIDE_ROLES))}")
            if action not in ("choose", "exclude", "none"):
                fail("action must be choose, exclude or none")
            if action == "none" and candidate:
                fail("candidate_id must be empty for none")
            if action != "none" and not CANDIDATE_ID.fullmatch(candidate):
                fail("candidate_id must be a 12-character ID from the selection reports")
            seen = (row.get(SEEN) or "").split() if isinstance(row.get(SEEN), str) else []
            if not all(CANDIDATE_ID.fullmatch(i) for i in seen):
                fail(f"{SEEN} must list 12-character candidate IDs separated by spaces")
            entry = result.setdefault(key, {}).setdefault(role, {"choose": None, "none": False, "exclude": set(),
                                                                 "seen": None})
            if action in ("choose", "none") and (entry["choose"] or entry["none"]):
                fail("a second choose/none row for this session and role")
            if action == "choose" and candidate in entry["exclude"]:
                other = excluded[(key, role, candidate)]
                fail(f"it chooses the candidate that row {other} excludes; a candidate can't be chosen and excluded: "
                     "delete one of the two rows")
            if action == "exclude" and candidate == entry["choose"]:
                fail(f"it excludes the candidate that row {chosen[(key, role)]} chooses; a candidate can't be chosen "
                     "and excluded: delete one of the two rows")
            if action == "choose":
                entry["choose"], chosen[(key, role)] = candidate, line
            elif action == "none":
                entry["none"] = True
            else:
                entry["exclude"].add(candidate)
                excluded.setdefault((key, role, candidate), line)
            if action != "exclude":
                entry["seen"] = frozenset(seen) or None
    return result


def _list(text, convert_item=str, name="value"):
    if text is None:
        return None
    items = [x.strip() for x in str(text).split(",") if x.strip()]
    if not items:
        raise ValueError(f"--{name} needs at least one value")
    try:
        return [convert_item(x) for x in items]
    except ValueError:
        raise ValueError(f"--{name}: {text!r} is not a comma-separated list of numbers") from None


def options_from(cfg):
    """Command-line selection options as profile options (rules.load_profile)."""
    return {"modalities": _list(cfg.modalities, name="modalities"), "extras": cfg.extras,
            "complete_only": cfg.complete_only, "field_strength": _list(cfg.field_strength, float, "field-strength"),
            "manufacturer": _list(cfg.manufacturer, name="manufacturer"),
            "require": {"mr_acq": "3D" if cfg.three_d_only else None, "isotropic": cfg.isotropic,
                        "max_voxel_mm": cfg.max_voxel_mm, "min_directions": cfg.min_directions,
                        "no_fallback": cfg.no_fallback}}


HELD_BY_PREPARE = "held by prepare"
HELD_BY_CONVERT = "held by convert"


def open_holds(state):
    """{session key: reason} of the sessions convert would refuse now (0.21.0), from the issues prepare and convert
    left (a chain runs both before select, so they are current; the reference CSV's rules are not derived again):

    - an open blocking prepare issue for the subject and session (convert.prepare_blocked, the set plan_convert
      holds): "held by prepare";
    - else an open convert hold on the session (its convert: issue with one of convert.HOLD_REASONS): "held by
      convert: <its reason>", up to the reason's first semicolon (the advice after it is left out, so the reasons
      cell, a ;-separated list, reads it as one item).

    A convert: issue of a failed or stopped conversion is no hold: convert keeps a complete conversion then.
    """
    holds = {}
    for key, issue in state.data["issues"].items():
        reason = issue.get("reason")
        if key.startswith("convert:") and reason in convert.HOLD_REASONS:
            holds[key[len("convert:"):]] = f"{HELD_BY_CONVERT}: {reason.split(';', 1)[0].strip()}"
    for subject, label in convert.prepare_blocked(state.data["issues"]):
        holds[f"{subject}/{label}"] = HELD_BY_PREPARE
    return holds


def readiness(entry, cfg, blocked, intent_keys, profile, holds=None):
    """('', conversion record) when the session can be evaluated, else (reason, None) (7.2).

    holds (open_holds, 0.21.0): a session convert would refuse now is not ready either, also when it was converted
    before the hold. Open recovery takes precedence over an absent folder or an old receipt."""
    key = f"{entry['subject_id']}/{entry['label']}"
    if key in blocked or key in intent_keys:
        return "recovery_open", None
    conversion = convert.complete_record(entry, cfg.niftis / "Subjects" / entry["subject_id"] / entry["label"])
    if conversion is None:
        return "not_converted", None
    if not receipts.fast_valid(conversion, "convert", cfg.audit):
        return "output_modified", None
    if conversion.get("source_sha256") != entry.get("content_sha256"):
        return "needs_conversion", None
    if not receipts.fast_valid(entry.get("extraction") or {}, "extract", cfg.audit):
        return "extraction_invalid", None
    if (holds or {}).get(key):
        return holds[key], None
    if conversion.get("accepted_errors") and not profile["allow_accepted_partial"]:
        return "accepted_partial", None
    return "", conversion


# The steps of reading one visit, shared by select and summarize (0.10.0), so both see the same visits, readiness,
# header facts (through the one header cache, metadata.session_metadata) and identity.

def visits_in_state(state):
    """{(subject, date): [(key, entry), ...]}: the sessions of one subject on one date are one visit, its members in
    session order (owner request, 2026-11-19)."""
    visits = {}
    for key, entry in sorted(state.data["sessions"].items()):
        subject, label = entry.get("subject_id"), entry.get("label")
        if subject and label:
            visits.setdefault((subject, entry.get("date") or label.split("_", 1)[0]), []).append((key, entry))
    for members in visits.values():
        members.sort(key=lambda m: session_order(m[1]["label"]))
    return visits


def read_visit(cfg, members, blocked, intent_keys, profile, stop, on_error, holds=None):
    """(problems, parts) of one visit. Every session must be ready; the visit waits for the last one (7.2).

    parts: (conversion, series, volumes, cache_hit) per ready session, from metadata.session_metadata. problems:
    (label, reason) per session that is not ready or whose headers cannot be read; on_error(member_key, exception)
    is called for each of the latter. InterruptedError (a stop) propagates. holds: open_holds (0.21.0).
    """
    problems, parts = [], []
    for member_key, entry in members:
        reason, conversion = readiness(entry, cfg, blocked, intent_keys, profile, holds)
        if not reason:
            try:
                # A visit of several sessions needs each session's sitting (visit_series).
                parts.append((conversion, *meta.session_metadata(entry, conversion, cfg, stop, len(members) > 1)))
            except InterruptedError:
                raise
            except Exception as e:  # one unreadable session never stops the run (7.6)
                reason = f"metadata_read_failed:{type(e).__name__}"
                on_error(member_key, e)
        if reason:
            problems.append((entry["label"], reason))
    return problems, parts


def merge_visit(parts):
    """(conversions, series, volume records, all from the cache) of a visit whose sessions are all ready."""
    conversions = [conversion for conversion, _, _, _ in parts]
    series = visit_series([s for _, s, _, _ in parts])
    # The converter's token comes from the series, so a series in two sessions has it twice, and two files of one role
    # would get one name (_new_name): a later one is named after its session too (0.29.3).
    records, seen = [], set()
    for k, (_, _, volume_records, _) in enumerate(parts):
        own = [dict(r, series_ref=series_ref(series, r["sidecar"].get("source_series_key"), k)) for r in volume_records]
        for r in own:
            if r["token"] in seen:
                r["token"] = hashlib.sha256(r["relpath"].encode()).hexdigest()[:len(r["token"])]
        seen |= {r["token"] for r in own}
        records += own
    return conversions, series, records, all(hit for _, _, _, hit in parts)


def analyze_visit(series, records, profile):
    """The visit's identity.Session: its volumes, acquisitions, groups, roles and contrast phases (section 5)."""
    volumes = [identity.Volume(relpath=r["relpath"], sha256=r["sha256"], folder=r["folder"], token=r["token"],
                               companions=r["companions"], sidecar=r["sidecar"], dims=r["dims"],
                               gradients=r["gradients"], series=series.get(r["series_ref"]),
                               json_sha256=r["json_sha256"], burned_in=list(r.get("burned_in") or ()),
                               burned_in_tag_read=r.get("burned_in_tag_read", True),
                               capture_signs=list(r.get("capture_signs") or ()))
               for r in records]
    return identity.analyze(series, volumes, profile["roles"]["DWI"].get("min_tensor_directions", 6),
                            profile["contrast_unknown"])


# The outcomes of a role in which no real scan is chosen or waits for a choice (decide_visit).
NOTHING_REAL = frozenset({"missing", "no_eligible_candidate", "kept_all"})
# The warning on the row of a role that a picture was set aside from (decide_visit).
SET_ASIDE = "burned_in_text_set_aside"


def _resliced_scan(c):
    """A reformat of a scan, not of a map. It is never chosen, like every reformat, but its name can say pre or post."""
    return getattr(c, "kind", "") == "reformat" and rules.selection_role(c.role) not in (*rules.FOLLOWING, "QSM")


def pictures_of(session, named):
    """The pictures of a visit, {relpath: Volume}: the marked volumes that nothing shows to be a scan (decide_visit).
    session: the analysis of the whole visit. named: the candidate IDs that a reviewer chose.

    A scan can be marked by mistake (BurnedInAnnotation YES). So these are no pictures, whatever their marks:
    - the source of an unmarked map or reformat: nothing is made from a screenshot. Without its source a map goes to
      review or is tied to another scan, and so is a reformat whose name says pre or post, which then gives that scan
      the wrong phase. For such a reformat a possible source counts too;
    - a part of a scan that has unmarked parts, such as a phase image beside its magnitude. It is no candidate of its
      own, so it is in no scan's way;
    - a reformat of a scan. It is no candidate either, and its name can be all that says that the scan is postcontrast.
      One that is tied to no scan is a picture, or it could be tied to the wrong one when the pictures are gone.
    """
    def marked(c):
        return all(m.burned_in for m in c.members)

    scans = set(named)
    for g in session.groups:
        if not marked(g):
            scans |= {g.parent.id} if g.parent is not None else set()
            scans |= set(g.candidates) if g.kind == "reformat" and (g.series or {}).get("desc_phase") else set()
    found = [c for c in [*session.acquisitions, *session.groups]
             if marked(c) and c.id not in scans and not _resliced_scan(c)]
    found += [g for g in session.groups
              if marked(g) and _resliced_scan(g) and (g.parent is None or g.parent in found)]
    return {m.relpath: m for c in found for m in c.members}


def decide_visit(series, records, profile, overrides=None, accepted_partial=False, same_image=None):
    """(session, decisions, fates, info, aside) of one visit: analyze_visit and rules.decide_session, with the pictures
    after the scans (rules revision 15, 0.33.4).

    A picture is a volume marked as a screenshot, a secondary capture, a scanned document or a workstation's capture
    (burned_in.py), unless a real scan shows that it is a scan (pictures_of). A BIDS root never holds a marked
    volume, but until 0.33.3 it was a candidate like any scan: a picture named ADC beside the scanner's ADC map sent
    both to review, or was chosen before a real scan. Now the real scans are decided first, as if the visit held no
    picture. A picture takes part, as before, only in a role where that leaves nothing (NOTHING_REAL: a real map can be
    marked by mistake, and the default layout still copies one), and only when no real scan is worse off with it
    (keeps). Every other picture is set aside: aside holds those volumes, each with the fate excluded and the reason
    burned_in_text, and with the candidate ID it had, so the reports still list it. The row of its role has the warning
    SET_ASIDE.

    No real scan is lost with the pictures: when one that is chosen beside them would not be chosen without them, the
    visit is decided with all of them, as before. That is rare. For example, a minIP image that could be of a real SWI
    scan or of the picture of one was tied to neither, and without the picture it is a second minIP of the real scan.

    A reviewer can still choose a picture: one that a choose row names counts as a scan. An exclude row of a picture
    that is set aside anyway has done its work, and is no stale row.
    """
    overrides = overrides or {}
    pictures, candidates = {}, []
    if len({bool(r.get("burned_in")) for r in records}) == 2:  # with nothing else, or none, there is no choice to make
        whole = analyze_visit(series, records, profile)
        candidates = [*whole.acquisitions, *whole.groups]
        pictures = pictures_of(whole, {row.get("choose") for row in overrides.values()})

    def decide(out):
        """The visit decided without the volumes in out, a set of relpaths."""
        gone = {c.id for c in candidates if all(m.relpath in out for m in c.members)}
        rows = {role: dict(row, exclude=set(row.get("exclude") or ()) - gone) for role, row in overrides.items()}
        session = analyze_visit(series, [r for r in records if r["relpath"] not in out], profile)
        decisions, fates, info = rules.decide_session(session, profile, rows, accepted_partial, same_image)
        for role, row in overrides.items():
            if gone & set(row.get("exclude") or ()):
                decisions[role]["warnings"] = sorted({*decisions[role]["warnings"], "override_applied"})
        return session, decisions, fates, info

    def of(volume):
        return rules.selection_role((volume.acq or volume.group).role)

    def stray(volume):
        """A reformat that comes back with no scan: of a map, or tied to none. It is never chosen itself."""
        g = volume.group
        return g is not None and g.kind == "reformat" and (g.parent is None or not _resliced_scan(g))

    def result(d):
        return [d[k] for k in ("outcome", "decided_by", "candidate_id", "rule_recommendation", "reasons")]

    def keeps(new, alone):
        """Whether a role with a real scan to choose is no worse off with a picture in the visit than alone: decided the
        same, or the same scan is chosen and not as a fallback after a selection, or one that waited for review is."""
        if alone["winner"] is None:
            return result(new) == result(alone) or new["winner"] is not None and new["candidate_id"] not in marked
        return new["candidate_id"] == alone["candidate_id"] and (
            new["outcome"] == "selected" or alone["outcome"] != "selected")

    marked = {(v.acq or v.group).id for v in pictures.values()}
    aside = set(pictures)
    found = scans = decide(aside)
    empty = [role for role, d in scans[1].items() if d["outcome"] in NOTHING_REAL]
    for role in empty if aside else ():
        own = {name for name in aside if of(pictures[name]) == role and not stray(pictures[name])}
        if own and scans[1][role]["decided_by"] != "override":  # a reviewer's none stays the answer
            tried = decide(aside - own)
            if all(keeps(tried[1][r], d) for r, d in scans[1].items() if r not in empty):
                found, aside = tried, aside - own
    if aside:
        every = decide(set())
        if any(d["winner"] is not None and d["candidate_id"] not in marked
               and d["candidate_id"] != found[1][role]["candidate_id"] for role, d in every[1].items()):
            found, aside = every, set()  # a real scan that is chosen beside the pictures would be lost without them
    session, decisions, fates, info = found
    for name in sorted(aside):
        v = pictures[name]
        candidate = (v.acq or v.group).id
        fates[v] = {"fate": "excluded", "folder": "OTHER/" + v.role, "candidate_id": candidate}
        info[candidate] = {"reasons": [burned_in.OMITTED], "tier": None, "eligible": False, "rank": ""}
        decisions[of(v)]["warnings"] = sorted({*decisions[of(v)]["warnings"], SET_ASIDE})
        session.volumes.append(v)
    session.volumes.sort(key=lambda v: v.relpath)
    return session, decisions, fates, info, {pictures[name] for name in aside}


def bids_root(cfg, profile, logger):
    """The contrast agent of a --bids run after its checks (BIDS design 5.2), or None without --bids.

    A BIDS run refuses extras and roles it doesn't export, and writes only to an empty root or one
    with its marker; the first run records the agent and later runs reuse it. The default layout
    refuses a BIDS root.
    """
    if not cfg.bids:
        if (cfg.output / bids.MARKER).exists():
            raise ValueError(f"{cfg.output} holds a BIDS export; add --bids or choose another --output-root")
        return None
    if profile["extras"]:
        raise ValueError("--bids exports selections only; remove extras from the command line or the profile")
    refused = sorted(set(profile["modalities"] or ()) & bids.NOT_EXPORTED)
    if refused:
        raise ValueError(f"--bids does not export {', '.join(refused)}; leave it out of --modalities")
    marker = bids.read_marker(cfg.output)
    bids.check_root(cfg.output, marker)
    recorded = (marker or {}).get("contrast_agent")
    agent = cfg.bids_contrast_agent or recorded or "unknown"
    if recorded and recorded != agent:
        logger.warning("Contrast agent changed from %s to %s: post-contrast T1w files are renamed", recorded, agent)
    if not cfg.dry_run:
        bids.write_marker(cfg.output, agent)
    return agent


def _grid(cfg, v):
    try:
        return meta.nifti_grid(cfg.niftis / v.relpath)
    except (OSError, ValueError, EOFError):
        return None


def image_comparer(cfg, logger, key, cost):
    """same_image(a, b) for one visit's rules (rules.copies_match): True when the NIfTI files of two volumes
    have equal voxel bytes, equal geometry header fields and scaling equal within nifti.SCALING_REL_TOL
    (nifti.same_image).

    Each file is read at most once per visit, and nothing is kept between visits. A file that cannot be read
    matches nothing; the log names its volume ID, never its path. cost counts the pairs compared, the files
    read and the seconds spent, for the run's log.
    """
    signatures = {}

    def signature(v):
        if v.relpath not in signatures:
            started = time.monotonic()
            try:
                signatures[v.relpath] = nifti.image_signature(cfg.niftis / v.relpath)
            except (OSError, EOFError, ValueError) as e:
                signatures[v.relpath] = None
                logger.warning("Could not read volume %s of %s to compare duplicate copies (%s); they go to review",
                               v.vid, key, type(e).__name__)
            cost["files"] += 1
            cost["seconds"] += time.monotonic() - started
        return signatures[v.relpath]

    def same_image(a, b):
        cost["pairs"] += 1
        first = signature(a)
        if first is None:
            return False
        second = signature(b)
        return second is not None and nifti.same_image(first, second)

    return same_image


def _open_intent_keys(cfg):
    keys = set()
    for path in sorted(recovery.intents_dir(cfg.reports).glob("*.json")):
        try:
            keys.add(fsutil.read_json(path).get("key"))
        except (OSError, ValueError, AttributeError):
            pass
    return keys


def _volume_row(subject, label, v, fate, info, folder_name):
    candidate = fate["candidate_id"]
    result = info.get(candidate, {})
    tier = result.get("tier")
    return {
        "subject_id": subject, "session": label, **volume_facts(v), "candidate_id": candidate,
        "tier": tier[1]["name"] if tier else "", "eligible": result.get("eligible", ""),
        "exclusion_reasons": result.get("reasons", ""), "rank": result.get("rank", ""), "fate": fate["fate"],
        "selected_path": folder_name}


def volume_facts(v):
    """A volume's identity and header facts, as selection_volumes.csv writes them: its whole row but the subject, the
    session and select's decision (candidate, tier, eligibility, rank, fate, export). summarize's data/scans.csv
    (0.10.1) takes its columns from here, so the two files agree on every column they share."""
    s = v.series if v.series and not v.mixed else {}
    sampling = identity.native_sampling(s)
    acq, group = v.acq, v.group
    g = v.gradients or {}
    dims = v.dims or []
    grid = ""
    if v.series and not v.mixed and s.get("pixel_mm"):
        grid = f"{s['pixel_mm'][1]:.3f}x{s['pixel_mm'][0]:.3f}"
    return {
        "volume_id": v.vid, "source": v.relpath, "folder": v.folder,
        "role": v.role or "", "role_rule": v.role_rule, "family": v.family, "kind": v.kind, "part": v.part,
        "echo_te_ms": v.te, "acquisition_id": acq.id if acq else "",
        "duplicate_of": sorted(acq.duplicate_of) if acq else "", "derived_group_id": group.id if group else "",
        "link_state": group.link_state if group else "", "link_rung": group.link_rung if group else "",
        "link_parent": group.parent.id if group and group.parent else "",
        "link_candidates": group.candidates if group else "", "series_number": v.sidecar.get("SeriesNumber"),
        "image_type": v.image_type, "mr_acq": s.get("mr_acq"), "scan_seq": s.get("scan_seq"),
        "seq_var": s.get("seq_var"), "seq_name": s.get("seq_name"), "tr_ms": s.get("tr_ms"), "te_ms": v.te,
        "ti_ms": s.get("ti_ms"), "flip_deg": s.get("flip_deg"), "orientation": s.get("orientation"),
        "grid_mm": grid, "native_mm": identity.native_text(sampling), "gap_mm": sampling["gap"],
        # The series' slice count: dcm2niix can rotate a 3D volume, so its slices need not be the third axis.
        "n_slices": s.get("n_positions") or (dims[3] if len(dims) > 3 and dims[0] >= 3 else ""),
        "n_volumes": dims[4] if len(dims) > 4 and dims[0] >= 4 else 1, "extent_mm": s.get("extent_mm"),
        "uniform_spacing": s.get("uniform_spacing"),
        "eq_companion": any(c["kind"] == "eq" for c in v.companions), "b0": g.get("b0"),
        "shells": g.get("shells"), "b_max": g.get("b_max"), "n_dirs": g.get("n_dirs"),
        "pe_dir": v.sidecar.get("PhaseEncodingDirection"),
        "contrast_phase": (acq or group).phase if (acq or group) else "",
        "contrast_evidence": (acq or group).evidence if (acq or group) else "",
        "desc_tokens": s.get("desc_tokens"), "manufacturer": s.get("manufacturer"), "model": s.get("model"),
        "field_t": s.get("field_t"), "software": s.get("software"),
        "variant": [t for t in v.image_type if t in rules.DISTORTION_TOKENS or t == "NORM"],
        "has_acq_matrix": bool(s.get("acq_matrix")), "has_phase_dir": bool(s.get("phase_dir")),
        "has_image_type_text": bool(s.get("has_image_type_text")), "warnings": sorted(set(v.warnings))}


def _new_name(subject, label, folder, v, suffix):
    role = folder.rsplit("/", 1)[-1]
    return f"{folder}/{subject}_{label}_{role}_{v.token}{suffix}"


def _copy_verified(source, destination, expected):
    """Copy a file, hashing it on the way; raise SourceChanged when it differs from the inventory."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    digest, size = hashlib.sha256(), 0
    with source.open("rb") as src, destination.open("wb") as out:
        for block in iter(lambda: src.read(4 * 1024 * 1024), b""):
            digest.update(block)
            size += len(block)
            out.write(block)
    if digest.hexdigest() != expected:
        raise SourceChanged(f"{source.name} changed since conversion")
    return size, expected


def _write_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return len(data), hashlib.sha256(data).hexdigest()


def _dump(data):
    return (json.dumps(data, sort_keys=True, indent=1, ensure_ascii=True, allow_nan=False) + "\n").encode()


COPY_FATES = {"selected", "selected_derived", "companion", "kept"}


def copied(v, fate, profile, withheld=None):
    """True when a volume goes into the output folder: a listed modality, and its selection or, with
    extras, also its alternatives in OTHER/ (owner decision 2026-11-18: no extras by default).

    withheld (rules.withheld): volumes a structural role folder does not hold; they are copied only with
    extras, into OTHER/<role>/ (export_folder). Without it, every volume a selection brings counts, as
    the BIDS plan takes them (it omits the withheld ones with their reason).
    """
    if v.role is None:
        return profile["extras"] and profile["modalities"] is None
    if not rules.listed(v.role, profile):
        return False
    return fate["fate"] in COPY_FATES and v not in (withheld or {}) or profile["extras"]


def export_folder(v, fate, withheld):
    """The folder a copied volume goes to: OTHER/<role>/ for one its structural role folder does not hold
    (copied only with extras), else its fate's folder."""
    return "OTHER/" + v.role if v in withheld else fate["folder"]


def held_by_structural_folder(v, fate, withheld):
    """True for the one image a structural role folder holds; nothing is copied beside it but its sidecar."""
    return fate["folder"] in rules.ONE_IMAGE_ROLES and fate["fate"] in ("selected", "selected_derived") \
        and v not in withheld


def exported_companions(v, fate, withheld):
    """The companions copied beside a volume: none beside a structural image (no _ROI, _Eq, _Tilt or _ADC)."""
    return [] if held_by_structural_folder(v, fate, withheld) else v.companions


def _roles(decisions, profile):
    roles = {}
    for role, d in sorted(decisions.items()):
        if not rules.listed(role, profile):
            continue
        roles[role] = {"outcome": d["outcome"], "decided_by": d["decided_by"], "candidate_id": d["candidate_id"],
                       "reasons": d["reasons"], "warnings": d["warnings"], "override": d["decided_by"] == "override"}
    return roles


def _manifest(subject, label, sessions, session, decisions, fates, conversions, profile, digest_profile, withheld):
    """What a visit folder holds. omitted lists, as in the BIDS manifest, the files a structural role folder does
    not hold: withheld volumes that were not copied, and the companions of its image (companion_not_exported)."""
    roles = _roles(decisions, profile)
    files, omitted = [], []
    for v in session.volumes:
        fate = fates[v]
        if not copied(v, fate, profile, withheld):
            if v in withheld and rules.listed(v.role, profile):
                omitted.append({"source": v.relpath, "reason": withheld[v]})
            continue
        folder = export_folder(v, fate, withheld)
        files.append({"path": _new_name(subject, label, folder, v, ".nii.gz"), "source": v.relpath,
                      "source_sha256": v.sha256, "role": v.role or "", "fate": fate["fate"]})
        exported = exported_companions(v, fate, withheld)
        for c in v.companions:
            source = str(Path(v.relpath).parent.as_posix() + "/" + Path(c["name"]).name)
            if c not in exported:
                omitted.append({"source": source, "reason": "companion_not_exported"})
                continue
            files.append({"path": _new_name(subject, label, folder, v, _suffix(v, c)), "source": source,
                          "source_sha256": c["sha256"], "role": v.role or "", "fate": fate["fate"]})
    return {"profile": profile["name"], "profile_version": profile["version"], "profile_sha256": digest_profile,
            "selector_version": SELECTOR_VERSION, "subject_id": subject, "session": label,
            "sessions": [{"session": s, "conversion_receipt_id": c.get("receipt_id")}
                         for s, c in zip(sessions, conversions)],
            "roles": roles, "files": sorted(files, key=lambda f: f["path"]),
            "omitted": sorted(omitted, key=lambda f: f["source"])}


def _suffix(v, companion):
    stem = Path(v.relpath).name[:-7]
    return Path(companion["name"]).name[len(stem):]


def burned_in_check(volumes):
    """How a visit's volumes were checked for burned-in text, for its BIDS manifest (0.32.0): bids.CHECKED_BY_TAG
    when prepare read BurnedInAnnotation for every session, else bids.CHECKED_BY_CLASS (a session prepared before
    0.32.0: marked by its object classes and image types only)."""
    return bids.CHECKED_BY_TAG if all(v.burned_in_tag_read for v in volumes) else bids.CHECKED_BY_CLASS


def _bids_manifest(subject, label, sessions, session, plan, decisions, conversions, profile, digest_profile, agent):
    """What a BIDS visit folder holds; its digest is the visit's fingerprint (BIDS design 5.3). Since 0.32.0 an
    omitted file left out for burned-in text lists why its volume was marked, and the manifest says how the visit's
    sessions were checked (burned_in_check); since 0.33.3 an image with a sign of a capture names its signs
    (capture_signs): export reads all three."""
    files, omitted = [], []
    for e in plan:
        v = e["volume"]
        if e["status"] == "omitted":
            omitted.append({"source": v.relpath, "reason": e["reason"],
                            **({"burned_in": v.burned_in} if e["reason"] == burned_in.OMITTED else {})})
            continue
        stem, folder = e["path"][:-7], Path(v.relpath).parent.as_posix()
        files.append({"path": e["path"], "source": v.relpath, "source_sha256": v.sha256, "role": v.role,
                      "fate": e["fate"], "candidate_id": e["candidate_id"], "status": e["status"],
                      **({"capture_signs": v.capture_signs} if v.capture_signs else {})})
        files.append({"path": stem + ".json", "source": v.relpath[:-7] + ".json", "source_sha256": v.json_sha256,
                      "added": e["extra"]})
        for c in v.companions:
            source = f"{folder}/{Path(c['name']).name}"
            if e["suffix"] == "dwi" and c["kind"] in ("bval", "bvec"):
                files.append({"path": f"{stem}.{c['kind']}", "source": source, "source_sha256": c["sha256"]})
            else:
                omitted.append({"source": source, "reason": "companion_not_exported"})
    return {"layout": "bids", "exporter_revision": bids.EXPORTER_REVISION, "bids_version": bids.BIDS_VERSION,
            "burned_in_check": burned_in_check(session.volumes),
            "contrast_agent": agent, "profile": profile["name"], "profile_version": profile["version"],
            "profile_sha256": digest_profile, "selector_version": SELECTOR_VERSION, "subject_id": subject,
            "session": label, "sessions": [{"session": s, "conversion_receipt_id": c.get("receipt_id")}
                                           for s, c in zip(sessions, conversions)],
            "roles": _roles(decisions, profile), "files": sorted(files, key=lambda f: f["path"]),
            "omitted": sorted(omitted, key=lambda f: f["source"])}


def _default_outputs(cfg, subject, label, chosen, fates, profile, withheld):
    outputs = []
    for v in chosen:
        fate = fates[v]
        folder = export_folder(v, fate, withheld)
        source = cfg.niftis / v.relpath
        nifti_folder = cfg.niftis / Path(*Path(v.relpath).parts[:3])  # Subjects/<id>/<its own session>
        outputs.append(("copy", _new_name(subject, label, folder, v, ".nii.gz"), source, v.sha256))
        for c in exported_companions(v, fate, withheld):
            outputs.append(("copy", _new_name(subject, label, folder, v, _suffix(v, c)),
                            nifti_folder / c["name"], c["sha256"]))
        added = {"selection_role": v.role or "", "selection_fate": fate["fate"],
                 "selection_candidate_id": fate["candidate_id"], "selection_profile": profile["name"],
                 "source_nifti": v.relpath}
        outputs.append(("sidecar", _new_name(subject, label, folder, v, ".json"),
                        source.with_name(source.name[:-7] + ".json"), v.json_sha256,
                        lambda raw, added=added: dict(json.loads(raw), **added)))
    return outputs


def _bids_outputs(cfg, subject, label, plan):
    outputs = []
    for e in plan:
        if e["status"] == "omitted":
            continue
        v = e["volume"]
        source = cfg.niftis / v.relpath
        nifti_folder = cfg.niftis / Path(*Path(v.relpath).parts[:3])
        stem = e["path"][:-7]
        outputs.append(("copy", e["path"], source, v.sha256))
        outputs.append(("sidecar", stem + ".json", source.with_name(source.name[:-7] + ".json"), v.json_sha256,
                        lambda raw, extra=e["extra"]: bids.sidecar(raw, extra)))
        if e["suffix"] == "dwi":
            for c in v.companions:
                if c["kind"] in ("bval", "bvec"):
                    outputs.append(("copy", f"{stem}.{c['kind']}", nifti_folder / c["name"], c["sha256"]))
    if outputs:  # a visit with nothing exportable holds only its hidden manifest and receipt (R4-F-003)
        scans = f"sub-{subject}_ses-{label}_scans"
        outputs.append(("bytes", scans + ".tsv", bids.scans_tsv(plan)))
        outputs.append(("bytes", scans + ".json", _dump(bids.SCANS_JSON)))
    return outputs


def _hashes_match(destination, listed):
    """True when every file a published visit's inventory lists hashes to its recorded SHA-256 (--audit, 0.21.0)."""
    try:
        return all(fsutil.sha256(destination / item["name"]) == item["sha256"] for item in listed)
    except (OSError, KeyError, TypeError):
        return False


def publish_session(cfg, subject, label, sessions, session, decisions, fates, conversions, profile, digest_profile,
                    logger, plan=None, agent=None):
    """Build or update one visit in the output root (7.5); sessions and conversions are its sessions'.

    With a BIDS plan (bids.plan_visit) the visit becomes sub-<id>/ses-<date>/ instead. Every evaluated visit is
    published, also one with nothing to copy: its folder then holds its manifest and receipt only (7.5 rule 1,
    R4-F-003). Returns 'published', 'unchanged' or 'refused: ...'.
    """
    if plan is None:
        destination = cfg.output / "Subjects" / subject / label
        withheld = rules.withheld(decisions, fates)
        chosen = [v for v in session.volumes if copied(v, fates[v], profile, withheld)]
        manifest = _dump(_manifest(subject, label, sessions, session, decisions, fates, conversions, profile,
                                   digest_profile, withheld))
        outputs = _default_outputs(cfg, subject, label, chosen, fates, profile, withheld)
        outputs.append(("bytes", "selection.json", manifest))
        layout = {}
    else:
        destination = cfg.output / f"sub-{subject}" / f"ses-{label}"
        manifest = _dump(_bids_manifest(subject, label, sessions, session, plan, decisions, conversions, profile,
                                        digest_profile, agent))
        outputs = _bids_outputs(cfg, subject, label, plan)
        outputs.append(("bytes", bids.MANIFEST, manifest))
        # Crash recovery restores this exact folder (cleanup_output).
        layout = {"layout": "bids", "destination": destination.relative_to(cfg.output).as_posix()}
    digest = hashlib.sha256(manifest).hexdigest()
    if destination.exists():
        try:
            receipt = fsutil.read_json(destination / receipts.RECEIPT)
            listed = fsutil.read_json(destination / receipts.INVENTORY)["files"]
        except (OSError, ValueError, KeyError):
            return "refused: folder not owned by this pipeline (no readable receipt)"
        intact = all((destination / item["name"]).is_file()
                     and (destination / item["name"]).stat().st_size == item["size"] for item in listed)
        # --audit hashes every listed file before the visit counts as unchanged (0.21.0); on a mismatch the visit is
        # published again below, from its sources, which readiness has hashed under --audit.
        if receipt.get("selection_sha256") == digest and intact and (
                not cfg.audit or _hashes_match(destination, listed)):
            return "unchanged"
        extra = convert.files_outside_inventory(destination)
        if extra:
            return "refused: files not in its inventory: " + ", ".join(extra[:20])
    destination.parent.mkdir(parents=True, exist_ok=True)
    stage = destination.parent / (".staging_" + uuid.uuid4().hex[:12])
    stage.mkdir()
    try:
        files = []
        for kind, name, *item in outputs:
            if kind == "copy":
                files.append((name, *_copy_verified(item[0], stage / name, item[1])))
            elif kind == "sidecar":
                raw = item[0].read_bytes()
                if hashlib.sha256(raw).hexdigest() != item[1]:
                    raise SourceChanged(f"{item[0].name} changed since conversion")
                files.append((name, *_write_bytes(stage / name, _dump(item[2](raw)))))
            else:
                files.append((name, *_write_bytes(stage / name, item[0])))
        inventory = [{"name": n, "size": size, "sha256": sha} for n, size, sha in sorted(files)]
        fsutil.atomic_json(stage / receipts.INVENTORY, {"files": inventory})
        fsutil.atomic_json(stage / receipts.RECEIPT, {
            "version": config.SCHEMA_VERSION, "complete": True, "receipt_id": uuid.uuid4().hex, "run_id": cfg.run_id,
            "kind": "select", "subject_id": subject, "session": label, "sessions": sessions,
            "selection_sha256": digest, "source_receipt_ids": [c.get("receipt_id") for c in conversions],
            "provenance": {"package_version": __version__, "selector_version": SELECTOR_VERSION,
                           "profile": profile["name"], "profile_version": profile["version"],
                           "profile_sha256": digest_profile}, **layout})
        incoming, previous = fsutil.swap_names(destination)
        if not fsutil.publish_tree(stage, destination, cfg.output, incoming, previous):
            logger.warning("Published %s/%s; the previous folder %s could not be deleted yet, the next "
                           "--publish run retries", subject, label, previous)
        return "published"
    except SourceChanged as e:
        return f"refused: source_changed ({e})"
    except OSError as e:
        return f"refused: {type(e).__name__}: {e}"
    finally:
        if stage.exists():
            fsutil.remove_tree(stage, cfg.output)


def cleanup_output(cfg, logger):
    """Finish or undo publications a crash interrupted (7.5, rule 6), in either layout."""
    subjects = cfg.output / "Subjects"
    folders = sorted(p for p in subjects.iterdir() if p.is_dir()) if subjects.is_dir() else []
    folders += sorted(p for p in cfg.output.glob("sub-*") if p.is_dir()) if cfg.output.is_dir() else []
    for folder in folders:
        for p in sorted(folder.iterdir()):
            try:
                if p.name.startswith((".staging_", ".incoming_")):
                    fsutil.remove_tree(p, cfg.output)
                elif p.name.startswith(".previous_"):
                    try:
                        receipt = fsutil.read_json(p / receipts.RECEIPT)
                        # A BIDS receipt records its folder; a Selected/ visit folder is named by its date.
                        target = cfg.output / receipt["destination"] if receipt.get("destination") \
                            else folder / receipt["session"]
                    except (OSError, ValueError, KeyError, TypeError, AttributeError):
                        logger.warning("Left %s in place: it has no readable selection receipt", p)
                        continue
                    if target.exists():
                        fsutil.remove_tree(p, cfg.output)
                    else:
                        fsutil.retry_locked(lambda: p.rename(target))
                        logger.info("RECONCILED restored %s from an interrupted publication", target)
            except OSError as e:
                logger.warning("Could not clean up %s: %s", p, e)


def _role_rows(subject, label, sessions, decisions, fates, prov, profile, withheld):
    rows = []
    counts = {}  # n_files: the volumes filed in each role folder, so 1 for a structural selection
    for v, fate in fates.items():
        if fate["fate"] in COPY_FATES and v not in withheld:
            counts[fate["folder"]] = counts.get(fate["folder"], 0) + 1
    for role in rules.REPORT_ROLES:
        if not rules.listed(role, profile):
            continue
        d = decisions[role]
        facts = rules.role_facts(d)
        row = {"subject_id": subject, "session": label, "sessions": sessions, "role": role, "outcome": d["outcome"],
               "decided_by": d["decided_by"], "candidate_id": d["candidate_id"], "n_files": counts.get(role, 0),
               "rule_recommendation": d["rule_recommendation"], "runner_up": d["runner_up"],
               "n_candidates": d["n_candidates"], "n_eligible": d["n_eligible"], "reasons": d["reasons"],
               "warnings": d["warnings"],
               # native_max_mm and the settings are compared only: selection_volumes.csv has them, in the winner's row
               **{k: v for k, v in facts.items() if k != "native_max_mm" and k not in CHANGE_SETTINGS}, **prov}
        row["_change"] = {k: facts.get(k) for k in (*CHANGE_FIELDS, *CHANGE_SETTINGS, "native_max_mm")} \
            if facts else None
        rows.append(row)
    return rows


def _session_rows(subject, label, sessions, outcome, reason, prov, profile, warnings=()):
    return [{"subject_id": subject, "session": label, "sessions": sessions, "role": role, "outcome": outcome,
             "reasons": [reason], "warnings": list(warnings), "_change": None, **prov}
            for role in rules.REPORT_ROLES if rules.listed(role, profile)]


# ---- visit folders not in the current selection (0.21.0) ----------------------------------------------------------

NOT_CURRENT = "not_current.csv"
NOT_CURRENT_FIELDS = ["subject_id", "session", "reason", "detail"]
VISIT_NAME = re.compile(r"[0-9]{8}(_[0-9]+)?")
STOPPED_BEFORE = "the run stopped before this visit"


def _plain_folders(folder):
    """The real folders in folder, by name: no file, hidden folder (.staging_ and the like), link or junction."""
    try:
        return sorted(p for p in Path(folder).iterdir() if not p.name.startswith(".") and fsutil.plain_folder(p))
    except OSError:
        return []


def visit_folders(output, bids_layout):
    """(subject, session) of every visit folder in the output root: Subjects/<ID>/<visit>/, or sub-<ID>/ses-<visit>/ in
    a BIDS root. A file, a hidden folder or a link is no visit folder, nor is a folder whose name is no subject ID or
    visit (a date, YYYYMMDD, with an optional _N), so it is never listed."""
    if bids_layout:
        subjects = [(p, p.name[len("sub-"):]) for p in _plain_folders(output) if p.name.startswith("sub-")]
    else:
        subjects = [(p, p.name) for p in _plain_folders(Path(output) / "Subjects")]
    prefix = "ses-" if bids_layout else ""
    found = []
    for folder, subject in subjects:
        if not roster.valid_id(subject):
            continue
        for visit in _plain_folders(folder):
            label = visit.name[len(prefix):] if visit.name.startswith(prefix) else None
            if label and VISIT_NAME.fullmatch(label):
                found.append((subject, label))
    return found


def not_current_rows(folders, current, found, visits, subjects):
    """not_current.csv's rows, one per visit folder this run neither published nor found unchanged, by subject and
    session (selection.csv's order). found: {(subject, session): (reason, detail)} of the visits the run evaluated and
    did not publish; visits: the visits in the state; subjects: --subjects, or None.

    The reasons: not_in_state (no session in the state for the folder), subject_not_listed (outside --subjects),
    not_ready (the readiness reason in detail), excluded (by the scanner requirement), incomplete (--complete-only;
    the missing roles in detail), and for the other cases the visit's role outcome in selection.csv: review_required
    (the scanner requirement could not be checked; its reason in detail), refused (its publication or BIDS plan was
    refused; why in detail) and not_evaluated (the run stopped before the visit)."""
    rows = []
    for subject, label in sorted(set(folders)):
        if (subject, label) in current:
            continue
        if (subject, label) in found:
            reason, detail = found[(subject, label)]
        elif (subject, label) not in visits:
            reason, detail = "not_in_state", ""
        elif subjects is not None and subject not in subjects:
            reason, detail = "subject_not_listed", ""
        else:
            reason, detail = "not_evaluated", STOPPED_BEFORE
        rows.append({"subject_id": subject, "session": label, "reason": reason, "detail": detail})
    return rows


def setting_differs(a, b):
    """Whether two values of a sequence setting (CHANGE_SETTINGS) are different values: further apart than
    SETTING_TOLERANCE of the larger one, or recorded in one scan and not in the other. Two scans that both lack the
    setting do not differ."""
    return not identity.close(a, b, rel=SETTING_TOLERANCE)


def _protocol_changes(rows):
    """protocol_change against the same role's winner in the subject's previous evaluated session (7.4): the names of
    what differs, in this order: CHANGE_FIELDS (compared as text), the voxel's largest side (native_max_mm, by more
    than 0.2 mm) and, since 0.30.0, CHANGE_SETTINGS (setting_differs): the winner's TR, TE (its first echo's),
    inversion time and flip angle. A session without a winner for the role is skipped, so the next one is compared
    with the last that had one; a subject's first has nothing to compare with, and its cell stays empty, as does the
    cell of a session where nothing differs."""
    last = {}
    for row in sorted(rows, key=lambda r: (r["subject_id"], r["session"], r["role"])):
        current = row.get("_change")
        key = (row["subject_id"], row["role"])
        if current:
            previous = last.get(key)
            if previous:
                changed = [k for k in CHANGE_FIELDS if previous.get(k) != current.get(k)]
                a, b = previous.get("native_max_mm"), current.get("native_max_mm")
                if a is not None and b is not None and abs(a - b) > 0.2:
                    changed.append("native_max_mm")
                changed += [k for k in CHANGE_SETTINGS if setting_differs(previous.get(k), current.get(k))]
                row["protocol_change"] = changed
            last[key] = current


def project_file(path, project_root):
    """A file named for the run record: relative to the project root when it is inside it, else by its base name
    only, so the record holds no absolute path."""
    path = Path(path).resolve()
    if path.is_relative_to(project_root):
        return {"file": path.relative_to(project_root).as_posix(), "in_project": True}
    return {"file": path.name, "in_project": False}


def _file_sha256(path):
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except FileNotFoundError:
        return None


def _run_record(cfg, profile, digest_profile, subjects, overrides, counts, review, stopper, csv_sha256, n_rows,
                not_current=None):
    """selection_run.json (0.9.0): how this run ran, and the SHA-256 of the selection.csv it wrote. not_current
    (0.21.0): the not_current.csv this run wrote ({file, sha256, rows}), or None when it wrote none, so summarize
    --output-root can tell a not_current.csv another run left."""
    overrides_file = dict(project_file(cfg.overrides, cfg.project_root),
                          default=cfg.overrides == (cfg.project_root / "selection_overrides.csv").resolve(),
                          sha256=_file_sha256(cfg.overrides), visits=len(overrides))
    return {
        "format": RUN_RECORD_FORMAT, "kind": "select_run", "package_version": __version__,
        "selector_version": SELECTOR_VERSION, "run_id": cfg.run_id,
        "written": datetime.now().astimezone().isoformat(timespec="seconds"), "complete": stopper.signum is None,
        "layout": "bids" if cfg.bids else "selected", "publish": bool(cfg.publish), "options": options_from(cfg),
        "profile_file": project_file(cfg.profile, cfg.project_root) if cfg.profile else None,
        "profile": profile, "profile_sha256": digest_profile,
        "scope": {"modalities": profile["modalities"],
                  "subjects": dict(project_file(cfg.subjects, cfg.project_root), ids=len(subjects))
                  if subjects is not None else None,
                  "sessions": {"count": len(cfg.sessions)} if cfg.sessions is not None else None},
        "subject_column": cfg.subject_column, "overrides": overrides_file,
        "counts": {"evaluated": counts["evaluated"], "cached": counts["cached"], "not_evaluated": counts["not_ready"],
                   "scanner_excluded": counts["excluded"], "incomplete": counts["incomplete"],
                   "review_required": review, "published": counts["published"], "unchanged": counts["unchanged"],
                   "skipped": counts["skipped"], "refused": counts["refused"]},
        "selection_csv": {"file": "selection.csv", "sha256": csv_sha256, "rows": n_rows},
        "not_current": not_current}


def run(cfg, ids, pairs, roster_warnings, stopper):
    logger = reports.setup_log(cfg.reports, "select", cfg.dry_run)
    started = time.monotonic()
    summary = {"run_id": cfg.run_id, "stage": "select", "outcome": "aborted", "reconciled": 0, "notes": ""}
    try:
        return _run(cfg, roster_warnings, stopper, logger, summary)
    finally:
        if not cfg.dry_run:
            summary["seconds"] = round(time.monotonic() - started, 2)
            reports.append_history(cfg, summary, logger)


def _run(cfg, roster_warnings, stopper, logger, summary):
    logger.info("RUN %s START stage=select dry_run=%s publish=%s output=%s", cfg.run_id, cfg.dry_run, cfg.publish,
                cfg.output)
    for warning in roster_warnings:
        logger.warning(warning)
    data = None
    if cfg.profile:
        try:
            data = json.loads(Path(cfg.profile).read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise ValueError(f"Profile {cfg.profile} is not valid JSON: {e}") from None
    profile = rules.load_profile(data, options_from(cfg))
    digest_profile = rules.profile_sha256(profile)
    prov = {"profile": profile["name"], "profile_version": profile["version"], "profile_sha256": digest_profile,
            "selector_version": SELECTOR_VERSION}
    subjects = load_subjects(cfg.subjects, cfg.subject_column) if cfg.subjects else None
    overrides = load_overrides(cfg.overrides)
    state = State(cfg.reports, cfg.run_id)
    if state.recovered_from_backup:
        logger.error("State index %s could not be read; using %s and its journals (read only)", state.path,
                     state.backup)
    refuse_moved_project(cfg, state)  # before bids_root, which writes the BIDS marker
    agent = bids_root(cfg, profile, logger)
    if cfg.publish and not cfg.dry_run:
        cleanup_output(cfg, logger)
    blocked, intent_keys = recovery.blocked_keys(state), _open_intent_keys(cfg)
    holds = open_holds(state)  # the sessions prepare or convert hold now (0.21.0)
    stop = stopper.event
    role_rows, volume_rows = [], []
    counts = {"evaluated": 0, "cached": 0, "not_ready": 0, "excluded": 0, "incomplete": 0, "published": 0,
              "unchanged": 0, "skipped": 0, "refused": 0}
    blocking_not_ready, review = 0, 0
    cost = {"pairs": 0, "files": 0, "seconds": 0.0}  # duplicate copies compared (image_comparer)
    # 0.32.0: the volumes marked as screenshots, secondary captures or scanned documents, those a BIDS plan left out
    # for it, and the visits with a session whose BurnedInAnnotation tag prepare did not read (before 0.32.0).
    marked = {"volumes": 0, "visits": 0, "omitted": 0, "untagged": 0}
    seen = set()
    visits = visits_in_state(state)
    # not_current.csv (0.21.0): a --publish run without --session lists every visit folder in the output root that it
    # neither published nor found unchanged (a dry run: would not publish). current: those it did; found: why each
    # evaluated visit was not published.
    listing = cfg.publish and cfg.sessions is None
    current, found = set(), {}

    def unreadable(member_key, e):
        logger.error("Could not read %s for selection: %s: %s", member_key, type(e).__name__, e)

    for (subject, label), members in sorted(visits.items()):
        if stop.is_set():
            break
        if subjects is not None and subject not in subjects:
            continue
        if cfg.sessions is not None and not any(k in cfg.sessions for k, _ in members):
            continue
        seen.add(subject)
        sessions = [entry["label"] for _, entry in members]
        key = f"{subject}/{label}" + (f" (sessions {', '.join(sessions)})" if len(sessions) > 1 else "")
        try:
            problems, parts = read_visit(cfg, members, blocked, intent_keys, profile, stop, unreadable, holds)
        except InterruptedError:
            break
        if problems:
            counts["not_ready"] += 1
            blocking_not_ready += any(r != "not_converted" for _, r in problems)
            reason = problems[0][1] if len(sessions) == 1 else "; ".join(f"{s}: {r}" for s, r in problems)
            logger.warning("Not evaluated %s: %s", key, reason)
            role_rows += _session_rows(subject, label, sessions, "source_not_ready", reason, prov, profile)
            found[(subject, label)] = ("not_ready", reason)
            continue
        conversions, series, records, cached = merge_visit(parts)
        counts["evaluated"] += 1
        counts["cached"] += cached
        # Two or more sessions of one sitting (0.21.0): every role row says so, so these visits can be found.
        joined = ["sessions_one_sitting"] if one_sitting(series) else []
        scanner = rules.session_requirement(list(series.values()), profile)
        if scanner:
            outcome, reason = scanner
            counts["excluded"] += outcome == "session_excluded"
            review += sum(1 for r in rules.REPORT_ROLES if rules.listed(r, profile)) if outcome == "review_required" else 0
            logger.warning("%s %s: %s", "Excluded" if outcome == "session_excluded" else "Review", key, reason)
            role_rows += _session_rows(subject, label, sessions, outcome, reason, prov, profile, joined)
            found[(subject, label)] = ("excluded" if outcome == "session_excluded" else outcome, reason)
            continue
        session, decisions, fates, info, aside = decide_visit(
            series, records, profile, overrides.get((subject, label)),
            accepted_partial=any(conversion.get("accepted_errors") for conversion in conversions),
            same_image=image_comparer(cfg, logger, key, cost))
        for d in decisions.values() if joined else ():
            d["warnings"] = sorted(set(d["warnings"]) | set(joined))
        review += sum(d["outcome"] == "review_required" for r, d in decisions.items() if rules.listed(r, profile))
        withheld = rules.withheld(decisions, fates)
        # The BIDS plan takes every volume a selection brings and omits the withheld ones with their reason; the
        # default layout copies only the others (and, with extras, the withheld ones into OTHER/<role>/). It takes the
        # pictures that were set aside too (0.33.4), so the visit's manifest and export's burned_in.csv list them.
        chosen = [v for v in session.volumes if copied(v, fates[v], profile, None if cfg.bids else withheld)
                  or cfg.bids and v in aside and rules.listed(v.role, profile)]
        plan, plan_error = None, ""
        if cfg.bids:
            try:
                plan = bids.plan_visit(subject, label, chosen, fates, decisions, agent, lambda v: _grid(cfg, v))
            except bids.PlanError as e:
                plan_error = str(e)
        missing = {r: decisions[r]["outcome"] for r in rules.incomplete_roles(decisions, profile)} \
            if profile["complete_only"] else {}
        if profile["complete_only"] and plan is not None:
            missing.update((r, "not_exported") for r in bids.unexported_roles(plan, decisions, profile)
                           if r not in missing)
        if missing:
            for d in decisions.values():
                d["warnings"] = sorted(set(d["warnings"]) | {"session_incomplete"})
        role_rows += _role_rows(subject, label, sessions, decisions, fates, prov, profile, withheld)
        entries = {id(e["volume"]): e for e in plan or ()}
        chosen_ids = {id(v) for v in chosen}
        n_marked = sum(bool(v.burned_in) for v in session.volumes)
        marked["volumes"] += n_marked
        marked["visits"] += bool(n_marked)
        marked["omitted"] += sum(e["reason"] == burned_in.OMITTED for e in plan or ())
        marked["untagged"] += burned_in_check(session.volumes) == bids.CHECKED_BY_CLASS
        planned = []  # rows whose file is in the plan: published only once the visit is in the root
        for v in session.volumes:
            fate = fates[v]
            if v.role is None and profile["modalities"] is not None or v.role and not rules.listed(v.role, profile):
                continue
            if cfg.bids:
                e = entries.get(id(v))
                row = _volume_row(subject, label, v, fate, info, e["path"] if e else "")
                if id(v) in chosen_ids:
                    row.update(export_status=e["status"] if e else "omitted",
                               export_reason=e["reason"] if e else "plan_refused")
                    if row["export_status"] != "omitted":
                        row["published"] = False
                        planned.append(row)
            else:
                path = _new_name(subject, label, export_folder(v, fate, withheld), v, ".nii.gz") \
                    if id(v) in chosen_ids else ""
                row = _volume_row(subject, label, v, fate, info, path)
                if v in withheld:  # the default layout's export columns name only what the one-image rule holds back
                    row.update(export_status="" if path else "omitted", export_reason=withheld[v])
            volume_rows.append(row)
        outcome_text = ", ".join(f"{role}={decisions[role]['outcome']}" for role in rules.REPORT_ROLES
                                 if decisions[role]["outcome"] != "missing" and rules.listed(role, profile))
        logger.info("SELECTED %s: %s", key, outcome_text or "no volumes")
        if plan_error:
            counts["refused"] += 1
            logger.error("NOT EXPORTED %s: %s", key, plan_error)
            found[(subject, label)] = ("refused", plan_error)
        elif missing:
            counts["incomplete"] += 1
            logger.info("NOT PUBLISHED %s: incomplete (%s)", key, ", ".join(f"{r}={o}" for r, o in missing.items()))
            found[(subject, label)] = ("incomplete", ";".join(f"{r}={o}" for r, o in missing.items()))
        elif cfg.publish and not cfg.dry_run:
            result = publish_session(cfg, subject, label, sessions, session, decisions, fates, conversions, profile,
                                     digest_profile, logger, plan, agent)
            counts[result.split(":", 1)[0]] += 1
            (logger.error if result.startswith("refused") else logger.info)("PUBLISH %s: %s", key, result)
            for row in planned if result in ("published", "unchanged") else ():
                row["published"] = True
            if result in ("published", "unchanged"):
                current.add((subject, label))
            else:
                found[(subject, label)] = ("refused", result.split(":", 1)[1].strip())
        elif cfg.publish:
            current.add((subject, label))  # a dry run: it would be published or found unchanged
    for key in sorted(overrides):
        if key not in visits:
            logger.warning("Overrides name a session that is not in state: %s/%s (sessions on one date share the "
                           "date as their session)", *key)
    if subjects is not None:
        for subject in sorted(subjects - seen):
            logger.warning("Listed subject %s has no prepared session", subject)
    if cfg.bids and cfg.publish and not cfg.dry_run:
        try:
            bids.write_dataset_files(cfg.output, cfg.project_root.name, agent, logger)
        except OSError as e:
            logger.error("Could not update the BIDS dataset files in %s: %s", cfg.output, e)
            counts["refused"] += 1
    if cost["pairs"]:
        logger.info("Duplicate copies: %s pair(s) of files compared, %s file(s) read in %.1f s", cost["pairs"],
                    cost["files"], cost["seconds"])
    if marked["volumes"]:
        logger.warning("Burned-in text: %s converted scan(s) in %s visit(s) are marked as screenshots, secondary "
                       "captures or scanned documents (warning burned_in_text in selection_volumes.csv)%s",
                       marked["volumes"], marked["visits"],
                       f"; the BIDS plans leave out the {marked['omitted']} that a selection would bring"
                       if cfg.bids else "")
    if marked["untagged"]:
        logger.info("Burned-in text: %s visit(s) hold a session prepared before 0.32.0, whose BurnedInAnnotation tag "
                    "was not read; its secondary captures and screen saves are marked by their object class and "
                    "image type. prepare --force-reextract reads the tag", marked["untagged"])
    unlisted = None  # not_current.csv's rows; None when this run does not list them
    if listing:
        unlisted = not_current_rows(visit_folders(cfg.output, cfg.bids), current, found, visits, subjects)
        if unlisted:
            one = len(unlisted) == 1
            logger.warning("%s visit folder%s in the output root %s not in the current selection, %s in %s; the "
                           "folder%s stay%s, and analyses use selection.csv", len(unlisted), "" if one else "s",
                           "is" if one else "are", "would be listed" if cfg.dry_run else "listed",
                           cfg.output / NOT_CURRENT, "" if one else "s", "s" if one else "")
    elif cfg.publish:
        logger.info("%s not written: a --session run sees only part of the output root", NOT_CURRENT)
    _protocol_changes(role_rows)
    for row in role_rows:
        row.pop("_change", None)
    if not cfg.dry_run:
        cfg.output.mkdir(parents=True, exist_ok=True)
        written = {}
        for name, rows, fields in (("selection.csv", role_rows, SELECTION_FIELDS),
                                   ("selection_volumes.csv", volume_rows, VOLUME_FIELDS)):
            ordered = sorted(rows, key=lambda r: tuple(str(r.get(k, "")) for k in
                                                       ("subject_id", "session", "role", "source")))
            try:
                written[name] = reports.write_csv(cfg.output / name,
                                                  [{k: fmt(r.get(k)) for k in fields} for r in ordered], fields)
            except OSError as e:
                logger.error("Could not write %s (is it open in another program?): %s", cfg.output / name, e)
                counts["refused"] += 1
        listed_file = None
        if unlisted is not None:
            try:
                listed_file = {"file": NOT_CURRENT, "rows": len(unlisted),
                               "sha256": reports.write_csv(cfg.output / NOT_CURRENT, unlisted, NOT_CURRENT_FIELDS)}
            except OSError as e:
                logger.error("Could not write %s (is it open in another program?): %s", cfg.output / NOT_CURRENT, e)
                counts["refused"] += 1
        # The record only follows a selection.csv this run wrote; otherwise the old pair stays as it was.
        if "selection.csv" in written:
            record = _run_record(cfg, profile, digest_profile, subjects, overrides, counts, review, stopper,
                                 written["selection.csv"], len(role_rows), listed_file)
            try:
                fsutil.atomic_json(cfg.output / RUN_RECORD, record, indent=1)
            except OSError as e:
                logger.error("Could not write %s: %s; summarize --output-root will warn that it does not match "
                             "selection.csv", cfg.output / RUN_RECORD, e)
                counts["refused"] += 1
    terminated, interrupted = stopper.signum == signal.SIGTERM, stopper.signum is not None
    issues = review or blocking_not_ready or counts["refused"]
    outcome = "terminated" if terminated else "interrupted" if interrupted else "issues" if issues else "ok"
    # not_current is no issue: the owner keeps these folders on purpose, so the exit code does not change (0.21.0).
    not_current = len(unlisted) if unlisted is not None else "not_checked"
    summary.update(outcome=outcome, completed=counts["evaluated"], cached=counts["cached"],
                   held=counts["not_ready"], unresolved=review,
                   notes=" ".join(f"{k}={counts[k]}" for k in ("excluded", "incomplete", "published", "unchanged",
                                                               "skipped", "refused"))
                   + (f" not_current={not_current}" if unlisted is not None else ""))
    logger.info("RUN %s END outcome=%s evaluated=%s cached=%s not_evaluated=%s scanner_excluded=%s incomplete=%s "
                "review_required=%s published=%s unchanged=%s skipped=%s refused=%s not_current=%s", cfg.run_id,
                outcome, counts["evaluated"], counts["cached"], counts["not_ready"], counts["excluded"],
                counts["incomplete"], review, counts["published"], counts["unchanged"], counts["skipped"],
                counts["refused"], not_current)
    if not cfg.dry_run:
        logger.info("Unresolved issues by stage: %s", reports.unresolved_by_stage(state))
        logger.info("Reports: %s and %s", cfg.output / "selection.csv", cfg.output / "selection_volumes.csv")
    return 143 if terminated else 130 if interrupted else 2 if issues else 0

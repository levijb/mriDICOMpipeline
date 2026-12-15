"""review: a page for each choice select left to a person, and a to-do file for the answers (0.7.0).

Read-only toward the project. It reads the selection reports, the select cache, the extraction and conversion
inventories, the NIfTI files of the candidates and, for series descriptions, a few DICOM headers. It writes only a
new folder under the review root, built under a hidden name and renamed when complete. It takes no lock, so it
never waits for or blocks select, prepare or convert; what it reads while select rewrites its reports is caught by
the checks below. It never writes pipeline.log or the state, and never calls code that writes the select cache.
"""

from __future__ import annotations

from collections import Counter
import csv
from datetime import datetime
import hashlib
import io
import json
from pathlib import Path
import signal
import time
import uuid

from .. import __version__, fsutil, receipts
from ..selection import command, identity, rules
from ..selection import metadata as meta
from . import images, pages, wording

FORMAT = 1
REPORTS = ("selection.csv", "selection_volumes.csv")
ROW_COLUMNS = {"subject_id", "session", "sessions", "role", "outcome", "decided_by", "candidate_id",
               "rule_recommendation", "runner_up", "reasons", "warnings", "selector_version", "profile",
               "profile_version"}
VOLUME_COLUMNS = {"subject_id", "session", "volume_id", "source", "folder", "role", "family", "kind", "part",
                  "echo_te_ms", "acquisition_id", "derived_group_id", "link_state", "link_rung", "candidate_id",
                  "tier", "eligible", "exclusion_reasons", "rank", "fate", "series_number", "image_type", "mr_acq",
                  "tr_ms", "te_ms", "ti_ms", "flip_deg", "orientation", "grid_mm", "native_mm", "n_slices",
                  "n_volumes", "contrast_phase", "contrast_evidence", "desc_tokens"}
DECISION_FIELDS = ["review_row", "subject_id", "session", "role", "action", "candidate_id", "note", "candidates",
                   "recommended", "runner_up", "selected", "reasons", "warnings", "page", "sheet"]
DICOM_TAGS = ["SeriesInstanceUID", "SeriesDescription", "ProtocolName"]
PROGRESS_SECONDS = 30
ROLE_ORDER = {role: i for i, role in enumerate(rules.REPORT_ROLES)}


class Stopped(Exception):
    """A stop signal arrived while the sheet was built."""


def split(text):
    return [x for x in (text or "").split(";") if x]


def sha256(data):
    return hashlib.sha256(data).hexdigest()


# ---- the reports --------------------------------------------------------------------------------------------------

def read_reports(root):
    """{"rows", "volumes", "sha256"} from a select output root.

    select replaces each report atomically, one after the other. Both files' sizes and modification times must
    be the same before and after both are read, else select is writing them and review refuses.
    """
    paths = [Path(root) / name for name in REPORTS]
    for path in paths:
        if not path.is_file():
            raise ValueError(f"{path} not found: run select first, or name its output folder with --selection-root")
    before = [fsutil.signature(p) for p in paths]
    data = [fsutil.retry_locked(p.read_bytes) for p in paths]
    if [fsutil.signature(p) for p in paths] != before:
        raise ValueError("select is writing its reports; run review when it ends")
    parsed = []
    for path, raw, needed in zip(paths, data, (ROW_COLUMNS, VOLUME_COLUMNS)):
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
        missing = needed - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{path.name} lacks the columns {', '.join(sorted(missing))}: run select 0.6.0 or later")
        parsed.append(list(reader))
    return {"rows": parsed[0], "volumes": parsed[1], "sha256": {n: sha256(raw) for n, raw in zip(REPORTS, data)}}


def in_sessions(row, keys):
    sessions = split(row.get("sessions")) or [row["session"]]
    return any(f"{row['subject_id']}/{s}" in keys for s in [row["session"], *sessions])


def pick_rows(rows, roles=None, warnings=None, sessions=None):
    """(rows to decide, session rows) in sheet order.

    Rows to decide: every review_required row of an analyzed visit (kind "choice") and, with warnings, every
    selected or selected_fallback row not decided by an override that carries one of them (kind "spot").
    Session rows: review_required for an unknown field strength or manufacturer, which an override can't decide.
    """
    decide, session_rows = [], []
    for r in rows:
        if roles and r["role"] not in roles or sessions and not in_sessions(r, sessions):
            continue
        reasons, flagged = split(r["reasons"]), split(r["warnings"])
        if r["outcome"] == "review_required":
            if {wording.code_of(x) for x in reasons} & wording.SESSION_REASONS:
                session_rows.append(r)
            else:
                decide.append({"kind": "choice", "row": r, "focus": [wording.code_of(x) for x in reasons]})
        elif warnings and r["outcome"] in ("selected", "selected_fallback") and r["decided_by"] != "override":
            focus = sorted(set(flagged) & set(warnings))
            if focus:
                decide.append({"kind": "spot", "row": r, "focus": focus})
    decide.sort(key=lambda d: (ROLE_ORDER.get(d["row"]["role"], 99), d["kind"] != "choice", d["focus"][:1],
                               d["row"]["subject_id"], d["row"]["session"]))
    session_rows.sort(key=lambda r: (r["subject_id"], r["session"], ROLE_ORDER.get(r["role"], 99)))
    return decide, session_rows


# ---- candidates -----------------------------------------------------------------------------------------------

def _te(v):
    try:
        return float(v["echo_te_ms"])
    except (TypeError, ValueError):
        return None


def _te_key(v):
    te = _te(v)
    return te is None, te or 0, v["source"]


def acquisition_role(members):
    """The role most magnitude members have, as identity.build_acquisitions takes it."""
    mags = [m for m in members if m["part"] != "phase"] or members
    roles = Counter(m["role"] for m in mags)
    return sorted(roles, key=lambda r: (-roles[r], r))[0]


def candidates(volume_rows, role):
    """{candidate_id: candidate} that an override row for this role can name, as rules.decide_session takes them.

    A ranked role chooses its acquisitions, never an SWI_PHASE one; QSM also its derived groups, SWI also its
    processed SWI maps. ADC, EADC and SWI_MINIP choose their derived groups.
    """
    acquisitions, groups = {}, {}
    for v in volume_rows:
        if v["acquisition_id"]:
            acquisitions.setdefault(v["acquisition_id"], []).append(v)
        elif v["derived_group_id"]:
            groups.setdefault(v["derived_group_id"], []).append(v)
    found = {}
    if role in rules.RANKED:
        for cid, members in acquisitions.items():
            own = acquisition_role(members)
            if own != "SWI_PHASE" and rules.selection_role(own) == role:
                found[cid] = _candidate(cid, "acquisition", own, members)
    for gid, members in groups.items():
        first = sorted(members, key=lambda v: v["source"])[0]
        own = rules.selection_role(first["role"])
        if (role in rules.FOLLOWING and own == role) or (role == "QSM" and own == "QSM") or \
                (role == "SWI" and first["role"] == "SWI" and first["kind"] == "map"):
            found[gid] = _candidate(gid, "group", first["role"], members)
    return found


def _candidate(cid, kind, role, members):
    members = sorted(members, key=lambda v: v["source"])
    mags = [m for m in members if m["part"] != "phase"] or members
    primary = sorted(mags, key=_te_key)[0]
    if kind == "acquisition":
        # The volume a structural folder would hold (rules.structural_image): the first magnitude echo whose own
        # family names the role, else the primary.
        named_role = "T1" if role in ("T1", "T1_POST") else role
        named = sorted((m for m in mags if identity.family_role(m["family"]) == named_role), key=_te_key)
        image = named[0] if named else primary
    else:
        image = mags[0]
    echoes = {round(t, 1) for t in (_te(m) for m in mags) if t is not None}
    numbers = sorted({m["series_number"] for m in members if m["series_number"]}, key=_number_key)
    return {"id": cid, "kind": kind, "role": role, "members": members, "primary": primary, "image": image,
            "n_echoes": len(echoes) or 1, "has_phase": any(m["part"] == "phase" for m in members),
            "series_numbers": numbers, "letter": "", "description": "", "words_only": False, "render": None,
            "series_key": None}


def _number_key(text):
    try:
        return 0, float(text), text
    except ValueError:
        return 1, 0.0, text


def letters(n):
    """A, B, ..., Z, AA, AB, ..."""
    found = []
    for i in range(n):
        text, k = "", i
        while True:
            text = chr(65 + k % 26) + text
            k = k // 26 - 1
            if k < 0:
                break
        found.append(text)
    return found


# ---- one visit's files ----------------------------------------------------------------------------------------

class Visit:
    """What review reads for one visit: per session the extraction inventory, the conversion inventory and the
    select cache, which is used only when its keys still match both and its clock is right (as select's own cache
    check, metadata.current_entry)."""

    def __init__(self, cfg, subject, sessions):
        self.subject, self.sessions, self.parts = subject, sessions, []
        for label in sessions:
            extraction = cfg.dicoms / "Subjects" / subject / label
            conversion = cfg.niftis / "Subjects" / subject / label
            part = {"label": label, "extraction": extraction, "inventory": None, "converted": {}, "cache": None}
            try:
                part["inventory"] = fsutil.read_json(extraction / receipts.INVENTORY)
            except (OSError, ValueError):
                pass
            try:
                part["converted"] = {item["name"]: item["sha256"]
                                     for item in fsutil.read_json(conversion / receipts.INVENTORY)["files"]}
            except (OSError, ValueError, KeyError, TypeError):
                pass
            try:
                cache = fsutil.read_json(cfg.reports / ".selection_cache" / subject / f"{label}.json")
                keys = {"cache_version": meta.CACHE_VERSION,
                        "extraction_content_sha256": (part["inventory"] or {}).get("content_sha256"),
                        "conversion_receipt_id": receipts.receipt_id(conversion)}
                # As select's own check, the clock too (0.21.0): an entry that select will read again is out of date.
                if None not in keys.values() and meta.current_entry(cache, keys):
                    part["cache"] = cache
            except (OSError, ValueError, AttributeError, KeyError, TypeError):
                pass
            self.parts.append(part)
        self.cached = all(p["cache"] for p in self.parts)
        self.records = command.visit_series([p["cache"]["series"] for p in self.parts]) if self.cached else {}
        # Each session's sitting (one exam: command.visit_series); without the cache, each session is its own.
        self.sitting = {r.get("visit_part", 0): identity.sitting_of(r) for r in self.records.values()}
        self.series_of = {}  # NIfTI relpath -> series key
        for p in self.parts:
            for v in (p["cache"] or {}).get("volumes", []):
                key = (v.get("sidecar") or {}).get("source_series_key")
                if key:
                    self.series_of[v["relpath"]] = key

    def series_key(self, cfg, relpath):
        """The series a volume was converted from: from the cache, else from its sidecar in Niftis/."""
        if relpath not in self.series_of:
            try:
                sidecar = fsutil.read_json(cfg.niftis / (relpath[:-7] + ".json"))
                self.series_of[relpath] = sidecar.get("source_series_key") if isinstance(sidecar, dict) else None
            except (OSError, ValueError):
                self.series_of[relpath] = None
        return self.series_of[relpath]

    def part_of(self, relpath):
        parts = Path(relpath).parts
        label = parts[2] if len(parts) > 2 else ""
        return self.sessions.index(label) if label in self.sessions else 0

    def converted_sha(self, relpath):
        """The sha256 the session's conversion inventory gives a volume, or None."""
        parts = Path(relpath).parts
        part = self.parts[self.part_of(relpath)]
        return part["converted"].get("/".join(parts[3:]))


def read_descriptions(part, wanted, stop, cost):
    """{series_key: description} for the wanted series of one session, from one extracted DICOM object each.

    Headers only (stop_before_pixels, specific_tags). Extracted objects are stored in ZIP member order, which
    exports group by series, so every k-th object is read first (about four per series), then the rest
    (search_order) until each wanted series is found. The description stays in memory and goes onto the private
    pages only.
    """
    inventory = part["inventory"]
    if not inventory or not wanted:
        return {}
    known = {row.get("series_key") for row in inventory.get("series", [])}
    wanted = set(wanted) & known
    files = [item["name"] for item in inventory.get("files", [])]
    if not wanted or not files:
        return {}
    import pydicom
    from pydicom.errors import InvalidDicomError
    found, keys = {}, {}

    def read(i):
        """Reads object i; True once every wanted series is found."""
        if stop.is_set():
            raise Stopped()
        cost["reads"] += 1
        try:
            path = part["extraction"] / files[i]
            try:
                ds = pydicom.dcmread(path, stop_before_pixels=True, specific_tags=DICOM_TAGS)
            except InvalidDicomError:
                ds = pydicom.dcmread(path, force=True, stop_before_pixels=True, specific_tags=DICOM_TAGS)
            uid = str(ds.get("SeriesInstanceUID") or "")
        except Exception:  # an unreadable object only costs its description
            cost["unreadable"] += 1
            keys[i] = None
            return False
        key = keys[i] = hashlib.sha256(uid.encode()).hexdigest()[:20]
        if key in wanted and key not in found:
            found[key] = str(ds.get("SeriesDescription") or "").strip() or str(ds.get("ProtocolName") or "").strip()
        return len(found) == len(wanted)

    step = max(1, len(files) // (4 * max(1, len(known))))
    sampled = list(range(0, len(files), step))
    # any() stops at the first read that completes the set.
    if not any(read(i) for i in sampled):
        any(read(i) for i in search_order(len(files), sampled, keys))
    return found


def search_order(count, sampled, keys):
    """The objects the strided pass did not read, the likeliest first.

    A series too small to be sampled lies between two sampled objects of different series (or after the last
    one), because exports keep each series together; those gaps come first, in order, then every other object.
    """
    first, rest = [], []
    for n, start in enumerate(sampled):
        end = sampled[n + 1] if n + 1 < len(sampled) else count
        gap = range(start + 1, end)
        boundary = end == count or keys.get(start) is None or keys.get(start) != keys.get(end)
        (first if boundary else rest).extend(gap)
    return first + rest


# ---- the timeline ---------------------------------------------------------------------------------------------

def _time(record):
    t = record.get("acq_rel_s")
    return t if t is not None else record.get("series_rel_s")


EVIDENCE_WORDS = {"bolus_time": "bolus time", "agent_tag": "agent tag", "description": "description",
                  "agent_tag_exam_wide": "agent tag on every series: says nothing",
                  "reformat_description": "reformat description"}


def timeline(visit, volume_rows, row_candidates):
    """The visit's series in acquisition order, each sitting's minutes from its first series, with the post
    evidence of each series (identity.series_phases) and what each became.

    A sitting is one exam (command.visit_series): a session, or the sessions that separate exports of one exam
    made. Its series share one clock and keep the scanner's numbers; each line still names its own session.

    marker is the first acquired post series: the earliest, by time then series number, of the series with post
    evidence that were acquired on the scanner and have a usable number. It is a fact about the timeline, shown to
    help the reviewer, not the rule's own state.
    """
    records = list(visit.records.values())
    phases = identity.series_phases(records)
    numbers = identity.usable_numbers(records)
    # An acquisition can take its phase from a linked reformat's description (rules 4): that is post evidence for
    # the acquisition's own series.
    for v in volume_rows:
        key = visit.series_of.get(v["source"])
        if v["contrast_evidence"] == "reformat_description" and key and key not in phases and v["acquisition_id"]:
            phases[key] = (v["contrast_phase"], "reformat_description")
    letter_of = {m["source"]: c["letter"] for c in row_candidates for m in c["members"]}
    became = {}
    for v in volume_rows:
        key = visit.series_of.get(v["source"])
        if key:
            text = (v["role"] or v["folder"] or "unclassified") + (f" {letter_of[v['source']]}"
                                                                   if v["source"] in letter_of else "")
            if text not in became.setdefault(key, []):
                became[key].append(text)
    lines, posts = [], []
    for r in records:
        key, part, sitting = r["series_key"], r.get("visit_part", 0), identity.sitting_of(r)
        t = _time(r)
        number = r.get("series_number")
        phase, evidence = phases.get(key, ("", ""))
        acquired = not r.get("mixed") and identity.acquired_series(r)
        line = {"key": key, "part": part, "sitting": sitting,
                "label": visit.sessions[part] if part < len(visit.sessions) else "",
                "minutes": None if t is None else round((t - sitting * command.VISIT_GAP_S) / 60, 1),
                "number": None if number is None else number - sitting * command.VISIT_NUMBER_GAP,
                "mr_acq": r.get("mr_acq") or "", "image_type": "\\".join((r.get("image_type") or [])[:4]),
                "mixed": bool(r.get("mixed")), "phase": phase, "evidence": EVIDENCE_WORDS.get(evidence, evidence),
                "acquired": acquired, "usable": numbers.get(key) is not None,
                "became": became.get(key) or ["not converted"], "tokens": " ".join(r.get("desc_tokens") or []),
                "marker": False, "description": "", "words_only": True}
        lines.append(line)
        if phase == "post" and acquired and t is not None and numbers.get(key) is not None:
            posts.append((t, numbers[key], line))
    if posts:
        min(posts, key=lambda p: (p[0], p[1]))[2]["marker"] = True
    lines.sort(key=lambda x: (x["sitting"], x["minutes"] is None, x["minutes"] or 0, x["number"] is None,
                              x["number"] or 0, x["part"]))
    return lines


# ---- the overrides file, as the page shows it -----------------------------------------------------------------

def read_override_rows(path):
    """({(subject, session, role): [row, ...]}, error) from the overrides file read as plain CSV, for display.
    An unreadable file is reported on the sheet, never fatal here (--apply refuses it)."""
    path = Path(path)
    if not path.exists():
        return {}, ""
    try:
        text = fsutil.retry_locked(path.read_bytes).decode("utf-8-sig")
        found = {}
        for row in csv.DictReader(io.StringIO(text, newline="")):
            key = tuple((row.get(k) or "").strip() for k in ("subject_id", "session", "role"))
            found.setdefault(key, []).append({k: (row.get(k) or "").strip() for k in ("action", "candidate_id",
                                                                                     "note")})
        command.load_overrides(path)
        return found, ""
    except (OSError, ValueError) as e:
        return {}, f"the overrides file could not be used: {e}"


# ---- the sheet ------------------------------------------------------------------------------------------------

def build_rows(decide, volumes_by_visit):
    """Sheet rows with tokens, candidates and letters (no files read yet)."""
    width = max(3, len(str(len(decide))))
    built = []
    for n, d in enumerate(decide, 1):
        r = d["row"]
        found = candidates(volumes_by_visit.get((r["subject_id"], r["session"]), []), r["role"])
        built.append({"token": f"R{n:0{width}d}", "kind": d["kind"], "focus": d["focus"], "subject_id": r["subject_id"],
                      "session": r["session"], "sessions": split(r["sessions"]) or [r["session"]], "role": r["role"],
                      "outcome": r["outcome"], "decided_by": r["decided_by"], "reasons": split(r["reasons"]),
                      "warnings": split(r["warnings"]), "recommended_id": r["rule_recommendation"],
                      "runner_up_id": r["runner_up"], "selected_id": r["candidate_id"], "found": found,
                      "candidates": [], "letters": {}, "flags": [], "notes": [], "timeline": None,
                      "overrides": [], "parent": "", "decidable": False, "prefill": ""})
    return built


def run(cfg, stopper):
    started = time.monotonic()
    data = read_reports(cfg.selection)
    decide, session_rows = pick_rows(data["rows"], cfg.roles, cfg.warnings, cfg.sessions)
    volumes_by_visit = {}
    for v in data["volumes"]:
        volumes_by_visit.setdefault((v["subject_id"], v["session"]), []).append(v)
    rows = build_rows(decide, volumes_by_visit)
    kinds = Counter(r["kind"] for r in rows)
    image_ids = {c["image"]["volume_id"] for r in rows for c in r["found"].values()}
    session_visits = {(r["subject_id"], r["session"]) for r in session_rows}
    summary = (f"{len(rows)} rows to decide (choice {kinds['choice']}, spot-check {kinds['spot']}), "
               f"{sum(len(r['found']) for r in rows)} candidates, {len(image_ids)} volumes to show; "
               f"{len(session_visits)} visits with session rows")
    if cfg.warnings:
        counts = Counter(w for r in rows for w in r["focus"] if r["kind"] == "spot")
        summary += "; spot-checks by warning: " + ", ".join(f"{w} {counts[w]}" for w in sorted(cfg.warnings))
    cfg.summary = summary
    if cfg.dry_run:
        print(f"Dry run: {summary}. Nothing was written.", flush=True)
        return 0
    if not rows and not session_rows:
        print("Nothing to review: no review_required rows" + (" and no rows with the listed warnings"
                                                              if cfg.warnings else "") + ". No sheet was written.",
              flush=True)
        return 0
    try:
        with fsutil.new_folder(cfg.review_root, datetime.now().strftime("%Y%m%d_%H%M%S")) as (building, name):
            cost = build(cfg, stopper, rows, volumes_by_visit, building)
            write_sheet(cfg, data, rows, session_rows, building, name, cost, started)
    except Stopped:
        print("Stopped; the unfinished sheet was removed. Nothing else was written.", flush=True)
        return 143 if stopper.signum == signal.SIGTERM else 130
    final = cfg.review_root / name
    print(f"Wrote {final}: open index.html, fill decisions.csv, then run "
          f"mri-dicom-pipeline review --apply {final / 'decisions.csv'}", flush=True)
    return 0


def build(cfg, stopper, rows, volumes_by_visit, folder):
    """Read each visit's files and render each candidate's image; fill the rows. Returns the costs."""
    stop = stopper.event
    cost = {"reads": 0, "unreadable": 0, "visits": 0, "words_only": 0, "description_seconds": [],
            "images": 0, "image_failures": 0, "image_seconds": 0.0, "pngs": 0}
    overrides, override_error = read_override_rows(cfg.overrides)
    cost["override_error"] = override_error
    (folder / "img").mkdir()
    rendered = {}
    visits = {}
    for r in rows:
        visits.setdefault((r["subject_id"], r["session"]), []).append(r)
    tokens = {(r["subject_id"], r["session"], r["role"]): r["token"] for r in rows if r["kind"] == "choice"}
    last = time.monotonic()
    for done, ((subject, session), visit_rows) in enumerate(sorted(visits.items())):
        if stop.is_set():
            raise Stopped()
        if time.monotonic() - last >= PROGRESS_SECONDS:
            print(f"Progress: {done} of {len(visits)} visits", flush=True)
            last = time.monotonic()
        visit = Visit(cfg, subject, visit_rows[0]["sessions"])
        volume_rows = volumes_by_visit.get((subject, session), [])
        for r in visit_rows:
            order_candidates(cfg, visit, r)
            check_ids(r)
            if r["role"] in rules.FOLLOWING:
                r["parent"] = tokens.get((subject, session, rules.FOLLOWING[r["role"]]), "")
            r["overrides"] = [dict(o, letter=r["by_id"].get(o["candidate_id"].lower(), ""))
                              for o in overrides.get((subject, session, r["role"]), [])]
            for c in r["candidates"]:
                vid = c["image"]["volume_id"]
                if vid not in rendered:
                    if stop.is_set():
                        raise Stopped()
                    rendered[vid] = render_volume(cfg, visit, c["image"], folder, cost)
                c["render"] = rendered[vid]
                if not c["render"]["current"]:
                    if "out_of_date" not in r["flags"]:
                        r["flags"].append("out_of_date")
                        r["notes"].append("A candidate's file changed since select ran: run select again, then "
                                          "make a new sheet.")
        describe(cfg, visit, visit_rows, volume_rows, stop, cost)
        for r in visit_rows:
            r["decidable"] = bool(r["candidates"]) and not r["flags"]
            r["prefill"] = r["recommended"] if r["kind"] == "choice" else r["selected"]
    return cost


def order_candidates(cfg, visit, r):
    """Letters in acquisition order (the sitting, the cached time, then the series number), so they match the
    timeline."""
    def key(c):
        p = c["primary"]
        series = visit.records.get(visit.series_key(cfg, p["source"])) if visit.cached else None
        t = _time(series) if series else None
        part = visit.part_of(p["source"])
        number = _number_key(p["series_number"] or "")
        return visit.sitting.get(part, part), t is None, t or 0, number, part, c["id"]

    ordered = sorted(r["found"].values(), key=key)
    for c, letter in zip(ordered, letters(len(ordered))):
        c["letter"] = letter
        c["series_key"] = visit.series_key(cfg, c["primary"]["source"])
    r["candidates"] = ordered
    r["letters"] = {c["letter"]: c["id"] for c in ordered}
    r["by_id"] = {c["id"]: c["letter"] for c in ordered}
    r["recommended"] = r["by_id"].get(r["recommended_id"], "")
    r["runner_up"] = r["by_id"].get(r["runner_up_id"], "")
    r["selected"] = r["by_id"].get(r["selected_id"], "")


def check_ids(r):
    """Flags for a row whose IDs the candidates found don't explain, and for a stale override."""
    named = [i for i in (r["recommended_id"], r["runner_up_id"], r["selected_id"]) if i]
    if any(i not in r["by_id"] for i in named) or (r["kind"] == "choice" and not r["candidates"]
                                                   and "override_stale" not in r["reasons"]):
        r["flags"].append("inconsistent")
        r["notes"].append("The reports disagree with each other (select may have been writing them): run review "
                          "again, or select first.")
    if "override_stale" in r["reasons"]:
        # A choose or exclude whose candidate is gone, or (0.21.0) a none decided before a new eligible candidate
        # appeared (its seen_candidates): either way the row in the overrides file no longer fits.
        r["flags"].append("stale")
        r["notes"].append("An override names a candidate that no longer exists, or says none although a candidate "
                          "appeared after the review. --apply only adds rows: edit selection_overrides.csv by hand, "
                          "run select again, then make a new sheet.")


def render_volume(cfg, visit, v, folder, cost):
    """Render one volume's middle slices into img/ and check that the file is the one its volume ID names."""
    started = time.monotonic()
    result = images.render(cfg.niftis / v["source"])
    cost["images"] += 1
    cost["image_seconds"] += time.monotonic() - started
    digest = result["sha256"]
    current = digest is not None and identity.short_hash(f"{v['source']}:{digest}") == v["volume_id"]
    listed = visit.converted_sha(v["source"])
    if listed is not None and listed != digest:
        current = False
    shown = {}
    if current and not result["error"]:
        for plane, data in result["images"].items():
            name = f"{v['volume_id']}_{plane}.png"
            (folder / "img" / name).write_bytes(data)
            shown[plane] = {"src": "img/" + name, "mm": result["mm"][plane]}
            cost["pngs"] += 1
    elif current:
        cost["image_failures"] += 1
    return {"current": current, "planes": shown, "error": result["error"] if current else "file changed",
            "note": result["note"]}


def describe(cfg, visit, visit_rows, volume_rows, stop, cost):
    """Series descriptions for the candidates and, on contrast rows, every series of the visit's timeline."""
    started = time.monotonic()
    contrast = [r for r in visit_rows if set(map(wording.code_of, r["reasons"] + r["warnings"]))
                & wording.CONTRAST_CODES]
    lines = {}
    for r in contrast:
        if visit.cached:
            r["timeline"] = timeline(visit, volume_rows, r["candidates"])
            for line in r["timeline"]:
                lines.setdefault(line["key"], []).append(line)
        else:
            r["notes"].append("No timeline: the select cache for this visit is missing or out of date; run select "
                              "to refresh the header facts.")
    wanted = {}
    for r in visit_rows:
        for c in r["candidates"]:
            if c["series_key"]:
                wanted.setdefault(visit.part_of(c["primary"]["source"]), set()).add(c["series_key"])
    for key, found in lines.items():
        part = visit.records[key].get("visit_part", 0)
        wanted.setdefault(part, set()).add(key)
    texts = {}
    for part, keys in wanted.items():
        texts.update(read_descriptions(visit.parts[part], keys, stop, cost))
    words = 0
    for r in visit_rows:
        for c in r["candidates"]:
            if c["series_key"] in texts:
                c["description"] = texts[c["series_key"]]
            else:
                record = visit.records.get(c["series_key"]) or {}
                c["description"] = " ".join(record.get("desc_tokens") or split(c["primary"]["desc_tokens"]))
                c["words_only"] = True
                words += 1
    for key, found in lines.items():
        for line in found:
            if key in texts:
                line["description"], line["words_only"] = texts[key], False
            else:
                line["description"] = line["tokens"]
    cost["visits"] += 1
    cost["words_only"] += bool(words)
    cost["description_seconds"].append(time.monotonic() - started)


def decision_lines(rows, name):
    lines = []
    for r in rows:
        if not r["decidable"]:
            continue
        lines.append({"review_row": r["token"], "subject_id": r["subject_id"], "session": r["session"],
                      "role": r["role"], "action": "", "candidate_id": r["prefill"], "note": "",
                      "candidates": " ".join(f"{c['letter']}={c['id']}" for c in r["candidates"]),
                      "recommended": r["recommended"], "runner_up": r["runner_up"], "selected": r["selected"],
                      "reasons": ";".join(r["reasons"]), "warnings": ";".join(r["warnings"]),
                      "page": f"rows/{r['token']}.html", "sheet": name})
    return lines


def sheet_record(cfg, data, rows, name):
    """sheet.json: what --apply checks a decisions file against. No description is in it."""
    return {"format": FORMAT, "sheet": name, "sheet_id": uuid.uuid4().hex, "package_version": __version__,
            "selection_root": str(cfg.selection), "overrides": str(cfg.overrides),
            "project_root": str(cfg.project_root), "nifti_root": str(cfg.niftis), "reports_sha256": data["sha256"],
            "rows": {r["token"]: {"kind": r["kind"], "subject_id": r["subject_id"], "session": r["session"],
                                  "sessions": r["sessions"], "role": r["role"], "outcome": r["outcome"],
                                  "reasons": r["reasons"], "warnings": r["warnings"], "letters": r["letters"],
                                  "recommended": r["recommended_id"], "runner_up": r["runner_up_id"],
                                  "selected": r["selected_id"], "flags": r["flags"], "decidable": r["decidable"]}
                     for r in rows}}


def write_sheet(cfg, data, rows, session_rows, folder, name, cost, started):
    (folder / "rows").mkdir()
    info = {"name": name, "selection": cfg.selection.name, "version": __version__,
            "selector": sorted({r["selector_version"] for r in data["rows"]}),
            "profile": sorted({f"{r['profile']} v{r['profile_version']}" for r in data["rows"]}),
            "override_error": cost["override_error"], "warnings": sorted(cfg.warnings or ())}
    groups = {}
    for r in session_rows:
        groups.setdefault((r["subject_id"], r["session"], r["reasons"]), []).append(r["role"])
    session_list = [{"subject_id": s, "session": d, "reasons": split(reasons), "roles": roles}
                    for (s, d, reasons), roles in groups.items()]
    for i, r in enumerate(rows):
        previous = rows[i - 1]["token"] if i else ""
        following = rows[i + 1]["token"] if i + 1 < len(rows) else ""
        (folder / "rows" / f"{r['token']}.html").write_text(pages.row_page(r, len(rows), previous, following, info),
                                                             encoding="utf-8")
    (folder / "index.html").write_text(pages.index_page(rows, session_list, info), encoding="utf-8")
    lines = decision_lines(rows, name)
    with (folder / "decisions.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=DECISION_FIELDS)
        writer.writeheader()
        writer.writerows(lines)
    fsutil.atomic_json(folder / "sheet.json", sheet_record(cfg, data, rows, name))
    seconds = cost["description_seconds"]
    kinds = Counter(r["kind"] for r in rows)
    flags = Counter(f for r in rows for f in r["flags"])
    log = [f"review sheet {name}, mri-dicom-pipeline {__version__}", f"read: {cfg.summary}",
           f"rows: {len(rows)} (choice {kinds['choice']}, spot-check {kinds['spot']}); decision lines: {len(lines)}; "
           f"session rows: {len(session_rows)} in {len(session_list)} groups",
           f"rows marked: out of date {flags['out_of_date']}, inconsistent {flags['inconsistent']}, "
           f"stale override {flags['stale']}; contrast rows without a timeline "
           f"{sum('No timeline' in ' '.join(r['notes']) for r in rows)}",
           f"candidates: {sum(len(r['candidates']) for r in rows)}; volumes read: {cost['images']} in "
           f"{cost['image_seconds']:.1f} s; images written: {cost['pngs']}; volumes that could not be shown: "
           f"{cost['image_failures']}",
           f"descriptions: {cost['visits']} visits, {cost['reads']} header reads ({cost['unreadable']} unreadable) in "
           f"{sum(seconds):.1f} s; seconds per visit: mean {sum(seconds) / max(1, len(seconds)):.2f}, at most "
           f"{max(seconds, default=0):.2f}; visits with words only: {cost['words_only']}",
           f"total {time.monotonic() - started:.1f} s"]
    if cost["override_error"]:
        log.append("the overrides file could not be used: existing rows are not shown")
    (folder / "review.log").write_text("\n".join(log) + "\n", encoding="utf-8")
    for line in log[1:]:
        print(line, flush=True)

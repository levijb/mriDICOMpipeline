"""What summarize counts (0.10.0): each visit's description, read off select's own identity of its scans, and the
pipeline status. Pure functions over state data and identity.Session objects, apart from the upload folder listing in
pipeline_status. Nothing is chosen, ranked, required or excluded.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime

from .. import prepare, reports
from ..describe import (best_quality, field_label, follow_bin, largest_side, maker_label, quality_bin, scanner_label,
                        visits_bin)
from ..plots.tables import scan_set_counts
from ..selection import identity, rules

RANKED = frozenset(rules.RANKED)
# Roles that never get acquisitions: the derived maps and the kept roles. Their units are volumes.
VOLUME_ROLES = identity.DERIVED_ROLES | identity.KEPT_ROLES
CONVERSION_GROUPS = (("converted", ("converted", "accepted_partial")), ("partial", ("partial",)),
                     ("failed", ("failed", "interrupted")), ("not converted", ("not_converted", "needs_conversion")),
                     ("output modified", ("output_modified",)))
ZIP_FOLDERS = ((prepare.HELD, "held for review"), (prepare.CORRUPTED, "damaged"),
               (prepare.DUPLICATES, ("duplicate to delete", "duplicates to delete")))


def visit_day(text):
    """The date of a visit key (YYYYMMDD), or None."""
    try:
        return datetime.strptime(text, "%Y%m%d").date()
    except (TypeError, ValueError):
        return None


def reason_key(reason):
    """A readiness reason without its detail: metadata_read_failed:KeyError is metadata_read_failed."""
    return reason.split(":", 1)[0]


def unit(series, family):
    """One acquisition or volume: its quality bin, acquisition type (2D, 3D or ""), family and scanner facts, from
    its series record. A missing or mixed record gives unknown quality and no type; a mixed record keeps its scanner
    fields.

    The size is the native_mm text select writes in selection.csv (identity.native_text: 2 decimals, the first
    phase-direction option), so a scan falls in the same bin in summarize and in cohort (0.10.1). A truncated
    PixelSpacing (0.4688 for 0.46875) makes a nominal 1.0 mm scan compute to 1.0001 mm; its text says 1.00."""
    record = series or {}
    clean = record if not record.get("mixed") else {}
    native = largest_side(identity.native_text(identity.native_sampling(clean)))
    return {"quality": quality_bin(clean.get("mr_acq"), native), "acq": clean.get("mr_acq") or "",
            "family": family or "unknown", "field": record.get("field_t"), "maker": record.get("manufacturer")}


def units(session):
    """{modality: [unit]} of an analyzed visit: the acquisitions of each ranked role (select's candidates; an
    SWI_PHASE acquisition holds phase images only and is not an SWI), and the volumes of the roles that never get
    acquisitions. The T1 against T1_POST split is identity.analyze's (assign_phases, split_t1). Since 0.28.0 each unit
    also has its volume's NIfTI path in the NIfTI root (relpath; an acquisition's primary volume), for its protocol
    name (summarize.names), and since 0.31.0 that file's SHA-256 of the conversion's inventory (sha256), the key of
    its numbers in the image check's cache (summarize.image_check); nothing else reads them."""
    found = {}
    for acq in session.acquisitions:
        if acq.role in RANKED:
            found.setdefault(acq.role, []).append(dict(unit(acq.primary.series, acq.family),
                                                       relpath=acq.primary.relpath, sha256=acq.primary.sha256))
    for v in session.volumes:
        if v.role in VOLUME_ROLES:
            found.setdefault(v.role, []).append(dict(unit(v.series, v.family), relpath=v.relpath,
                                                     sha256=v.sha256))
    return found


def counted(session):
    """The id() of every volume units() counts: each ranked acquisition's primary volume (its first-echo magnitude)
    and every volume of the roles counted by volume. data/scans.csv marks them (0.10.1)."""
    found = {id(acq.primary) for acq in session.acquisitions if acq.role in RANKED}
    return found | {id(v) for v in session.volumes if v.role in VOLUME_ROLES}


def visit_record(subject, day, session, series):
    """The internal record of one described visit. Only counts leave it, apart from summarize's data/ files
    (summarize.data, 0.10.1), which also hold its subject and date. status, counted, outcomes and rows (0.12.0) give
    it the shape of a select folder's records (summarize.derivative): a described visit is always counted."""
    field, maker = rules.scanner(list(series.values()))
    return {"subject": subject, "day": day.toordinal(), "year": day.year, "scanner": scanner_label(field, maker),
            "field": field, "maker": maker, "modalities": units(session), "status": "described", "counted": True,
            "outcomes": {}, "rows": []}


def count_zips(folder):
    """ZIP files below a folder, by name only; none is opened."""
    if not folder.is_dir():
        return 0
    return sum(1 for p in folder.rglob("*") if p.suffix.lower() == ".zip" and p.is_file())


def pipeline_status(state, uploads):
    """Counts from the state and the upload folders: nothing is read again."""
    sessions, issues = state.data["sessions"], state.data["issues"]
    prepared = Counter(entry.get("status") or "unknown" for entry in sessions.values())
    words = Counter(reports.conversion_status(key, entry, issues) for key, entry in sessions.items()
                    if entry.get("status") == "ready")
    conversion = {group: sum(words[w] for w in members) for group, members in CONVERSION_GROUPS}
    return {"sessions": len(sessions), "prepared": prepared, "conversion": conversion,
            "accepted": words["accepted_partial"],
            "zips": [(label, count_zips(uploads / folder)) for folder, label in ZIP_FOLDERS]}


def modality_facts(visits, m):
    """One modality's counts over the visits that have it."""
    having = [v for v in visits if v["modalities"].get(m)]
    fields, makers = Counter(), Counter()
    for v in having:
        field, maker = rules.scanner([{"field_t": u["field"], "manufacturer": u["maker"]} for u in v["modalities"][m]])
        fields[field_label(field)] += 1
        makers[maker_label(maker)] += 1
    families = Counter(u["family"] for v in having for u in v["modalities"][m])
    return {"visits": len(having), "quality": Counter(best_quality(u["quality"] for u in v["modalities"][m])
                                                      for v in having),
            "field": fields, "maker": makers, "families": families}


def count(visits, listed, subjects=None):
    """The summary's counts of the counted visits. subjects (a select folder, 0.12.0): every subject in scope; one
    with no counted visit (all of them waiting for conversion) is in the 0 bin of visits each."""
    days = {}
    for v in visits:
        days.setdefault(v["subject"], []).append(v["day"])
    each = Counter(visits_bin(len(d)) for d in days.values())
    zero = len(set(subjects) - set(days)) if subjects is not None else 0
    if zero:
        each["0"] = zero
    return {"visits": len(visits), "subjects": len(days) + zero,
            "visits_each": each,
            "first_to_last": Counter(follow_bin(len(d), max(d) - min(d)) for d in days.values()),
            "by_year": Counter(v["year"] for v in visits),
            "presence": Counter(m for v in visits for m, units in v["modalities"].items() if units),
            "modalities": [(m, modality_facts(visits, m)) for m in listed],
            "scan_sets": scan_set_counts(visits),
            "scanners": Counter(v["scanner"] for v in visits)}

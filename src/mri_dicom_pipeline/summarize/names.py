"""The scanner's protocol names (0.28.0): the name of each scan summarize counts, in three stages, for the
protocol_names plots (plots.tables.protocol_names, one figure per modality), data/protocol_names.csv and .txt, and the
summary's Protocol names block:
1. raw: the name as the scanner wrote it (below);
2. cleaned: clean, the rules below;
3. final: final_names, the cleaned name with its synonyms (SYNONYMS) in one spelling, its words then in any order;
   the names of a modality with the same words are one final name, labelled by the group's most common spelling (by
   acquisitions, ties by the text). The figures, tables/ and the rule of the copy to share count the final names.

The name of a scan is its NIfTI sidecar's SeriesDescription (convert keeps it there since 0.23.0), else its
ProtocolName, else it has none (NO_NAME). A sidecar that can't be read, or a scan whose sidecar can't be found, is
UNREADABLE: counted, never fatal and never named in the console. The names are read here, in memory, and never enter
the header cache, which keeps no description text (identity.description_phase and description_tokens read it and
discard it).

- The master data: every unit summarize counts (study.units: each acquisition's primary volume, and each volume of
  the roles counted by volume) of a listed modality, from the sidecar beside its NIfTI in the NIfTI root.
- A select folder: each chosen scan's sidecar in the output root, found through its session folder's manifest
  (selection.json, or .selection.json in a BIDS root) by the scan's source; a kept_all modality names no single scan,
  so each NIfTI of the modality in the folder counts. A session folder that is missing makes its scans UNREADABLE;
  when no counted session has one (select ran without --publish), the plots are skipped (NOT_PUBLISHED).

The names are free text typed at the scanner, so they are private: the raw, cleaned and final names are in
data/protocol_names.csv and data/protocol_names.txt, the final names in the figures of plots/, and the copy to share
(plots/deidentified/ and tables/) folds a final name used by fewer than plots.tables.RARE_SUBJECTS subjects into "other
(rare names)". summary.txt and the console name none: their Protocol names block counts them.

The cleaning (clean), in this order:
1. full dates and long digit runs go first, before separators become spaces, so 12.03.2015 is seen as one date
   (the owner's rule, 2026-12-17: full dates only): first dates with a day, a month's name and a 4-digit year
   (12Mar2015, Mar-12-2015, Jan 14 2021: before the numeric forms, which would take a part of Jan 14 2021 10-00-00),
   then YYYY-MM-DD and the like with -, ., _ or /, D[D]/M[M]/YY[YY], D[D]-M[M]-YYYY and M[M].D[D].YYYY and the like
   (day and month in range), and any run of 6 or more digits (YYYYMMDD and YYMMDD among them, and longer numbers such
   as an accession number); then times of day (18h00m, 9h29, 10:30, 10:30:15, 10-00-00; hours to 23, minutes to 59);
   a date or a time takes a time zone that follows it (EST, EDT, UTC, ...) with it: a series named after its
   timestamp keeps no part of it. Every other number stays, a lone 4-digit one too: 1000, b1000, b=2000, 2015,
   12345, and a month with a year only (mar2015);
2. lowercase; _ and - become spaces, and . too unless it stands between two digits (0.7x0.7, 1.5mm and 10.0 stay
   whole); spaces collapse; the ends are trimmed of spaces and of a colon, semicolon or comma left there;
3. trailing repeat counters go: a final (1), (2), ..., then a final standalone single digit (flair 2), each once,
   so flair 2 (1) is flair, and ep2d diff mddw 30 keeps its 30;
4. every other token stays, nd, mpr, norm, sag, ax, cor, 3d and 2d among them;
5. a name that is empty after cleaning, or a single character (what a timestamp leaves, such as d or q), is NO_NAME.
"""

from __future__ import annotations

from collections import Counter
import re
import sys
import time

from .. import fsutil, nifti
from ..describe import MODALITY_ORDER, plural
from ..plots.tables import NAMES_TOP, NO_NAME, RARE_SUBJECTS, UNREADABLE, unit_word, units_text
from ..selection import bids
from ..selection.metadata import COMPANION

FILE = "protocol_names.csv"
FIELDS = ["modality", "raw_name", "cleaned_name", "final_name", "acquisitions", "sessions", "subjects"]
TEXT_FILE = "protocol_names.txt"  # the same names as a readable table, raw -> cleaned -> final
NAME_FIELDS = ("SeriesDescription", "ProtocolName")  # the sidecar fields of a scan's name, the first one set wins
NOT_PUBLISHED = "no session folder in the output root: select ran without --publish"
PROGRESS_SECONDS = 30
MANIFESTS = ("selection.json", bids.MANIFEST)  # a session folder's manifest: the default layout's, then BIDS'

SEP = r"[-./_ ]"
MONTHS = r"(?:january|february|march|april|june|july|august|september|october|november|december|sept|jan|feb|mar" \
         r"|apr|may|jun|jul|aug|sep|oct|nov|dec)"
_EDGE_L, _EDGE_R = r"(?<![A-Za-z0-9])", r"(?![A-Za-z0-9])"
_ZONE = r"(?:\s*(?:[ECMP][SD]T|UTC|GMT|Z))?"  # a time zone after a date or a time goes with it
_DATES = [re.compile(_EDGE_L + pattern + _ZONE + _EDGE_R, re.IGNORECASE) for pattern in (
    rf"\d{{1,2}}{SEP}?{MONTHS}{SEP}?(?:19|20)\d\d",  # 12Mar2015, 12-mar-2015, 12 March 2015
    rf"{MONTHS}{SEP}?\d{{1,2}},?{SEP}?(?:19|20)\d\d",  # Mar12 2015, Mar-12-2015, March 12, 2015, Jan 14 2021
    rf"(?:19|20)\d\d{SEP}\d{{1,2}}{SEP}\d{{1,2}}",  # 2015-03-12, 2015.3.12, 2015_03_12, 2015/03/12
    rf"(?P<a>\d{{1,2}}){SEP}(?P<b>\d{{1,2}}){SEP}(?:19|20)\d\d",  # 12.03.2015, 03-12-2015, 3/12/2015
    r"(?P<a>\d{1,2})/(?P<b>\d{1,2})/\d\d",  # 3/12/15
    r"(?P<a>\d{1,2})[-.](?P<b>\d{1,2})[-.]\d\d",  # 12.03.15, 03-12-15
)]
_LONG_DIGITS = re.compile(r"\d{6,}")  # YYYYMMDD, YYMMDD and longer numbers; 5 digits and fewer stay
_TIMES = [re.compile(_EDGE_L + pattern + _ZONE + _EDGE_R, re.IGNORECASE) for pattern in (
    r"(?P<h>\d{1,2})h(?P<m>\d{2})(?:m(?:\d{2}s?)?)?",  # 18h00m, 9h29, 18h00m30s
    r"(?P<h>\d{1,2}):(?P<m>\d{2})(?::\d{2})?",  # 10:30, 10:30:15
    r"(?P<h>\d{1,2})-(?P<m>\d{2})-\d{2}",  # 10-00-00 (after the dates, which take a D-M-YY first)
)]
_COUNTERS = (re.compile(r"\s*\(\d+\)$"), re.compile(r"(?:^|\s)\d$"))  # a final (1), then a final single digit


def _a_date(match):
    """Whether a D/M/Y match has a day and a month in range (either order: D-M-Y and M-D-Y both occur)."""
    groups = match.groupdict()
    if groups.get("a") is None:
        return True
    a, b = int(groups["a"]), int(groups["b"])
    return 1 <= a <= 31 and 1 <= b <= 31 and (a <= 12 or b <= 12)


def _a_time(match):
    """Whether a time match has an hour and minutes in range."""
    return int(match["h"]) <= 23 and int(match["m"]) <= 59


def _drop_dates(text):
    for pattern in _DATES:
        text = pattern.sub(lambda m: " " if _a_date(m) else m.group(0), text)
    text = _LONG_DIGITS.sub(" ", text)
    for pattern in _TIMES:
        text = pattern.sub(lambda m: " " if _a_time(m) else m.group(0), text)
    return text


def clean(raw):
    """A scan's name, cleaned (the module's rules 1 to 5): NO_NAME when nothing is left."""
    text = _drop_dates(raw or "")
    text = re.sub(r"[_\-]|(?<!\d)\.|\.(?!\d)", " ", text.lower())  # a dot between two digits stays
    text = re.sub(r"\s+", " ", text).strip(" :;,")
    for counter in _COUNTERS:
        text = counter.sub("", text).strip(" :;,")
    return text if len(text) > 1 else NO_NAME


# The final names (stage 3; the owner's rule, 2026-12-18): a cleaned name with each synonym in its final spelling, its
# words then in any order. Exactly these, and nothing else: recon, dti and dwi, nd, norm, 3d and 2d, b-values,
# resolutions and the s of saxial stay as they are.
SYNONYMS = {  # the final spelling: every spelling that means it
    "ax": ("axial", "axi", "ax", "tra", "trans", "transverse"),
    "sag": ("sagittal", "sagit", "sag"),
    "cor": ("coronal", "cor"),
    "obl": ("oblique", "obl"),
    "3 plane": ("3 plane", "3 pl", "3pl", "three plane"),
    "mpr": ("reformat", "reformatted", "mpr"),
    "vol": ("volume", "vol"),
    "t1": ("t1w", "t1 weighted"),
    "t2": ("t2w", "t2 weighted"),
    "post": ("post contrast", "postcontrast", "post"),
    "pre": ("pre contrast", "precontrast", "pre"),
}
_SPELLINGS = {tuple(spelling.split()): final for final, found in SYNONYMS.items() for spelling in found}
_LONGEST = max(len(words) for words in _SPELLINGS)
_AROUND = re.compile(r"([\W_]*)(.*?)([\W_]*)", re.DOTALL)  # a word: the punctuation before it, the word, after it


def synonyms(name):
    """A cleaned name with each synonym in its final spelling (SYNONYMS): whole words, each compared without the
    punctuation around it, which stays ((reformat) is (mpr), axial: is ax:); the phrases first, their words separated
    by a space only. NO_NAME and UNREADABLE stay as they are."""
    if name in (NO_NAME, UNREADABLE):
        return name
    words = [_AROUND.fullmatch(word).groups() for word in name.split()]
    out, i = [], 0
    while i < len(words):
        for n in range(min(_LONGEST, len(words) - i), 0, -1):
            found = words[i:i + n]
            key = tuple(word for _, word, _ in found)
            if key in _SPELLINGS and not any(after for _, _, after in found[:-1]) and \
                    not any(before for before, _, _ in found[1:]):
                out.append(found[0][0] + _SPELLINGS[key] + found[-1][2])
                i += n
                break
        else:
            out.append("".join(words[i]))
            i += 1
    return " ".join(out)


def _words(spelled):
    """A spelling's words in any order: names with the same words are one final name."""
    return (spelled,) if spelled in (NO_NAME, UNREADABLE) else tuple(sorted(spelled.split()))


def final_names(cleaned):
    """{cleaned name: final name} of one modality's cleaned names (cleaned: {cleaned name: acquisitions}): each with
    its synonyms in their final spelling, then the names with the same words, in any order, as one, labelled by its
    most common spelling (after the synonyms) by acquisitions, ties by the text."""
    spelled = {name: synonyms(name) for name in cleaned}
    groups = {}
    for name, n in cleaned.items():
        groups.setdefault(_words(spelled[name]), Counter())[spelled[name]] += n
    labels = {key: min(found, key=lambda s: (-found[s], s)) for key, found in groups.items()}
    return {name: labels[_words(spelled[name])] for name in cleaned}


def sidecar_name(path):
    """(raw name, cleaned name) of the scan whose sidecar is at path: ('', UNREADABLE) when the sidecar can't be read,
    ('', NO_NAME) when it has neither field."""
    try:
        data = fsutil.read_json(path)
    except (OSError, ValueError):
        return "", UNREADABLE
    if not isinstance(data, dict):
        return "", UNREADABLE
    found = nifti.descriptions({k: data.get(k) for k in NAME_FIELDS})
    raw = next((found[k] for k in NAME_FIELDS if k in found), "")
    return raw, clean(raw)


def sidecar_of(nifti_path):
    """The sidecar beside a NIfTI path ('x.nii.gz' -> 'x.json')."""
    text = str(nifti_path)
    return text[:-7] + ".json" if text.endswith(".nii.gz") else text


def _entry(v, m, unit, raw, name):
    return {"modality": m, "subject": v["subject"], "day": v["day"], "year": v["year"],
            "family": unit.get("family") or "unknown", "raw": raw, "name": name}


class _Progress:
    """A stderr line every PROGRESS_SECONDS while the names are read (summarize's header progress line, 0.10.1)."""

    def __init__(self, total):
        self.total, self.started = total, time.monotonic()
        self.last = self.started

    def tick(self, i):
        now = time.monotonic()
        if now - self.last >= PROGRESS_SECONDS:
            minutes = int((now - self.started) // 60)
            print(f"Reading protocol names: {i} of {self.total} sessions; "
                  f"{f'{minutes} min' if minutes else 'under 1 min'} elapsed", file=sys.stderr, flush=True)
            self.last = now


def read_master(niftis, visits, listed, stop=None):
    """The master data's names: one entry per counted unit of a listed modality, from its sidecar in the NIfTI root.
    A unit without a NIfTI path is UNREADABLE. Stops early when stop is set (summarize then writes nothing)."""
    found = []
    progress = _Progress(len(visits))
    for i, v in enumerate(visits):
        if stop is not None and stop.is_set():
            break
        progress.tick(i)
        for m in listed:
            for unit in v["modalities"].get(m, ()):
                relpath = unit.get("relpath")
                raw, name = sidecar_name(niftis / sidecar_of(relpath)) if relpath else ("", UNREADABLE)
                found.append(_entry(v, m, unit, raw, name))
    return found


def _manifest_scans(output, subject, session):
    """[(NIfTI path in the session folder, source, role)] of a select session folder's manifest, companions left out;
    a BIDS manifest gives each scan a status, so its ADC maps, named as the default layout's companions, stay (0.29.4).
    None when the folder has no readable manifest."""
    for folder in (output / "Subjects" / subject / session, output / f"sub-{subject}" / f"ses-{session}"):
        for name in MANIFESTS:
            path = folder / name
            if not path.is_file():
                continue
            try:
                files = fsutil.read_json(path)["files"]
                return folder, [(f["path"], f.get("source") or "", f.get("role") or "") for f in files
                                if str(f["path"]).endswith(".nii.gz") 
                                and (f.get("status") or not COMPANION.search(str(f["path"])))]
            except (OSError, ValueError, KeyError, TypeError):
                return folder, None
    return None, None


def read_derivative(output, visits, listed, stop=None):
    """(entries, published) of a select folder: one entry per chosen scan of a listed modality (each NIfTI of a
    kept_all modality), from its sidecar in the output root; published: the counted sessions with a session folder."""
    found, published = [], 0
    progress = _Progress(len(visits))
    for i, v in enumerate(visits):
        if stop is not None and stop.is_set():
            break
        progress.tick(i)
        folder, scans = _manifest_scans(output, v["subject"], v["session"])
        published += folder is not None
        for m in listed:
            for unit in v["modalities"].get(m, ()):
                if unit.get("outcome") == "kept_all":
                    paths = [p for p, _, role in scans or () if role == m]
                else:
                    paths = [p for p, source, _ in scans or () if source and source == unit.get("source")][:1]
                if not paths:
                    found.append(_entry(v, m, unit, "", UNREADABLE))
                for p in paths:
                    try:  # a manifest path outside its folder is no scan of it
                        raw, name = sidecar_name(fsutil.owned(folder / sidecar_of(p), folder))
                    except ValueError:
                        raw, name = "", UNREADABLE
                    found.append(_entry(v, m, unit, raw, name))
    return found, published


def finalize(entries):
    """The entries, each with its final name ("final"): final_names over its modality's acquisitions (chosen scans on
    a select folder)."""
    by = {}
    for e in entries:
        by.setdefault(e["modality"], Counter())[e["name"]] += 1
    finals = {m: final_names(found) for m, found in by.items()}
    return [dict(e, final=finals[e["modality"]][e["name"]]) for e in entries]


def read(cfg, kind, visits, listed, stop=None):
    """(entries, skip) of the counted visits: the master data's or a select folder's names, each with its final name;
    skip: why the plots are not drawn (a select folder with no session folder: no entry then, so
    data/protocol_names.csv has its header only), else ''."""
    if kind == "master":
        return finalize(read_master(cfg.niftis, visits, listed, stop)), ""
    found, published = read_derivative(cfg.output, visits, listed, stop)
    return ([], NOT_PUBLISHED) if visits and not published else (finalize(found), "")


def _group(found):
    return {"n": len(found), "sessions": len({(e["subject"], e["day"]) for e in found}),
            "subjects": len({e["subject"] for e in found})}


def _by(entries, key):
    found = {}
    for e in entries:
        found.setdefault(key(e), []).append(e)
    return found


def _modalities(listed):
    """The listed modalities in MODALITY_ORDER (a modality not in it last, by name)."""
    order = {m: k for k, m in enumerate(MODALITY_ORDER)}
    return sorted(listed, key=lambda m: (order.get(m, len(order)), m))


def rows(entries, listed):
    """data/protocol_names.csv: a row per modality and raw name, with its cleaned and final names and its acquisitions
    (chosen scans on a select folder), sessions and subjects; by modality (MODALITY_ORDER), final name, cleaned name
    and raw name. A scan with no name or an unreadable sidecar has an empty raw name."""
    groups = {k: _group(found) for k, found in _by(entries, lambda e: (e["modality"], e["raw"], e["name"],
                                                                         e["final"])).items()}
    order = {m: k for k, m in enumerate(_modalities(listed))}
    keys = sorted((k for k in groups if k[0] in order), key=lambda k: (order[k[0]], k[3], k[2], k[1]))
    return [dict(zip(FIELDS, (*k, groups[k]["n"], groups[k]["sessions"], groups[k]["subjects"]))) for k in keys]


def counts(entries, listed):
    """The summary's Protocol names block (0.28.0, counts only): [(modality, {raw, cleaned, final: distinct names;
    no_name, unreadable: acquisitions})] per listed modality, in MODALITY_ORDER. An empty raw name, NO_NAME and
    UNREADABLE are no name."""
    found = []
    for m in _modalities(listed):
        own = [e for e in entries if e["modality"] == m]
        named = [e for e in own if e["name"] not in (NO_NAME, UNREADABLE)]
        found.append((m, {"raw": len({e["raw"] for e in own if e["raw"]}), "cleaned": len({e["name"] for e in named}),
                          "final": len({e["final"] for e in named}),
                          "no_name": sum(e["name"] == NO_NAME for e in own),
                          "unreadable": sum(e["name"] == UNREADABLE for e in own)}))
    return found


def counts_text(c):
    """'52 raw names, 40 cleaned, 18 final': a modality's distinct names (counts), for the summary and the text
    table."""
    return f"{c['raw']} raw name{'' if c['raw'] == 1 else 's'}, {c['cleaned']} cleaned, {c['final']} final"


def _printable(raw):
    """A raw name as the text table writes it: (none) when empty, a character that does not print escaped."""
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in raw) if raw else "(none)"


TEXT_HEAD = [
    "Protocol names: raw -> cleaned -> final",
    "Private, as all of data/: the raw names are free text typed at the scanner.",
    "raw: the scan's SeriesDescription, else its ProtocolName, as the scanner wrote it",
    "cleaned: lowercased, without dates, times and repeat counters",
    "final: the cleaned name with its synonyms in one spelling (axial, ax, tra, ... as ax) and its words in any",
    "  order, labelled by its most common spelling; the protocol_names figures and tables/ count these",
    "Each modality: its totals, then each final name, its cleaned names under it and their raw names under",
    "those, each level by sessions."]
COUNTED = ("n", "sessions", "subjects")


def text(entries, listed, chosen=False, skip=""):
    """data/protocol_names.txt (0.28.0): TEXT_HEAD, then per listed modality its totals and each final name (every
    one, before the copy to share folds the rare ones), each cleaned name under it and each raw name under that, with
    their acquisitions (volumes, chosen scans), sessions and subjects; at each level by sessions, then acquisitions,
    then the text. Plain ASCII but for the raw names' own characters. skip: why no name was read."""
    out = list(TEXT_HEAD)
    if skip:
        return "\n".join(out + ["", f"No name read: {skip}."]) + "\n"
    for m in _modalities(listed):
        own = [e for e in entries if e["modality"] == m]
        total = _group(own)
        out += ["", f"{m}: {counts_text(counts(own, [m])[0][1])}; {units_text(total['n'], m, chosen)}, "
                    f"{plural(total['sessions'], 'session')}, {plural(total['subjects'], 'subject')}"]
        if not own:
            continue
        words = (unit_word(m, chosen), "sessions", "subjects")
        widths = [max(len(word), len(str(total[k]))) for word, k in zip(words, COUNTED)]
        indent = " " * (sum(widths) + 2 * len(widths) + 2)
        out += ["  " + "  ".join(word.rjust(w) for word, w in zip(words, widths)) + "  final name",
                indent + "  cleaned name", indent + "    raw name"]
        out += _tree(own, widths)
    return "\n".join(out) + "\n"


def _tree(own, widths):
    """The text table's rows of one modality: each final name, its cleaned names, their raw names."""
    def ranked(groups):
        sizes = {k: _group(found) for k, found in groups.items()}
        return [(k, groups[k], sizes[k]) for k in sorted(groups, key=lambda k: (-sizes[k]["sessions"],
                                                                                -sizes[k]["n"], k))]

    def row(size, name, level):
        return "  " + "  ".join(str(size[k]).rjust(w) for k, w in zip(COUNTED, widths)) + "  " + "  " * level + name

    out = []
    for final, under, size in ranked(_by(own, lambda e: e["final"])):
        out.append(row(size, final, 0))
        for name, spelled, size in ranked(_by(under, lambda e: e["name"])):
            out.append(row(size, name, 1))
            out += [row(size, _printable(raw), 2) for raw, _, size in ranked(_by(spelled, lambda e: e["raw"]))]
    return out


def criteria():
    """criteria.json's protocol_names (0.28.0): where the names come from, the bars drawn and the rule of the copy to
    share."""
    return {"name_fields": list(NAME_FIELDS), "top_names": NAMES_TOP, "shared_copy_folds_names_used_by_fewer_than":
            RARE_SUBJECTS}

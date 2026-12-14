"""The review sheet's HTML: an index and one page per row. No JavaScript and no external resources; CSS is inline
and every link is relative, so a copy of the folder opens offline and through a web portal that blocks scripts.
Every value is escaped.

The pages also read well in LibreOffice Writer (0.8.0), which a desktop without a web browser opens them in, as a
document in print layout on a portrait page: tables and HTML attributes lay them out, every table is sized in
percent of the page width, and a row's candidates stand side by side as the columns of a comparison table."""

from __future__ import annotations

import html
import re

from . import images, wording

PRIVATE = "Private: subject IDs, dates, series descriptions and images. Keep this folder private."
SLICE_PX = 150  # the longer side of each slice on the page; the PNG keeps its native resolution
# Candidates per comparison table. LibreOffice Writer opens the pages in print layout on a portrait page, whose text
# area is about 640-700 px wide: a label column and three 150 px slices fill it. More candidates get more tables.
PER_TABLE = 3
LABEL_PERCENT = 19  # of the page width, for the label column
COLUMN_PERCENT = (100 - LABEL_PERCENT) // PER_TABLE  # for each candidate, in every table, so the columns line up
REC_COLOUR = "#eef4ec"  # the recommended candidate's column
REC_CLASS = ' class="rec"'
MISSING_COLOUR = "#c9ced4"
MARKER_COLOUR = "#fff4d6"  # the timeline's first acquired post series
PART_COLOUR = "#eceff3"
MARKED = ("The highlighted row is the first acquired post series: the earliest series with its own post evidence, "
          "acquired on the scanner, with a usable series number. It is shown for orientation, not as the rule's own "
          "state.")
UNMARKED = ("No row is highlighted: no series has its own post evidence, was acquired on the scanner and has a usable "
            "series number.")
# Layout is done with tables and HTML attributes (width, height, bgcolor, border), which LibreOffice Writer honours as
# well as browsers. LibreOffice ignores flex and grid, descendant selectors and CSS cell borders, so the CSS below only
# styles what the attributes lay out.
STYLE = """
:root { color-scheme: light; --ink: #1d232b; --muted: #5d6874; --line: #d5dbe1; --paper: #f6f7f9; --card: #fff;
        --rec: #1f6f43; --run: #7a5a00; --sel: #2457a6; --warn: #a3321f; }
* { box-sizing: border-box; }
body { margin: 0; padding: 14px 18px 28px; font: 14px/1.4 system-ui, -apple-system, "Segoe UI", sans-serif;
       color: var(--ink); background: var(--paper); }
a { color: var(--sel); }
code { font: 12.5px ui-monospace, "Cascadia Mono", Consolas, monospace; background: #eceff3; padding: 0 3px;
       border-radius: 3px; }
h1, h2 { font-family: system-ui, -apple-system, "Segoe UI", sans-serif; }
h1 { font-size: 19px; margin: 6px 0 6px; }
h1 small { font-weight: normal; color: var(--muted); font-size: 14px; }
h2 { font-size: 16px; margin: 18px 0 6px; }
p { margin: 4px 0; }
.nav { font-size: 13px; color: var(--muted); }
.private { color: var(--warn); font-size: 12.5px; }
.why { max-width: 1100px; }
.flag { background: #fbe9e5; border-left: 4px solid var(--warn); padding: 6px 10px; margin: 6px 0; max-width: 1100px; }
.todo { background: #eef4ec; border-left: 4px solid var(--rec); padding: 6px 10px; margin: 8px 0; max-width: 1100px; }
.badge { font-size: 11.5px; font-weight: 600; padding: 1px 7px; border-radius: 9px; color: #fff; }
.badge.rec { background: var(--rec); } .badge.run { background: var(--run); } .badge.sel { background: var(--sel); }
.words { color: var(--muted); font-weight: normal; }
table.grid { border-collapse: collapse; background: var(--card); font-size: 12.5px; margin: 6px 0 10px; }
table.grid th, table.grid td { border: 1px solid var(--line); padding: 2px 6px; text-align: left; vertical-align: top; }
table.grid th { background: #eceff3; }
table.compare th.cand { font-size: 15px; }
table.compare td.k { color: var(--muted); }
table.compare td.slice { text-align: center; vertical-align: middle; }
table.compare th.rec, table.compare td.rec { background: #eef4ec; }
.desc { font-weight: 600; }
.marks { font-size: 11px; }
.edge { font-weight: 600; color: var(--ink); }
td img { background: #000; }
table.grid td.missing { background: #c9ced4; color: #333; font-size: 12px; text-align: center; vertical-align: middle; }
tr.marker td { background: #fff4d6; }
tr.part td { background: #eceff3; font-weight: 600; }
td.num { text-align: right; }
footer { margin-top: 16px; color: var(--muted); font-size: 12px; }
"""
GRID = 'class="grid" border="1" cellspacing="0" cellpadding="3" width="100%"'


def e(value):
    return html.escape("" if value is None else str(value))


def soft(value):
    """Escaped text that may break after _, \\ or / (a zero-width space). LibreOffice breaks a token too long for its
    column in the middle of a word otherwise, and ignores <wbr>; browsers break there too."""
    return re.sub(r"([_\\/])", r"\1&#8203;", e(value))


def runbook(text):
    """Escaped runbook text with `code` spans."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", e(text))


def page(title, body):
    return (f"<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n<title>{e(title)}</title>\n"
            f"<style>{STYLE}</style>\n</head>\n<body>\n{body}\n</body>\n</html>\n")


def _reason_items(codes, texts):
    items = []
    for code in codes:
        text = texts(code)
        items.append(f"<code>{e(code)}</code>" + (f": {runbook(text)}" if text else ""))
    return items


def _visit(r):
    extra = f" <small>(sessions {e(', '.join(r['sessions']))})</small>" if len(r["sessions"]) > 1 else ""
    return f"{e(r['subject_id'])} · {e(r['session'])}{extra}"


def _named(r, letter, cid):
    return f"<b>{e(letter)}</b> <code>{e(cid)}</code>" if letter else (f"<code>{e(cid)}</code>" if cid else "none")


def candidate_groups(n, per_table=PER_TABLE):
    """How many candidates each comparison table holds: at most per_table, as evenly as possible, the larger groups
    first (4 -> 2, 2; 5 -> 3, 2; 7 -> 3, 2, 2). Letters run left to right, then on to the next table."""
    if n <= 0:
        return []
    tables = -(-n // per_table)
    return [n // tables + (i < n % tables) for i in range(tables)]


def _slice_cell(render, plane, prefix, tint):
    """One candidate's slice in one plane, or a grey cell with the reason it is not shown."""
    shown = render["planes"].get(plane) if render else None
    if not shown:
        reason = (render or {}).get("error") or "not shown"
        return (f"<td class=\"missing\" bgcolor=\"{MISSING_COLOUR}\" align=\"center\" valign=\"middle\" "
                f"height=\"110\">{e(reason)}</td>")
    w_mm, h_mm = shown["mm"]
    scale = SLICE_PX / max(w_mm, h_mm)
    width, height = max(1, round(w_mm * scale)), max(1, round(h_mm * scale))
    return (f"<td class=\"slice{tint[0]}\" align=\"center\" valign=\"middle\"{tint[1]}>"
            f"<img src=\"{e(prefix + shown['src'])}\" width=\"{width}\" height=\"{height}\" "
            f"alt=\"{e(images.PLANE_NAMES[plane])}\"></td>")


def _plane_label(plane):
    """The plane's name and the letters at its image edges. images.py draws every slice of a plane in one orientation
    (the subject's left on the left), so the letters are the same for every candidate."""
    top, bottom, left, right = (f"<span class=\"edge\">{x}</span>" for x in images.PLANE_LABELS[plane])
    return (f"<b>{e(images.PLANE_NAMES[plane])}</b><br><span class=\"marks\">{top} top, {bottom} bottom<br>"
            f"{left} left, {right} right</span>")


FACTS = ("Series", "ID", "Members", "Family", "Ranking", "Ruled out by", "Link", "Fate", "Sequence", "Voxels",
         "Contrast", "Image type", "Shown")  # the comparison table's row order


def _facts(c):
    """{label: value} of the facts shown for a candidate; a label in FACTS for each."""
    p = c["primary"]
    rows = {}

    def add(label, value):
        if value not in ("", None):
            rows[label] = value

    numbers = ", ".join(c["series_numbers"])
    series = f"series {e(numbers)}" if numbers else "no series number"
    description = (f"<span class=\"words\">(words only) {soft(c['description'])}</span>" if c["words_only"]
                   else soft(c["description"]))
    add("Series", f"<span class=\"desc\">{series} · {description}</span>")
    add("ID", f"<code>{e(c['id'])}</code> · {e(c['kind'])}" + (f" ({e(p['kind'])})" if c["kind"] == "group" else ""))
    members = f"{len(c['members'])} volume{'s' if len(c['members']) != 1 else ''}"
    if c["n_echoes"] > 1:
        members += f", {c['n_echoes']} echoes"
    if c["has_phase"]:
        members += ", with phase"
    add("Members", e(members))
    add("Family", soft(p["family"]))
    if c["kind"] == "acquisition":
        eligible = {"true": "eligible", "false": "not eligible"}.get(p["eligible"], p["eligible"])
        status = " · ".join(x for x in (f"tier {p['tier']}" if p["tier"] else "", eligible,
                                        f"rank {p['rank']}" if p["rank"] else "") if x)
        add("Ranking", soft(status))
        add("Ruled out by", soft(p["exclusion_reasons"].replace(";", ", ")))
    else:
        add("Link", soft(" · ".join(x for x in (p["link_state"], p["link_rung"]) if x)))
    add("Fate", soft(p["fate"]))
    sequence = " · ".join(x for x in (p["mr_acq"], p["orientation"],
                                      f"TR {p['tr_ms']}" if p["tr_ms"] else "",
                                      f"TE {p['te_ms']}" if p["te_ms"] else "",
                                      f"TI {p['ti_ms']}" if p["ti_ms"] else "",
                                      f"flip {p['flip_deg']}" if p["flip_deg"] else "") if x)
    add("Sequence", e(sequence))
    voxel = " · ".join(x for x in (f"native {p['native_mm']} mm" if p["native_mm"] else "",
                                   f"grid {p['grid_mm']} mm" if p["grid_mm"] else "",
                                   f"{p['n_slices']} slices" if p["n_slices"] else "",
                                   f"{p['n_volumes']} volumes" if p["n_volumes"] not in ("", "1") else "") if x)
    add("Voxels", e(voxel))
    if p["contrast_phase"]:
        add("Contrast", soft(p["contrast_phase"] + (f" ({p['contrast_evidence']})" if p["contrast_evidence"] else "")))
    add("Image type", soft(p["image_type"].replace(";", "\\")))
    render = c["render"]
    if render and render.get("note"):
        add("Shown", e(render["note"]))
    return rows


def _compare(r, group):
    """One comparison table: a label column, then one column per candidate. The same fact stands on the same row
    and the same plane side by side; the recommended candidate's column is tinted."""
    share = COLUMN_PERCENT
    tints = [(" rec", f" bgcolor=\"{REC_COLOUR}\"") if c["letter"] == r["recommended"] else ("", "")
             for c in group]
    head = [f"<th width=\"{LABEL_PERCENT}%\"></th>"]
    for c, tint in zip(group, tints):
        badges = []
        if c["letter"] == r["recommended"]:
            badges.append("<span class=\"badge rec\">recommended</span>")
        if c["letter"] == r["runner_up"]:
            badges.append("<span class=\"badge run\">runner-up</span>")
        if c["letter"] == r["selected"]:
            badges.append("<span class=\"badge sel\">selected now</span>")
        head.append(f"<th class=\"cand{tint[0]}\" width=\"{share}%\"{tint[1]}>{e(c['letter'])} {' '.join(badges)}</th>")
    rows = []
    facts = [_facts(c) for c in group]
    labels = [label for label in FACTS if any(label in found for found in facts)]
    for label in labels:
        cells = "".join(f"<td{REC_CLASS if css else ''}{attr}>{found.get(label, '')}</td>"
                        for found, (css, attr) in zip(facts, tints))
        rows.append(f"<tr><td class=\"k\">{e(label)}</td>{cells}</tr>")
    for plane in images.PLANES:
        cells = "".join(_slice_cell(c["render"], plane, "../", tint) for c, tint in zip(group, tints))
        rows.append(f"<tr><td class=\"k\">{_plane_label(plane)}</td>{cells}</tr>")
    width = LABEL_PERCENT + COLUMN_PERCENT * len(group)
    # In print layout LibreOffice repeats the <thead> row after a page break, so the letters stay above the slices.
    # A browser caps a full table at 1000 px and a shorter one in proportion, so the columns line up there too
    # (a LibreOffice page is narrower than any cap).
    return (f"<table class=\"grid compare\" border=\"1\" cellspacing=\"0\" cellpadding=\"3\" width=\"{width}%\" "
            f"style=\"max-width: {width * 10}px\">"
            f"<thead><tr>{''.join(head)}</tr></thead><tbody>{''.join(rows)}</tbody></table>")


def _candidates(r):
    """The comparison tables; with more than one, a heading names the letters each holds."""
    groups = candidate_groups(len(r["candidates"]))
    parts, start = [], 0
    for size in groups:
        group = r["candidates"][start:start + size]
        if len(groups) > 1:
            letters = group[0]["letter"] + (f"–{group[-1]['letter']}" if size > 1 else "")
            parts.append(f"<h2>Candidates {e(letters)}</h2>")
        parts.append(_compare(r, group))
        start += size
    return "".join(parts)


TIMELINE = (("min", 6), ("series", 7), ("description", 17), ("2D/3D", 8), ("image type", 15), ("post evidence", 13),
            ("acquired", 10), ("number usable", 10), ("became", 14))  # share of the page width, as INDEX


def _sitting_title(labels):
    """The heading of one sitting's lines: its session, or its sessions (separate exports of one exam, 0.19.0)."""
    if len(labels) == 1:
        return f"session {e(labels[0])}: minutes from its first series"
    return f"sessions {e(', '.join(labels[:-1]))} and {e(labels[-1])}, one sitting: minutes from its first series"


def _timeline(r):
    lines = r["timeline"]
    head = "".join(f"<th width=\"{w}%\">{e(name)}</th>" for name, w in TIMELINE)
    body, sitting = [], None
    many = len(r["sessions"]) > 1
    labels = {}
    for line in sorted(lines, key=lambda x: x["part"]):
        found = labels.setdefault(line.get("sitting", line["part"]), [])
        if line["label"] not in found:
            found.append(line["label"])
    for line in lines:
        if many and line.get("sitting", line["part"]) != sitting:
            sitting = line.get("sitting", line["part"])
            body.append(f"<tr class=\"part\"><td colspan=\"{len(TIMELINE)}\" bgcolor=\"{PART_COLOUR}\"><b>"
                        f"{_sitting_title(labels[sitting])}</b></td></tr>")
        evidence = f"{line['phase']}: {line['evidence']}" if line["phase"] else ""
        description = soft(line["description"]) if not line["words_only"] else \
            f"<span class=\"words\">(words only) {soft(line['description'])}</span>"
        became = soft(", ".join(line["became"])) + (" ← first acquired post series" if line["marker"] else "")
        minutes = "" if line["minutes"] is None else f"{line['minutes']:.1f}"
        mixed = " (mixed)" if line["mixed"] else ""
        css, tint = (" class=\"marker\"", f" bgcolor=\"{MARKER_COLOUR}\"") if line["marker"] else ("", "")
        cells = [(" class=\"num\"", minutes), (" class=\"num\"", e(line["number"])), ("", description + mixed),
                 ("", e(line["mr_acq"])), ("", soft(line["image_type"])), ("", soft(evidence)),
                 ("", "yes" if line["acquired"] else "no"), ("", "yes" if line["usable"] else "no"), ("", became)]
        body.append(f"<tr{css}>" + "".join(f"<td{cls}{tint}>{value}</td>" for cls, value in cells) + "</tr>")
    return (f"<h2>Exam timeline</h2><p class=\"words\">Every series of the visit in acquisition order, in minutes from "
            f"the first series of its session, or of its sitting when separate exports of one exam made several "
            f"sessions. Post evidence is the series' own (bolus time, agent tag, description, "
            f"or a linked reformat's description). {MARKED if any(x['marker'] for x in lines) else UNMARKED}</p>"
            f"<table {GRID}><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>")


def row_page(r, total, previous, following, info):
    nav = [f"<a href=\"{e(previous)}.html\">← {e(previous)}</a>" if previous else "← first",
           "<a href=\"../index.html\">index</a>",
           f"<a href=\"{e(following)}.html\">{e(following)} →</a>" if following else "last →",
           f"{e(r['token'])} of {total} · sheet {e(info['name'])}"]
    parts = [f"<p class=\"nav\">{' | '.join(nav)}</p>", f"<p class=\"private\">{PRIVATE}</p>",
             f"<h1>{e(r['token'])} · {_visit(r)} · {e(r['role'])} · {e(r['outcome'])}"
             + (" · spot-check" if r["kind"] == "spot" else "") + "</h1>"]
    if r["kind"] == "choice":
        items = _reason_items(r["reasons"], wording.reason_text)
        parts.append(f"<p class=\"why\"><b>Why:</b> {'; '.join(items)}</p>")
        if r["parent"] and "parent_review" in r["reasons"]:
            parts.append(f"<p>Its source role is decided on <a href=\"{e(r['parent'])}.html\">{e(r['parent'])}</a>.</p>")
    else:
        items = _reason_items(r["focus"], wording.warning_text)
        parts.append(f"<p class=\"why\"><b>Spot-check:</b> {'; '.join(items)}</p>")
        others = [w for w in r["warnings"] if w not in r["focus"]]
        if others:
            parts.append(f"<p class=\"words\">Other warnings: {e(', '.join(others))}</p>")
    by = f" (decided by {e(r['decided_by'])})" if r["decided_by"] else ""
    parts.append(f"<p>Rule recommends {_named(r, r['recommended'], r['recommended_id'])} · runner-up "
                 f"{_named(r, r['runner_up'], r['runner_up_id'])} · selected now "
                 f"{_named(r, r['selected'], r['selected_id'])}{by}</p>")
    if info["override_error"]:
        parts.append(f"<p class=\"flag\">{e(info['override_error'])}</p>")
    elif r["overrides"]:
        shown = "; ".join(f"{e(o['action'])} {e(o['letter'] or o['candidate_id'])}"
                          + (f" ({e(o['note'])})" if o["note"] else "") for o in r["overrides"])
        parts.append(f"<p>Existing override rows: {shown}</p>")
    else:
        parts.append("<p>Existing override rows: none</p>")
    for note in r["notes"]:
        parts.append(f"<p class=\"flag\">{e(note)}</p>")
    if r["decidable"]:
        held = (f"candidate_id holds {e(r['prefill'])} ("
                + ("the recommendation" if r["kind"] == "choice" else "the selected scan") + "); type another letter "
                "to choose or exclude that candidate, and clear it for none") if r["prefill"] else \
            "type a candidate's letter in candidate_id for choose or exclude; leave it empty for none"
        parts.append(f"<p class=\"todo\"><b>To record:</b> in decisions.csv, line {e(r['token'])}, write choose, "
                     f"exclude or none in action; {held}. Copy the line to exclude a second candidate.</p>")
    else:
        parts.append(f"<p class=\"flag\">This row has no line in decisions.csv.</p>")
    if r["candidates"]:
        parts.append(_candidates(r))
    else:
        parts.append("<p>No candidates.</p>")
    if r["timeline"]:
        parts.append(_timeline(r))
    parts.append("<footer>Middle slice in each plane; the subject's left is on the left (neurological view). "
                 "Letters follow acquisition order.</footer>")
    return page(f"{r['token']} · review sheet {info['name']}", "\n".join(parts))


# The index's columns and their share of the page width: wide enough for the longest word of each at the print
# width (about 640 px); codes break after an underscore (soft).
INDEX = (("row", 7), ("subject", 11), ("session", 12), ("outcome", 14), ("reasons or warnings", 21),
         ("candidates", 10), ("recommended", 12), ("line", 13))


def index_page(rows, session_rows, info):
    kinds = {"choice": sum(r["kind"] == "choice" for r in rows), "spot": sum(r["kind"] == "spot" for r in rows)}
    decidable = sum(r["decidable"] for r in rows)
    parts = [f"<h1>Review sheet {e(info['name'])}</h1>", f"<p class=\"private\">{PRIVATE}</p>",
             f"<p>Selection reports: {e(info['selection'])} · selector {e(', '.join(info['selector']))} · profile "
             f"{e(', '.join(info['profile']))} · sheet made by mri-dicom-pipeline {e(info['version'])}</p>",
             f"<p>{len(rows)} rows: {kinds['choice']} choices, {kinds['spot']} spot-checks"
             + (f" (warnings {e(', '.join(info['warnings']))})" if info["warnings"] else "")
             + f"; {decidable} with a line in decisions.csv.</p>"]
    if info["override_error"]:
        parts.append(f"<p class=\"flag\">{e(info['override_error'])}</p>")
    parts.append(
        "<h2>How to record</h2><ol>"
        "<li>Open each row's page and fill its line in <code>decisions.csv</code>: write <code>choose</code>, "
        "<code>exclude</code> or <code>none</code> in <code>action</code>. Lines left without an action are skipped."
        "</li><li><code>candidate_id</code> holds a letter from the page; type another letter to name another "
        "candidate, and clear it for <code>none</code>. Copy a line to exclude two candidates.</li>"
        "<li>Keep <code>decisions.csv</code> in this folder, beside <code>sheet.json</code>. Excel may save it as "
        "plain CSV; LibreOffice Calc saves it with Use Text CSV Format and a comma separator.</li>"
        "<li>Run <code>mri-dicom-pipeline review --apply &lt;this folder&gt;/decisions.csv</code> "
        "where the project is. It checks every line and refuses the whole file if one is wrong; a rerun skips the "
        "lines already recorded.</li><li>Run <code>select</code> again.</li></ol>")
    roles = []
    for r in rows:
        if r["role"] not in roles:
            roles.append(r["role"])
    head = "<tr>" + "".join(f"<th width=\"{w}%\">{e(name)}</th>" for name, w in INDEX) + "</tr>"
    for role in roles:
        body = []
        for r in (x for x in rows if x["role"] == role):
            codes = r["reasons"] if r["kind"] == "choice" else [f"spot-check: {w}" for w in r["focus"]]
            line = "yes" if r["decidable"] else "no: " + ", ".join(f.replace("_", " ") for f in r["flags"]) \
                if r["flags"] else "no"
            body.append(f"<tr><td><a href=\"rows/{e(r['token'])}.html\">{e(r['token'])}</a></td>"
                        f"<td>{soft(r['subject_id'])}</td><td>{soft(r['session'])}</td><td>{soft(r['outcome'])}</td>"
                        f"<td>{soft('; '.join(codes))}</td><td class=\"num\">{len(r['candidates'])}</td>"
                        f"<td>{e(r['recommended'])}</td><td>{e(line)}</td></tr>")
        parts.append(f"<h2>{e(role)}</h2><table {GRID}>{head}{''.join(body)}</table>")
    if session_rows:
        body = "".join(f"<tr><td>{soft(s['subject_id'])}</td><td>{soft(s['session'])}</td>"
                       f"<td>{soft('; '.join(s['reasons']))}</td><td>{e(', '.join(s['roles']))}</td></tr>"
                       for s in session_rows)
        text = runbook(wording.REASONS["field_strength_unknown"])
        head = "".join(f"<th width=\"{w}%\">{name}</th>" for name, w in (("subject", 15), ("session", 17),
                                                                            ("reason", 38), ("roles", 30)))
        parts.append(f"<h2>Cannot be decided on this sheet</h2><p>{text}</p><table {GRID}><tr>{head}</tr>{body}"
                     "</table>")
    parts.append("<footer>Each row page shows the candidates' facts and the middle slice in each plane; the "
                 "subject's left is on the left (neurological view).</footer>")
    return page(f"Review sheet {info['name']}", "\n".join(parts))

"""The review sheet's HTML: an index and one page per row. No JavaScript and no external resources; CSS is inline
and every link is relative, so a copy of the folder opens offline and through a web portal that blocks scripts.
Every value is escaped."""

from __future__ import annotations

import html
import re

from . import images, wording

PRIVATE = "Private: subject IDs, dates, series descriptions and images. Keep this folder private."
SLICE_PX = 150  # the longer side of each slice on the page; the PNG keeps its native resolution
MARKED = ("The highlighted row is the first acquired post series: the earliest series with its own post evidence, "
          "acquired on the scanner, with a usable series number. It is shown for orientation, not as the rule's own "
          "state.")
UNMARKED = ("No row is highlighted: no series has its own post evidence, was acquired on the scanner and has a usable "
            "series number.")
STYLE = """
:root { color-scheme: light; --ink: #1d232b; --muted: #5d6874; --line: #d5dbe1; --paper: #f6f7f9; --card: #fff;
        --rec: #1f6f43; --run: #7a5a00; --sel: #2457a6; --warn: #a3321f; }
* { box-sizing: border-box; }
body { margin: 0; padding: 14px 18px 28px; font: 14px/1.4 system-ui, -apple-system, "Segoe UI", sans-serif;
       color: var(--ink); background: var(--paper); }
a { color: var(--sel); }
code { font: 12.5px ui-monospace, "Cascadia Mono", Consolas, monospace; background: #eceff3; padding: 0 3px;
       border-radius: 3px; }
h1 { font-size: 19px; margin: 6px 0 6px; }
h1 small { font-weight: normal; color: var(--muted); font-size: 14px; }
h2 { font-size: 16px; margin: 18px 0 6px; }
nav { display: flex; gap: 14px; align-items: baseline; font-size: 13px; color: var(--muted); }
nav .pos { margin-left: auto; }
p { margin: 4px 0; }
.private { color: var(--warn); font-size: 12.5px; }
.why { max-width: 1100px; }
.flag { background: #fbe9e5; border-left: 4px solid var(--warn); padding: 6px 10px; margin: 6px 0; max-width: 1100px; }
.todo { background: #eef4ec; border-left: 4px solid var(--rec); padding: 6px 10px; margin: 8px 0; max-width: 1100px; }
.cards { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 8px; }
.card { background: var(--card); border: 1px solid var(--line); border-radius: 6px; padding: 8px 10px; width: 500px; }
.card.rec { border: 2px solid var(--rec); }
.card h2 { margin: 0 0 4px; font-size: 18px; display: flex; gap: 8px; align-items: center; }
.badge { font-size: 11.5px; font-weight: 600; padding: 1px 7px; border-radius: 9px; color: #fff; }
.badge.rec { background: var(--rec); } .badge.run { background: var(--run); } .badge.sel { background: var(--sel); }
.badge.no { background: var(--warn); }
.desc { font-weight: 600; }
.words { color: var(--muted); font-weight: normal; }
.facts { display: grid; grid-template-columns: max-content 1fr; gap: 1px 10px; margin: 6px 0; font-size: 13px; }
.facts dt { color: var(--muted); } .facts dd { margin: 0; }
.slices { display: flex; gap: 6px; align-items: flex-start; }
figure { margin: 0; text-align: center; font-size: 11px; color: var(--muted); }
figure .row { display: flex; align-items: center; gap: 2px; }
figure img { background: #000; display: block; }
.edge { font-weight: 600; color: var(--ink); }
.missing { width: 150px; height: 110px; background: #c9ced4; display: flex; align-items: center;
           justify-content: center; color: #333; font-size: 12px; padding: 4px; }
table { border-collapse: collapse; background: var(--card); font-size: 13px; }
th, td { border: 1px solid var(--line); padding: 2px 7px; text-align: left; vertical-align: top; }
th { background: #eceff3; }
tr.marker td { background: #fff4d6; }
tr.part td { background: #eceff3; font-weight: 600; }
td.num { text-align: right; }
footer { margin-top: 16px; color: var(--muted); font-size: 12px; }
"""


def e(value):
    return html.escape("" if value is None else str(value))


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


def _slice(render, plane, prefix):
    top, bottom, left, right = images.PLANE_LABELS[plane]
    name = images.PLANE_NAMES[plane]
    shown = render["planes"].get(plane) if render else None
    if not shown:
        reason = (render or {}).get("error") or "not shown"
        return f"<figure><div class=\"missing\">{e(reason)}</div><figcaption>{e(name)}</figcaption></figure>"
    w_mm, h_mm = shown["mm"]
    scale = SLICE_PX / max(w_mm, h_mm)
    width, height = max(1, round(w_mm * scale)), max(1, round(h_mm * scale))
    return (f"<figure><div class=\"edge\">{top}</div><div class=\"row\"><span class=\"edge\">{left}</span>"
            f"<img src=\"{e(prefix + shown['src'])}\" width=\"{width}\" height=\"{height}\" alt=\"{e(name)}\">"
            f"<span class=\"edge\">{right}</span></div><div class=\"edge\">{bottom}</div>"
            f"<figcaption>{e(name)}</figcaption></figure>")


def _facts(c):
    p = c["primary"]
    rows = []

    def add(label, value):
        if value not in ("", None):
            rows.append(f"<dt>{e(label)}</dt><dd>{value}</dd>")

    add("ID", f"<code>{e(c['id'])}</code> · {e(c['kind'])}" + (f" ({e(p['kind'])})" if c["kind"] == "group" else ""))
    members = f"{len(c['members'])} volume{'s' if len(c['members']) != 1 else ''}"
    if c["n_echoes"] > 1:
        members += f", {c['n_echoes']} echoes"
    if c["has_phase"]:
        members += ", with phase"
    add("Members", e(members))
    add("Family", e(p["family"]))
    if c["kind"] == "acquisition":
        eligible = {"true": "eligible", "false": "not eligible"}.get(p["eligible"], p["eligible"])
        status = " · ".join(x for x in (f"tier {p['tier']}" if p["tier"] else "", eligible,
                                        f"rank {p['rank']}" if p["rank"] else "") if x)
        add("Ranking", e(status))
        add("Ruled out by", e(p["exclusion_reasons"].replace(";", ", ")))
    else:
        add("Link", e(" · ".join(x for x in (p["link_state"], p["link_rung"]) if x)))
    add("Fate", e(p["fate"]))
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
        add("Contrast", e(p["contrast_phase"] + (f" ({p['contrast_evidence']})" if p["contrast_evidence"] else "")))
    add("Image type", e(p["image_type"].replace(";", "\\")))
    return "<dl class=\"facts\">" + "".join(rows) + "</dl>"


def _card(r, c):
    badges = []
    if c["letter"] == r["recommended"]:
        badges.append("<span class=\"badge rec\">recommended</span>")
    if c["letter"] == r["runner_up"]:
        badges.append("<span class=\"badge run\">runner-up</span>")
    if c["letter"] == r["selected"]:
        badges.append("<span class=\"badge sel\">selected now</span>")
    numbers = ", ".join(c["series_numbers"])
    series = f"series {e(numbers)}" if numbers else "no series number"
    description = (f"<span class=\"words\">(words only) {e(c['description'])}</span>" if c["words_only"]
                   else e(c["description"]))
    render = c["render"]
    note = f"<p class=\"words\">Shown: {e(render['note'])}</p>" if render and render.get("note") else ""
    slices = "".join(_slice(render, plane, "../") for plane in images.PLANES)
    css = "card rec" if c["letter"] == r["recommended"] else "card"
    return (f"<article class=\"{css}\"><h2>{e(c['letter'])} {''.join(badges)}</h2>"
            f"<p class=\"desc\">{series} · {description}</p>{_facts(c)}"
            f"<div class=\"slices\">{slices}</div>{note}</article>")


def _timeline(r):
    lines = r["timeline"]
    head = ("<tr><th>min</th><th>series</th><th>description</th><th>2D/3D</th><th>image type</th>"
            "<th>post evidence</th><th>acquired</th><th>number usable</th><th>became</th></tr>")
    body, part = [], None
    many = len(r["sessions"]) > 1
    for line in lines:
        if many and line["part"] != part:
            part = line["part"]
            body.append(f"<tr class=\"part\"><td colspan=\"9\">session {e(line['label'])}: minutes from its first "
                        f"series</td></tr>")
        evidence = f"{line['phase']}: {line['evidence']}" if line["phase"] else ""
        description = e(line["description"]) if not line["words_only"] else \
            f"<span class=\"words\">(words only) {e(line['description'])}</span>"
        became = e(", ".join(line["became"])) + (" ← first acquired post series" if line["marker"] else "")
        minutes = "" if line["minutes"] is None else f"{line['minutes']:.1f}"
        mixed = " (mixed)" if line["mixed"] else ""
        css = " class=\"marker\"" if line["marker"] else ""
        body.append(f"<tr{css}><td class=\"num\">{minutes}</td>"
                    f"<td class=\"num\">{e(line['number'])}</td><td>{description}{mixed}</td><td>{e(line['mr_acq'])}</td>"
                    f"<td>{e(line['image_type'])}</td><td>{e(evidence)}</td><td>{'yes' if line['acquired'] else 'no'}</td>"
                    f"<td>{'yes' if line['usable'] else 'no'}</td><td>{became}</td></tr>")
    return (f"<h2>Exam timeline</h2><p class=\"words\">Every series of the visit in acquisition order, in minutes from "
            f"the first series of its session. Post evidence is the series' own (bolus time, agent tag, description, "
            f"or a linked reformat's description). {MARKED if any(x['marker'] for x in lines) else UNMARKED}</p>"
            f"<table>{head}{''.join(body)}</table>")


def row_page(r, total, previous, following, info):
    nav = [f"<a href=\"{e(previous)}.html\">← {e(previous)}</a>" if previous else "<span>← first</span>",
           "<a href=\"../index.html\">index</a>",
           f"<a href=\"{e(following)}.html\">{e(following)} →</a>" if following else "<span>last →</span>",
           f"<span class=\"pos\">{e(r['token'])} of {total} · sheet {e(info['name'])}</span>"]
    parts = [f"<nav>{''.join(nav)}</nav>", f"<p class=\"private\">{PRIVATE}</p>",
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
        parts.append("<section class=\"cards\">" + "".join(_card(r, c) for c in r["candidates"]) + "</section>")
    else:
        parts.append("<p>No candidates.</p>")
    if r["timeline"]:
        parts.append(_timeline(r))
    parts.append("<footer>Middle slice in each plane; the subject's left is on the left (neurological view). "
                 "Letters follow acquisition order.</footer>")
    return page(f"{r['token']} · review sheet {info['name']}", "\n".join(parts))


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
        "plain CSV.</li><li>Run <code>mri-dicom-pipeline review --apply &lt;this folder&gt;/decisions.csv</code> "
        "where the project is. It checks every line and refuses the whole file if one is wrong; a rerun skips the "
        "lines already recorded.</li><li>Run <code>select</code> again.</li></ol>")
    roles = []
    for r in rows:
        if r["role"] not in roles:
            roles.append(r["role"])
    head = ("<tr><th>row</th><th>subject</th><th>session</th><th>outcome</th><th>reasons or warnings</th>"
            "<th>candidates</th><th>recommended</th><th>line</th></tr>")
    for role in roles:
        body = []
        for r in (x for x in rows if x["role"] == role):
            codes = r["reasons"] if r["kind"] == "choice" else [f"spot-check: {w}" for w in r["focus"]]
            line = "yes" if r["decidable"] else "no: " + ", ".join(f.replace("_", " ") for f in r["flags"]) \
                if r["flags"] else "no"
            body.append(f"<tr><td><a href=\"rows/{e(r['token'])}.html\">{e(r['token'])}</a></td>"
                        f"<td>{e(r['subject_id'])}</td><td>{e(r['session'])}</td><td>{e(r['outcome'])}</td>"
                        f"<td>{e('; '.join(codes))}</td><td class=\"num\">{len(r['candidates'])}</td>"
                        f"<td>{e(r['recommended'])}</td><td>{e(line)}</td></tr>")
        parts.append(f"<h2>{e(role)}</h2><table>{head}{''.join(body)}</table>")
    if session_rows:
        body = "".join(f"<tr><td>{e(s['subject_id'])}</td><td>{e(s['session'])}</td>"
                       f"<td>{e('; '.join(s['reasons']))}</td><td>{e(', '.join(s['roles']))}</td></tr>"
                       for s in session_rows)
        text = runbook(wording.REASONS["field_strength_unknown"])
        parts.append(f"<h2>Cannot be decided on this sheet</h2><p>{text}</p><table><tr><th>subject</th>"
                     f"<th>session</th><th>reason</th><th>roles</th></tr>{body}</table>")
    parts.append("<footer>Each row page shows the candidates' facts and the middle slice in each plane; the "
                 "subject's left is on the left (neurological view).</footer>")
    return page(f"Review sheet {info['name']}", "\n".join(parts))

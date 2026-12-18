"""Draw docs/images/mri-protocol-map.svg: MRI modalities -> acquisitions -> derived maps.

Standard library only. Each acquisition and map box names the mriDICOMpipeline
scan-type label (classify.py / select roles) and the BIDS suffix `select --bids
--publish` writes. Run from the repository root:

    python tools/docs/make_protocol_map.py [output.svg]
"""

from __future__ import annotations

import sys
from html import escape
from pathlib import Path

# (family, colour, [(acquisition, physics hint, label, bids, [(map, hint, label, bids), ...]), ...])
FAMILIES = [
    ("Structural\n(relaxation-weighted)", "#3b6fb6", [
        ("T1-weighted", "MPRAGE / BRAVO / SPGR, SE T1", "T1", "T1w", []),
        ("T1 post-contrast", "same, after gadolinium", "T1_POST", "T1w  ce-<agent>", []),
        ("T2-weighted", "TSE / FSE, long TR + TE", "T2", "T2w", []),
        ("FLAIR", "IR, TI ~2.5 s nulls CSF", "FLAIR", "FLAIR", []),
        ("Proton density", "long TR, short TE", "OTHER*", "not exported", []),
    ]),
    ("Diffusion", "#2e8b6e", [
        ("DWI / DTI", "EPI, b = 0 and b ~1000 s/mm\u00b2", "DWI", "dwi + bval/bvec", [
            ("Trace (isotropic DWI)", "mean of 3+ directions", "DWI", "trace"),
            ("ADC map", "-ln(S_b / S_0) / b", "ADC", "ADC"),
            ("Exponential ADC", "S_b / S_0 = exp(-b\u00b7ADC)", "EADC", "expADC"),
            ("FA / colour FA", "DTI, 6+ directions", "no label of its own", "not exported"),
        ]),
    ]),
    ("Susceptibility\n(T2*)", "#b5651d", [
        ("T2* GRE", "no 180\u00b0 refocusing", "GRE", "T2starw / MEGRE", []),
        ("SWI / SWAN acquisition", "3D GRE, long TE, mag + phase", "SWI, SWI_PHASE",
         "T2starw  acq-swi  part-*", [
            ("Processed SWI", "magnitude \u00d7 phase mask\u2074", "SWI", "swi \u2020"),
            ("SWI minIP", "min. intensity over a slab", "SWI_MINIP", "minIP \u2020"),
            ("QSM", "phase \u2192 susceptibility (ppm)", "QSM", "QSM \u2020"),
        ]),
    ]),
    ("Vascular", "#a33b5c", [
        ("TOF MRA (arteries)", "inflow of unsaturated blood", "MRA", "angio", [
            ("MIP", "max. intensity projection", "MRA", "angio  rec-mip"),
        ]),
        ("MR venography", "2D TOF / phase contrast / CE", "MRV", "angio  acq-mrv", []),
    ]),
    ("Perfusion", "#6b4fa0", [
        ("DSC / DCE / ASL", "bolus tracking or labelled blood", "PERFUSION", "kept, not exported", [
            ("CBF, CBV, MTT, Tmax, Ktrans", "computed maps", "PERFUSION", "not exported"),
        ]),
    ]),
    ("Planning", "#777777", [
        ("Localizer / scout", "fast low-res 3-plane GRE", "LOCALIZER", "not exported", []),
    ]),
]

W, ROW, GAP = 1180, 46, 18
COL = {"family": (20, 170), "acq": (250, 330), "map": (690, 300)}


def text(x, y, s, size=13, weight="normal", fill="#222", anchor="start"):
    lines = s.split("\n")
    y0 = y - (len(lines) - 1) * size * 0.6
    return "".join(
        f'<text x="{x}" y="{y0 + i * size * 1.2:.1f}" font-size="{size}" font-weight="{weight}" '
        f'fill="{fill}" text-anchor="{anchor}">{escape(line)}</text>' for i, line in enumerate(lines))


def box(x, y, w, h, colour, fill_opacity):
    return (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="7" fill="{colour}" '
            f'fill-opacity="{fill_opacity}" stroke="{colour}" stroke-width="1.5"/>')


def edge(x1, y1, x2, y2, colour):
    mx = (x1 + x2) / 2
    return (f'<path d="M{x1},{y1} C{mx},{y1} {mx},{y2} {x2},{y2}" fill="none" stroke="{colour}" '
            f'stroke-width="1.6" stroke-opacity="0.7" marker-end="url(#arrow)"/>')


def node(col, y, title, hint, colour):
    x, w = COL[col]
    return (box(x, y, w, ROW - 8, colour, 0.10) + text(x + 10, y + 16, title, 13, "bold")
            + text(x + 10, y + 32, hint, 11, fill="#555"))


def draw(path: Path):
    parts, y = [], 70
    for family, colour, acqs in FAMILIES:
        top = y
        for acq, hint, label, bids, maps in acqs:
            rows = max(1, len(maps))
            ay = y + (rows - 1) * ROW / 2
            parts.append(node("acq", ay, acq, hint, colour))
            ax, aw = COL["acq"]
            parts.append(text(ax + aw - 8, ay + 16, label, 11, "bold", colour, "end"))
            parts.append(text(ax + aw - 8, ay + 32, bids, 10, fill="#333", anchor="end"))
            for i, (m, mh, ml, mb) in enumerate(maps):
                my = y + i * ROW
                parts.append(node("map", my, m, mh, colour))
                mx, mw = COL["map"]
                parts.append(text(mx + mw + 12, my + 16, ml, 11, "bold", colour))
                parts.append(text(mx + mw + 12, my + 32, mb, 10, fill="#333"))
                parts.append(edge(ax + aw, ay + (ROW - 8) / 2, mx, my + (ROW - 8) / 2, colour))
            y += rows * ROW
        fx, fw = COL["family"]
        fh = y - top - 8
        parts.insert(0, box(fx, top, fw, fh, colour, 0.85))
        parts.append(text(fx + fw / 2, top + fh / 2 + 4, family, 13, "bold", "#fff", "middle"))
        # family -> each acquisition
        yy = top
        for acq, hint, label, bids, maps in acqs:
            rows = max(1, len(maps))
            ay = yy + (rows - 1) * ROW / 2
            parts.append(edge(fx + fw, top + fh / 2, COL["acq"][0], ay + (ROW - 8) / 2, colour))
            yy += rows * ROW
        y += GAP
    height = y + 60
    head = (
        text(COL["family"][0], 30, "Modality family", 14, "bold")
        + text(COL["acq"][0], 30, "Acquisition (protocol)", 14, "bold")
        + text(COL["acq"][0], 48, "right edge: pipeline label \u2192 BIDS suffix", 11, fill="#666")
        + text(COL["map"][0], 30, "Derived map (scanner-made)", 14, "bold")
        + text(COL["map"][0] + COL["map"][1] + 12, 30, "Label \u2192 BIDS", 14, "bold"))
    foot = text(20, height - 30, "* PD has no label of its own: OTHER, or T2 when the name also says T2 "
                "(e.g. \"PD/T2\").   \u2020 Listed in .bidsignore: BIDS has no released suffix for it yet.",
                11, fill="#555")
    foot += text(20, height - 12, "\u2074 the phase mask is usually applied 4 times.   "
                 "Labels: mriDICOMpipeline classify.py / select roles. BIDS: select --bids --publish.",
                 11, fill="#555")
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{height}" viewBox="0 0 {W} {height}" '
           f'font-family="Segoe UI, Helvetica, Arial, sans-serif">'
           '<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" '
           'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#666"/></marker></defs>'
           f'<rect width="{W}" height="{height}" fill="#fff"/>{head}{"".join(parts)}{foot}</svg>')
    path.write_text(svg + "\n", encoding="utf-8", newline="\n")
    return path


if __name__ == "__main__":
    print(draw(Path(sys.argv[1] if len(sys.argv) > 1 else "docs/images/mri-protocol-map.svg")))

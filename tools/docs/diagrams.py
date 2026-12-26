"""Draw the README's charts in docs/images/: pipeline-overview.svg, select-decision.svg and export-release.svg.

Standard library only. Run from the repository root after a change to what a command reads, writes or decides:

    python tools/docs/diagrams.py [output folder]
"""

from __future__ import annotations

import sys
from html import escape
from pathlib import Path

INK, SOFT, LINE = "#1f2937", "#4b5563", "#64748b"
BLUE, GREEN, AMBER, GREY = "#2563eb", "#15803d", "#b45309", "#64748b"
FONT = "-apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"


def text(x, y, s, size=14, weight="normal", fill=INK, anchor="middle", family=None):
    style = f' font-family="{family}"' if family else ""
    return (f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" fill="{fill}" '
            f'text-anchor="{anchor}"{style}>{escape(s)}</text>')


def card(x, y, w, h, colour, title, lines, foot="", dashed=False, mono=False):
    """A titled box: its lines are centred under the title, foot is the folder it writes."""
    dash = ' stroke-dasharray="6 4"' if dashed else ""
    parts = [f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" fill="#fff"/>'
             f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" fill="{colour}" fill-opacity="0.08" '
             f'stroke="{colour}" stroke-width="1.6"{dash}/>',
             text(x + w / 2, y + 28, title, 17, "bold", colour, family="Consolas, Menlo, monospace" if mono else None)]
    parts += [text(x + w / 2, y + 52 + 19 * i, line, 14) for i, line in enumerate(lines)]
    if foot:
        parts.append(text(x + w / 2, y + h - 12, foot, 13, fill=SOFT, family="Consolas, Menlo, monospace"))
    return "".join(parts)


def arrow(points, dashed=False, both=False):
    dash = ' stroke-dasharray="6 4"' if dashed else ""
    start = ' marker-start="url(#head)"' if both else ""
    path = "M" + " L".join(f"{x},{y}" for x, y in points)
    return f'<path d="{path}" fill="none" stroke="{LINE}" stroke-width="2"{dash}{start} marker-end="url(#head)"/>'


def svg(width, height, title, description, parts):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}" font-family="{FONT}" role="img" aria-labelledby="t d">'
            f'<title id="t">{escape(title)}</title><desc id="d">{escape(description)}</desc>'
            '<defs><marker id="head" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
            f'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="{LINE}"/></marker></defs>'
            f'<rect x="1" y="1" width="{width - 2}" height="{height - 2}" rx="14" fill="#fff" stroke="#d1d5db"/>'
            + "".join(parts) + "</svg>\n")


def overview():
    w, gap, left, top, low = 170, 30, 25, 28, 218
    x = [left + i * (w + gap) for i in range(5)]
    main = [(GREY, "DICOM ZIPs", ["as exported from", "the archive, plus a", "list of visits"], "Uploads/", False),
            (BLUE, "1 prepare", ["checks, names and", "unpacks each ZIP"], "DicomExtracted/", True),
            (BLUE, "2 convert", ["turns DICOM into", "NIfTI (dcm2niix)"], "Niftis/", True),
            (BLUE, "3 select", ["picks one scan per", "type, with a reason"], "selection.csv", True),
            (GREEN, "Ready to analyze", ["one scan per type", "per visit"], "Selected/ or BIDS/", False)]
    side = [None,
            (AMBER, "Set aside", ["held, damaged and", "duplicate ZIPs"], "", False),
            (GREY, "summarize", ["tables and plots of", "the whole study"], "", True),
            (AMBER, "4 review", ["you settle the", "close calls"], "", True),
            (GREY, "export", ["a checked copy to", "share, defaced for", "public release"], "", True)]
    parts = [card(x[i], top, w, 132, c, title, lines, foot, mono=mono)
             for i, (c, title, lines, foot, mono) in enumerate(main)]
    parts += [card(x[i], low, w, 106, s[0], s[1], s[2], s[3], dashed=s[0] == AMBER, mono=s[4])
              for i, s in enumerate(side) if s]
    parts += [arrow([(x[i] + w + 3, top + 66), (x[i + 1] - 3, top + 66)]) for i in range(4)]
    parts += [arrow([(x[i] + w / 2, top + 135), (x[i] + w / 2, low - 3)], dashed=i in (1, 3), both=i == 3)
              for i in range(1, 5)]
    for i, (dashed, words) in enumerate(((False, "runs by itself"), (True, "waits for a person"))):
        y = low + 40 + 30 * i
        parts += [arrow([(x[0] + 6, y), (x[0] + 44, y)], dashed), text(x[0] + 54, y + 5, words, 13, fill=SOFT,
                                                                      anchor="start")]
    return svg(2 * left + 5 * w + 4 * gap, low + 106 + 26, "The pipeline at a glance",
               "DICOM ZIPs go through prepare, convert and select to one scan per type per visit. ZIPs with a "
               "problem are set aside, summarize describes the study, review settles close calls and export writes a "
               "copy to share.",
               parts)


def decision():
    h, top, mid = 126, 122, 185
    parts = [card(25, top, 170, h, GREY, "One scan type",
                  ["every candidate", "of one visit, such as", "all its T1 scans"]),
             card(235, top, 215, h, BLUE, "Rule out",
                  ["wrong contrast phase,", "part of the brain only,", "excluded by you"]),
             card(490, top, 215, h, BLUE, "Rank",
                  ["3D before 2D, sequence,", "native resolution,", "diffusion detail"]),
             card(765, 22, 235, 86, GREEN, "One clear winner", ["selected"]),
             card(765, 142, 235, 86, GREEN, "Identical copies", ["one is selected"]),
             card(765, 262, 235, 86, AMBER, "Repeats or missing facts", ["left for review"], dashed=True),
             arrow([(198, mid), (232, mid)]), arrow([(453, mid), (487, mid)]), arrow([(708, mid), (762, mid)]),
             arrow([(735, mid), (735, 65), (762, 65)]), arrow([(735, mid), (735, 305), (762, 305)], dashed=True)]
    return svg(1025, 372, "How select chooses a scan",
               "Candidates of one scan type are ruled out, then ranked. A clear winner or one of several identical "
               "copies is selected; repeats and scans with missing facts are left for review.", parts)


def release():
    parts = [card(25, 112, 170, 86, GREY, "BIDS dataset", ["the chosen scans"]),
             card(240, 112, 190, 86, BLUE, "export", ["new names, cleaned", "headers, final check"], mono=True),
             card(500, 182, 215, 86, AMBER, "You check the images", ["is every face", "removed?"], dashed=True),
             card(815, 42, 185, 86, GREEN, "Copy to share", ["in its own folder"]),
             card(815, 182, 185, 86, GREY, "Not released", ["the copy is removed"]),
             arrow([(198, 155), (237, 155)]), arrow([(433, 140), (465, 140), (465, 70), (812, 70)]),
             arrow([(433, 170), (465, 170), (465, 225), (497, 225)]),
             arrow([(718, 210), (745, 210), (745, 100), (812, 100)], dashed=True),
             arrow([(718, 240), (812, 240)], dashed=True),
             text(607, 62, "collaborator copy, not defaced", 13, fill=SOFT),
             text(458, 212, "defaced", 13, fill=SOFT, anchor="end"),
             text(751, 150, "approve", 13, fill=SOFT, anchor="start"), text(765, 260, "discard", 13, fill=SOFT)]
    return svg(1025, 300, "How export releases a copy",
               "export writes a copy of the BIDS dataset. A collaborator's copy that is not defaced is ready. A "
               "defaced copy waits until a person has checked the images: approved, it is released; discarded, it is "
               "removed.", parts)


if __name__ == "__main__":
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parents[2] / "docs" / "images")
    for name, drawing in (("pipeline-overview.svg", overview()), ("select-decision.svg", decision()),
                          ("export-release.svg", release())):
        (folder / name).write_text(drawing, encoding="utf-8", newline="\n")
        print(folder / name)

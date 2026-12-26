"""Draw the README's example of a summarize plot, docs/images/scan-quality.png, from a made-up study.

Needs the plots extra. Every subject, date and scan is drawn from a seeded random generator; no project is read.
Run from the repository root:

    python tools/docs/study_plots.py OUT_DIR

OUT_DIR gets every study plot; copy scan_quality.png to docs/images/scan-quality.png.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
import random
import struct
import sys

from mri_dicom_pipeline.plots import draw, style, tables

LISTED = ["T1", "T2", "FLAIR", "DWI", "SWI"]
SHARE = {"T1": 0.97, "T2": 0.74, "FLAIR": 0.92, "DWI": 0.85, "SWI": 0.52}
FAMILY = {"T1": "T1_3D_IRGRE", "T2": "T2_2D_TSE", "FLAIR": "FLAIR_3D", "DWI": "DWI_TRACE", "SWI": "SWI_3D"}
SCANNERS = [("GE 3 T", 5), ("SIEMENS 3 T", 4), ("SIEMENS 1.5 T", 2), ("Philips 3 T", 1)]


def study(subjects=120, seed=11):
    rng, visits = random.Random(seed), []
    for s in range(subjects):
        day = date(2016, 1, 1).toordinal() + rng.randint(0, 1500)
        for _ in range(rng.choice([1, 2, 3, 3, 4, 5, 6])):
            if day > date(2025, 12, 31).toordinal():
                break
            found = {}
            for m in LISTED:
                if rng.random() < SHARE[m]:
                    flat = m in ("T2", "DWI") or rng.random() < 0.2
                    found[m] = [{"quality": "2D" if flat else rng.choice(["3D <=1.0 mm", "3D <=1.0 mm", "3D <=1.3 mm"]),
                                 "family": FAMILY[m], "acq": "2D" if flat else "3D"}]
            visits.append({"subject": f"S{s:03d}", "day": day, "year": date.fromordinal(day).year,
                           "scanner": rng.choices(*zip(*SCANNERS))[0], "modalities": found})
            day += rng.randint(240, 560)
    return visits


def strip(path):
    """Keep only the PNG's image chunks: the repository's images hold no other data, not even the print size."""
    data = path.read_bytes()
    kept, at = [data[:8]], 8
    while at < len(data):
        end = at + 12 + struct.unpack(">I", data[at:at + 4])[0]
        if data[at + 4:at + 8] in (b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"):
            kept.append(data[at:end])
        at = end
    path.write_bytes(b"".join(kept))


def main(folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    visits = study()
    scope = f"Made-up data; {len({v['subject'] for v in visits})} subjects with {len(visits)} sessions"
    with style.context():
        for plot in tables.study_plots(visits, LISTED, [], scope, every=True):
            if plot.kind in draw.DRAW:
                path = folder / f"{plot.name}.png"
                style.save_png(draw.DRAW[plot.kind](plot), path)
                strip(path)
                print(plot.name)


if __name__ == "__main__":
    main(sys.argv[1])

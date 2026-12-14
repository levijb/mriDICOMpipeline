"""Compare export's defacing with pydeface's own command on a few reference scans, for the pilot (0.18.0).

    python tools/realdata/compare_pydeface.py <BIDS root> <export folder> <Reports/export/<date_time> folder> [N]

For the first N scans (default 3) that defacing.csv lists with method "template" (each visit's reference, a 3D
structural scan), it runs `python -m pydeface` on the source scan in a temporary folder (with NIPYPE_NO_ET=1, so
nipype makes no network check), then compares the head voxels each removed: the export's copy holds a stored 0 where
the export removed a voxel, and pydeface's output is the source times its trilinear mask. "Head" is the voxels at or
above 10% of the source's 99th percentile, as export's checks count it.

Printed, per scan, numbered 1 to N: the % of the head each removed, and the % of the head where the two differ. They
should differ only in pydeface's one-voxel trilinear band at the mask's edge. No name, path or label is printed, and
pydeface's own output (which names paths) is discarded. It needs the deface extra and FSL loaded (pydeface calls
flirt through nipype), and reads only: the temporary folder, which holds a defaced copy, is removed at the end.
"""

from __future__ import annotations

import argparse
import csv
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def rows(path):
    with Path(path).open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("bids_root", type=Path)
    parser.add_argument("export", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("n", type=int, nargs="?", default=3)
    args = parser.parse_args(argv)
    import nibabel as nib
    import numpy as np
    sources = {r["export"]: r["source"] for r in rows(args.report / "files.csv") if r["kind"] == "data"}
    chosen = [r["export"] for r in rows(args.report / "defacing.csv")
              if r["method"] == "template" and r["outcome"] == "defaced" and r["export"] in sources][:args.n]
    if not chosen:
        print("No reference scan (method template) was defaced in that report.")
        return 1
    env = dict(os.environ, NIPYPE_NO_ET="1")
    for k, name in enumerate(chosen, 1):
        source, copy = args.bids_root / sources[name], args.export / name
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "pydeface.nii.gz"
            result = subprocess.run([sys.executable, "-m", "pydeface", str(source), "--outfile", str(out), "--force"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, timeout=3600)
            if result.returncode != 0 or not out.is_file():
                print(f"Scan {k}: pydeface failed (exit {result.returncode})")
                continue
            theirs = np.asanyarray(nib.load(str(out)).dataobj, dtype=np.float64)
        before = np.asanyarray(nib.load(str(source)).dataobj, dtype=np.float64)
        ours = np.asanyarray(nib.load(str(copy)).dataobj, dtype=np.float64)
        before, ours, theirs = (x.reshape(x.shape[:3]) for x in (before, ours, theirs))
        head = before >= 0.1 * np.percentile(before, 99)
        removed_ours = head & (ours == 0)
        removed_theirs = head & (np.abs(theirs) < 0.5 * np.abs(before))
        total = head.sum()
        differ = (removed_ours ^ removed_theirs).sum()
        print(f"Scan {k}: head removed by export {100 * removed_ours.sum() / total:.1f}%, by pydeface "
              f"{100 * removed_theirs.sum() / total:.1f}%; they differ on {100 * differ / total:.2f}% of the head")
    return 0


if __name__ == "__main__":
    sys.exit(main())

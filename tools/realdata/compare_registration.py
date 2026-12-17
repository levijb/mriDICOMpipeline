"""Compare rigid registrations for export's defacing on a pilot's BIDS root (0.18.0, Step 2c).

    python tools/realdata/compare_registration.py --bids-root DIR --work DIR [--limit N] [--workers N]

It decides whether the correlation ratio, mutual information or the headers alone make the better rigid default. Per
visit, it plans the grid groups as export does (deface.plan), registers pydeface's template once to the reference
(the first structural group, in role order, whose template registration passes export's checks; on a copy of about
1 mm, as export does), and then for every other grid runs four variants of the rigid step, each with the face mask
resampled into the grid as export does:

  (a) copies of about 1 mm, from the headers, no search, the correlation ratio (2c's);
  (b) the same with mutual information (export's since Step 2d);
  (c) copies with 2b's +-20 degree search and mutual information;
  (d) the headers alone: the identity in world millimetres, no flirt.

Printed, counts only: per variant, the displacement (the farthest a corner of the reference's head box moves) in bins
by the grid's thickest voxel side, the failures, and the median and longest seconds (registration and resampling); for
(a) to (c), the share of the grid's head voxels whose mask differs from (d)'s, in bins; and how often (a) and (b)
disagree by more than 5 mm at a corner of the reference's head box. No name, label, date or path is printed.

--work is private: it holds 3D images, copies and masks, which show faces. It must be new or empty, may not lie inside
the BIDS root, and is removed at the end, also after an error, Ctrl+C or SIGTERM (the running flirt calls stop; after
a stop the counts cover the visits finished, and the exit is 130 or 143). The tool only reads the BIDS root, and needs
what export's defacing needs: Linux or macOS, the deface extra and FSL loaded (deface.missing); it refuses otherwise.
Each flirt call has export's time limit (fsl.FLIRT_TIMEOUT); one that fails or runs out is counted as failed.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent import futures
from pathlib import Path
import shutil
import signal
from statistics import median
import sys
import threading
import time
from types import SimpleNamespace

from mri_dicom_pipeline import export
from mri_dicom_pipeline.export import deface, source

# (name, description, cost, search); (d) has no flirt. (d) runs first, so each other mask is compared and dropped.
VARIANTS = (("d", "the headers alone (no flirt)", None, False),
            ("a", "copies, no search, correlation ratio", "corratio", False),
            ("b", "copies, no search, mutual information (export's)", "mutualinfo", False),
            ("c", "copies, +-20 degree search, mutual information (2b's)", "mutualinfo", True))
MOVED_BINS = (0, 2, 5, 10, 20)
THICKEST = ("up to 1.5 mm", "1.5 to 3 mm", "over 3 mm")
DIFFER = ("under 1%", "1 to 5%", "5% or more")
DISAGREE_MM = 5.0


class Stop:
    """The run's stop, as convert.run_converter needs it (is_set and wait): Ctrl+C, SIGTERM or a worker's error."""

    def __init__(self):
        self.event, self.signum = threading.Event(), None

    def __call__(self, signum, frame):
        if self.signum is None:
            self.signum = signum
        self.event.set()

    def is_set(self):
        return self.event.is_set()

    def wait(self, timeout):
        return self.event.wait(timeout)


def moved_bin(value):
    for low, high in zip(MOVED_BINS, MOVED_BINS[1:]):
        if low <= value < high:
            return f"{low}-{high}"
    return f">={MOVED_BINS[-1]}"


def thickest_bin(side):
    return THICKEST[0] if side <= 1.5 else THICKEST[1] if side <= 3 else THICKEST[2]


def differ_bin(share):
    return DIFFER[0] if share < 0.01 else DIFFER[1] if share < 0.05 else DIFFER[2]


def compare_visit(v, tools, place, stop):
    """One visit's grids other than the reference's: [{"thickest": the grid's thickest voxel side in mm, "variants":
    {name: {"moved", "seconds"} or {"failed", "seconds"}}, "differ": {name: share of head voxels}, "disagree": (a)
    and (b) more than DISAGREE_MM apart, or None}], with "unmeasured" grids (no signal, unreadable) counted apart.
    None when the visit has no reference."""
    import nibabel as nib
    import numpy as np
    planned = export._plan_visit(v, v["code"], "01", [])
    groups, _ = deface.plan(planned)
    place.mkdir(parents=True)

    def check():
        if stop.is_set():
            raise deface.Stopped

    def prepare(n, g):
        if "image3d" not in g:
            g["place"] = place / f"group_{n}"
            g["place"].mkdir()
            g["image3d"], _ = deface.image3d(g["image"], v["folder"] / g["image"]["data"]["path"], g["place"])
        return g["image3d"]

    reference = None
    for n, g in sorted(((n, g) for n, g in enumerate(groups) if g["structural"] is not None),
                       key=lambda item: (item[1]["structural"], item[0])):
        check()
        try:
            registered = tools.template_mask(prepare(n, g), g["place"])
            facts = deface.measure(g["image3d"], registered["mask"])
        except (deface.Failed, ValueError, EOFError):
            continue
        if deface.template_reason(facts) is None:
            reference = (n, g, registered, facts)
            break
    if reference is None:
        return None
    ref_n, ref, registered, ref_facts = reference
    out = []
    for n, g in enumerate(groups):
        if n == ref_n:
            continue
        check()
        try:
            native = prepare(n, g)
            head, _ = deface.head_of(native)
            thickest = max(abs(float(z)) for z in nib.load(str(native)).header.get_zooms()[:3])
            small = tools.coarse(native, g["place"])
        except (deface.Failed, ValueError, EOFError, OSError):
            out.append({"unmeasured": True})
            continue
        grid = {"thickest": thickest, "variants": {}, "differ": {}, "disagree": None}
        baseline = None
        for name, _, cost, search in VARIANTS:
            check()
            started = time.monotonic()
            try:
                world = np.eye(4) if cost is None else tools.rigid_world(registered["copy"], small, g["place"], cost,
                                                                         search, f"rigid_{name}")
                mask = tools.carried_mask(world, ref["image3d"], registered, native, g["place"], f"mask_{name}")
                keep = np.asanyarray(nib.load(str(mask)).dataobj).reshape(head.shape) > 0.5
            except (deface.Failed, ValueError) as e:
                grid["variants"][name] = {"failed": getattr(e, "reason", "unreadable"),
                                          "seconds": time.monotonic() - started}
                continue
            grid["variants"][name] = {"world": world, "seconds": time.monotonic() - started,
                                      "moved": deface.displacement(world, ref_facts["corners"])}
            if name == "d":
                baseline = keep
            elif baseline is not None:
                grid["differ"][name] = float((head & (keep != baseline)).sum()) / float(head.sum())
            del keep
        a, b = grid["variants"].get("a", {}), grid["variants"].get("b", {})
        if "world" in a and "world" in b:
            apart = np.linalg.norm(((a["world"] - b["world"]) @ ref_facts["corners"])[:3], axis=0)
            grid["disagree"] = bool(np.max(apart) > DISAGREE_MM)
        out.append(grid)
    return out


def report(visits, no_reference, grids):
    measured = [g for g in grids if not g.get("unmeasured")]
    print(f"Visits: {visits - no_reference} compared, {no_reference} without a reference (skipped); "
          f"{len(measured)} grids compared, {len(grids) - len(measured)} not measured (no signal or unreadable)")
    print("\nDisplacement in mm (the farthest a corner of the reference's head box moves), by the grid's thickest "
          "voxel side")
    columns = [moved_bin(low) for low in MOVED_BINS] + ["failed"]
    for name, description, _, _ in sorted(VARIANTS):
        counts, seconds = defaultdict(Counter), []
        for g in measured:
            result = g["variants"].get(name)
            if result is None:
                continue
            seconds.append(result["seconds"])
            counts[thickest_bin(g["thickest"])]["failed" if "failed" in result else moved_bin(result["moved"])] += 1
        print(f"\n({name}) {description}")
        if name != "d":
            print("  " + "".ljust(14) + "".join(c.rjust(8) for c in columns))
            for row in THICKEST:
                print("  " + row.ljust(14) + "".join(str(counts[row][c]).rjust(8) for c in columns))
        failed = sum(c["failed"] for c in counts.values())
        print((f"  seconds: median {median(seconds):.1f}, longest {max(seconds):.1f}" if seconds else "  (none)")
              + (f"; failed {failed}" if failed else ""))
    print("\nMask difference from (d): the share of the grid's head voxels whose mask differs, in grids")
    print("  " + "".ljust(6) + "".join(c.rjust(13) for c in DIFFER + ("not compared",)))
    for name in ("a", "b", "c"):
        counts = Counter(differ_bin(g["differ"][name]) if name in g["differ"] else "not compared" for g in measured)
        print("  " + f"({name})".ljust(6) + "".join(str(counts[c]).rjust(13) for c in DIFFER + ("not compared",)))
    both = [g["disagree"] for g in measured if g["disagree"] is not None]
    print(f"\n(a) and (b) disagree by more than {DISAGREE_MM:.0f} mm: {sum(both)} of {len(both)} grids where both "
          "registered")


def refuse(text):
    print(f"ERROR: {text}", file=sys.stderr)
    return 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bids-root", type=Path, required=True, help="A BIDS root made by select --bids --publish")
    parser.add_argument("--work", type=Path, required=True,
                        help="A new or empty private folder, outside the BIDS root; removed at the end")
    parser.add_argument("--limit", type=int, default=None, help="Compare the first N visits only")
    parser.add_argument("--workers", type=int, default=1, help="Visits compared at once (default 1)")
    args = parser.parse_args(argv)
    root, work = args.bids_root.resolve(), args.work.resolve()
    if args.workers < 1 or (args.limit is not None and args.limit < 1):
        return refuse("--workers and --limit take a whole number of 1 or more")
    if work == root or root in work.parents:
        return refuse("--work may not lie inside the BIDS root: it holds faces")
    if work.exists() and (not work.is_dir() or any(work.iterdir())):
        return refuse("--work must be a new or empty folder: it is removed at the end")
    lacking = deface.missing()
    if lacking:
        return refuse(lacking)
    try:
        source.check_marker(root)
        found = source.read_root(SimpleNamespace(bids_root=root, subjects=None, subject_column=None, mode="dua"),
                                 lambda line: None)
    except ValueError as e:
        return refuse(str(e).replace(str(root), "the BIDS root"))
    except OSError as e:
        return refuse(f"the BIDS root can't be read ({e.strerror or type(e).__name__})")
    visits = found["visits"][:args.limit] if args.limit else found["visits"]
    stop = Stop()
    previous = {s: signal.signal(s, stop) for s in (signal.SIGINT, signal.SIGTERM)}
    work.mkdir(parents=True, exist_ok=True)
    grids, done, no_reference, stopped = [], 0, 0, False
    try:
        tools = deface.tools(stop, work)
        with futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
            jobs = [pool.submit(compare_visit, v, tools, work / f"visit_{k}", stop) for k, v in enumerate(visits)]
            try:
                for job in futures.as_completed(jobs):
                    result = job.result()
                    done += 1
                    if result is None:
                        no_reference += 1
                    else:
                        grids += result
            except BaseException:
                stop.event.set()
                for job in jobs:
                    job.cancel()
                raise
    except deface.Stopped:
        stopped = True
    except Exception as e:  # noqa: BLE001  (its text may name a path: the type only)
        print(f"ERROR: stopped by an error ({type(e).__name__})", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(work, ignore_errors=True)
        for s, handler in previous.items():
            signal.signal(s, handler)
        if work.exists():
            print("WARNING: --work could not be removed entirely: remove it, it holds faces", file=sys.stderr)
    if stopped:
        print(f"Stopped after {done} of {len(visits)} visits; the counts below cover those.")
    report(done, no_reference, grids)
    return (143 if stop.signum == signal.SIGTERM else 130) if stopped else 0


if __name__ == "__main__":
    sys.exit(main())

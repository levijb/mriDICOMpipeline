"""The QC of a defaced export at its full size (0.27.0): flagged sessions, each with its full QC page, and contact
sheets for every other session.

The owner's rule (2026-12-17): a public release defaces thousands of scans, one QC page per session, too many to look
at one by one. So the sessions whose evidence says a person should look closely are flagged and keep their full page;
every other session goes on a contact sheet, about SHEET_SESSIONS to a sheet. The owner looks at every sheet, opens
the full page of anything suspicious, and records a decision for every sheet and every flagged page (decisions.py).

1. Flagged (reasons): a session whose scan needed another try (defacing.csv's first_try); one left out for a defacing
   reason (every reason but NOT_COUNTED: a projection is never defaced, and a withheld scan is the owner's own
   decision); one whose scans of a kind (T1w, FLAIR, ...) were all left out; a rigid move, a scan's own worst shift or
   a removed share near its limit (FLAGS: NEAR_LIMIT of deface's limit, or under twice the least a template
   registration must remove); no face in view; a template registered on the scan itself (template_per_scan); and a
   QC page that was not drawn. The reasons go to qc/flagged.csv with the session's export label, never a study code or
   a date, and its full page to qc/flagged/<label>.png: a copy of the visit's page, or, when the build drew none, a
   page drawn from the release (the removed region black, not red).
2. A contact sheet (draw_sheet) holds a tile per session, in export-label order: every scan of the session as released,
   small, twice: its mid-sagittal slice, and its side view, the brightest voxel across left-right (views). A face that
   is left shows as a profile in the side view wherever the head lies left or right; defaced, the front of the face is
   black in both. A 4D scan shows the volume its registration used (deface.volume_index). A tile is labelled with the
   session's export label and its scans' names after the session (T1w, FLAIR), a sheet's title with its number of all
   sheets and the run: no study code, date or path. qc/sheets.csv lists each sheet's tiles and their scans.
3. make() writes all of it into the report's qc/ folder, at the end of every defaced build and with export
   --qc-sheets RUN_ID for a run that waits, also one built by 0.25.0 or 0.26.0. It reads only the report (release.json,
   manifest.csv, files.csv, omitted.csv, defacing.csv and the pages in qc/) and the waiting folder, each file of which
   is checked against the manifest as it is read; it writes only into qc/. qc/review.json records what was made, with
   each sheet's and page's SHA-256, which a decision must match.

The sheets and pages show faces: they are private, like the rest of the report. numpy and matplotlib draw them (the
plots extra); a page drawn from the release needs nibabel too (the deface extra).
"""

from __future__ import annotations

import concurrent.futures as futures
import csv
from datetime import datetime
import hashlib
import io
import math
from pathlib import Path
import shutil

from .. import __version__, fsutil, nifti, reports
from ..selection.metadata import nifti_grid
from . import deface, qc

FORMAT = 1
REVIEW = "review.json"
SHEET_SESSIONS = 50  # sessions on a contact sheet
NEAR_LIMIT = 0.75  # a measure at three quarters of its limit or beyond is near it
NOT_COUNTED = ("projection_not_defaceable", "withheld_at_qc")
TEMPLATE_METHODS = ("template", "template_per_scan")
FLAGS = {"near_limit": NEAR_LIMIT,
         "displacement_mm": NEAR_LIMIT * deface.MAX_DISPLACEMENT_MM,
         "worst_shift_mm": NEAR_LIMIT * deface.SHIFT_MM,
         "removed_percent": round(100 * NEAR_LIMIT * deface.MAX_REMOVED, 2),
         "template_removed_percent_below": round(100 * 2 * deface.MIN_REMOVED, 2),
         "left_out_not_counted": list(NOT_COUNTED), "sessions_per_sheet": SHEET_SESSIONS}
FLAGGED_FIELDS = ["session", "page", "reasons"]
SHEET_FIELDS = ["sheet", "tile", "session", "scans"]
# A sheet's layout, in pixels at 100 dpi.
THUMB, GAP, SCAN_GAP, PAD, LABEL_PX, CAPTION_PX, TITLE_PX = 112, 4, 12, 16, 18, 16, 64
VIEWS_ACROSS = 20  # thumbnails across a sheet, at most
NOTE = ("Each scan as released: its mid-sagittal slice, then its side view (the brightest voxel across left-right). "
        "A face left shows as a profile: a nose, lips or a chin. Defaced, the front of the face is black.")


def _n(n, word, words=None):
    return f"{n:,} {word if n == 1 else words or word + 's'}"


# ---- what the report says ------------------------------------------------------------------------------------------

def session_of(export):
    """'sub-001/ses-01' of an export path ('sub-001/ses-01/anat/...')."""
    return "/".join(export.split("/")[:2])


def short(export):
    """A scan's name after its session, without the extension: 'T1w', 'ce-gadolinium_T1w', 'acq-dwi_dir-j_epi'."""
    subject, session, *_ = export.split("/")
    name = export.split("/")[-1]
    prefix = f"{subject}_{session}_"
    name = name[len(prefix):] if name.startswith(prefix) else name
    return name[:-7] if name.endswith(".nii.gz") else name


def file_name(label):
    """A session's file name: 'sub-001_ses-01.png'."""
    return label.replace("/", "_") + ".png"


def _rows(path):
    try:
        with Path(path).open(newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))
    except FileNotFoundError:
        return []


def _number(cell):
    try:
        value = float(cell)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def read_run(report, record):
    """{session label: {"scans": the release's data files of the session (export paths, manifest order), "sha256":
    {export path: SHA-256}, "tried": its defacing.csv rows, "left": its omitted.csv rows, "page": the name of its
    visit's QC page in qc/ (the build names it by study code and date), or None}}."""
    from . import release
    manifest = release.manifest_rows(report, record)
    sessions = {}

    def at(export):
        return sessions.setdefault(session_of(export), {"scans": [], "sha256": {}, "tried": [], "left": [],
                                                        "page": None})
    for r in manifest:
        if r["kind"] == "data":
            at(r["export"])["scans"].append(r["export"])
            at(r["export"])["sha256"][r["export"]] = r["sha256"]
    omitted = _rows(report / "omitted.csv")
    for r in _rows(report / "files.csv") + omitted:
        if r.get("source") and r.get("export"):
            subject, session = r["source"].split("/")[:2]
            at(r["export"])["page"] = f"{subject[4:]}_{session[4:]}.png"
    for r in _rows(report / "defacing.csv"):
        at(r["export"])["tried"].append(r)
    for r in omitted:
        at(r["export"])["left"].append(r)
    return sessions


def reasons(s, drawn, page_found):
    """Why a session is flagged: [] when it is not. drawn: whether the build drew QC pages; page_found: whether this
    session's page is there."""
    out = []
    for r in s["tried"]:
        scan = short(r["export"])
        if r.get("first_try"):
            out.append(f"{scan}: needed another try ({r['first_try']})")
        if r.get("outcome") != "defaced":
            continue  # counted from omitted.csv below
        if r.get("method") == "template_per_scan":
            out.append(f"{scan}: the template registered on the scan itself")
        if r.get("no_face_in_view") == "true":
            out.append(f"{scan}: no face in view")
        moved = _number(r.get("displacement_mm"))
        if r.get("method") == "rigid" and moved is not None and moved >= FLAGS["displacement_mm"]:
            out.append(f"{scan}: moved {moved:g} mm, near the limit of {deface.MAX_DISPLACEMENT_MM:g} mm")
        shift = _number(r.get("worst_shift_mm"))
        if shift is not None and shift >= FLAGS["worst_shift_mm"]:
            out.append(f"{scan}: a volume's head shifted {shift:g} mm, near the limit of {deface.SHIFT_MM:g} mm")
        for column in ("removed_percent", "worst_removed_percent"):
            removed = _number(r.get(column))
            if removed is not None and removed >= FLAGS["removed_percent"]:
                out.append(f"{scan}: removes {removed:g}% of the head, near the limit of "
                           f"{100 * deface.MAX_REMOVED:g}%")
                break
        removed = _number(r.get("removed_percent"))
        if (r.get("method") in TEMPLATE_METHODS and removed is not None
                and removed < FLAGS["template_removed_percent_below"]):
            out.append(f"{scan}: removes only {removed:g}% of the head (the least is {100 * deface.MIN_REMOVED:g}%)")
    left = [r for r in s["left"] if r["reason"] != "projection_not_defaceable"]
    for r in left:
        if r["reason"] not in NOT_COUNTED:
            out.append(f"{short(r['export'])}: left out ({r['reason']})")
    kinds = {}
    for export in s["scans"] + [r["export"] for r in left]:
        kinds.setdefault(deface.suffix(export.split("/")[-1]), set()).add(export)
    gone = {r["export"] for r in left}
    for kind, members in sorted(kinds.items()):
        if members <= gone:
            out.append(f"every {kind} left out")
    if drawn and not page_found:
        out.append("its QC page was not drawn")
    return out


# ---- the views -----------------------------------------------------------------------------------------------------

def _orientation(rows):
    """For each voxel axis, (the world axis it runs along most, +1 or -1 towards R, A or S)."""
    import numpy as np
    matrix = np.array([row[:3] for row in rows], dtype=float)
    sides = np.linalg.norm(matrix, axis=0)
    if not np.all(sides > 0):
        return [(0, 1), (1, 1), (2, 1)], [1.0, 1.0, 1.0]
    unit = np.abs(matrix / sides)
    out, taken = [None] * 3, set()
    for j in sorted(range(3), key=lambda j: -unit[:, j].max()):
        world = max((w for w in range(3) if w not in taken), key=lambda w: unit[w, j])
        taken.add(world)
        out[j] = (world, 1 if matrix[world, j] >= 0 else -1)
    return out, [float(s) for s in sides]


def _resample(image, size, axis):
    """image resampled along axis to size: means over equal shares when it shrinks, the nearest when it grows."""
    import numpy as np
    n = image.shape[axis]
    if n == size:
        return image
    if n < size:
        return np.take(image, np.minimum((np.arange(size) + 0.5) * n / size, n - 1).astype(int), axis=axis)
    edges = np.floor(np.linspace(0, n, size + 1)).astype(int)
    sums = np.add.reduceat(image, edges[:-1], axis=axis)
    counts = np.diff(edges).astype(np.float32)
    shape = [1] * image.ndim
    shape[axis] = size
    return sums / counts.reshape(shape)


def fit(image, sides, box=THUMB):
    """A 2D image whose pixels are sides (rows, columns) millimetres, resampled to fit a box x box square at its own
    aspect."""
    height, width = image.shape[0] * sides[0], image.shape[1] * sides[1]
    scale = box / max(height, width)
    rows, cols = max(1, min(box, round(height * scale))), max(1, min(box, round(width * scale)))
    return _resample(_resample(image, rows, 0), cols, 1)


def _shown(image, high_percentile):
    """0 to 1 from the 1st to the high_percentile-th percentile."""
    import numpy as np
    image = np.nan_to_num(image.astype(np.float32), nan=0.0, posinf=0.0, neginf=0.0)
    low, high = np.percentile(image, [1, high_percentile])
    if not high > low:
        return np.zeros_like(image)
    return np.clip((image - low) / (high - low), 0.0, 1.0)


def views(path, volume=0, sha256=None):
    """(the mid-sagittal slice, the side view) of one volume of a gzipped NIfTI scan as stored, each fitted to a THUMB
    square: float32 in 0 to 1, rows from the top of the head down, columns from the back to the front. The side view is
    the brightest voxel along the left-right axis, so a face shows as a profile wherever the head lies. The file is read
    once: when sha256 is given, the bytes must have it (ValueError otherwise)."""
    import numpy as np
    from contextlib import closing
    raw = fsutil.retry_locked(Path(path).read_bytes)
    if sha256 is not None and hashlib.sha256(raw).hexdigest() != sha256:
        raise ValueError("a file of the waiting release is not what the final check passed")
    rows = nifti_grid(io.BytesIO(raw))[1]
    with closing(nifti.voxel_blocks(io.BytesIO(raw))) as blocks:
        header = next(blocks)
        for _ in range(volume):
            next(blocks)
        data = np.frombuffer(next(blocks), dtype=deface.dtype(header))
    del raw
    dims = header["dims"]
    shape = [int(d) if k < dims[0] else 1 for k, d in enumerate(dims[1:4])]
    data = data.reshape(shape, order="F")
    axes, sides = _orientation(rows)
    lr = next(j for j, (world, _) in enumerate(axes) if world == 0)
    slope = float(header["fields"]["scl_slope"][0])
    middle = np.take(data, shape[lr] // 2, axis=lr)
    if data.dtype.kind == "f":
        side = (np.fmin if slope < 0 else np.fmax).reduce(data, axis=lr)
    else:
        side = data.min(axis=lr) if slope < 0 else data.max(axis=lr)
    del data
    rest = [j for j in range(3) if j != lr]
    out = []
    for image, top in ((middle, 99.0), (side, 99.5)):
        image = image.astype(np.float32)
        if math.isfinite(slope) and slope < 0:
            image = -image
        if axes[rest[0]][0] == 1:  # rows along A-P: turn so rows run along S-I
            image, along = image.T, (rest[1], rest[0])
        else:
            along = (rest[0], rest[1])
        if axes[along[0]][1] > 0:
            image = image[::-1]  # superior first
        if axes[along[1]][1] < 0:
            image = image[:, ::-1]  # anterior last
        out.append(fit(_shown(image, top), (sides[along[0]], sides[along[1]])))
    return out[0], out[1]


# ---- a sheet ---------------------------------------------------------------------------------------------------------

def layout(tiles):
    """The pixel layout of a sheet: {"width", "height", "across" (scans per tile line), "columns", "tile": (width,
    height)}."""
    most = max([len(scans) for _, scans in tiles] + [1])
    across = min(most, 4)
    lines = math.ceil(most / across)
    columns = max(1, VIEWS_ACROSS // (2 * across))
    tile = (across * (2 * THUMB + GAP) + (across - 1) * SCAN_GAP, LABEL_PX + lines * (THUMB + CAPTION_PX))
    rows = max(1, math.ceil(len(tiles) / columns))
    return {"width": columns * tile[0] + (columns + 1) * PAD, "height": TITLE_PX + rows * (tile[1] + PAD) + PAD,
            "across": across, "columns": columns, "tile": tile}


def _caption(text, width_px, points):
    most = max(4, int(width_px / (0.62 * points * 100 / 72)))
    return text if len(text) <= most else text[:most - 1] + "…"


def draw_sheet(path, title, tiles, note=NOTE):
    """Draw one contact sheet to path (PNG). tiles: [(session label, [(scan name, mid-sagittal, side view)])], the views
    as views() returns them. Returns {"lines": the text drawn, as (text, points), "boxes": {(tile, scan, view): the
    pixel box (left, top, right, bottom) of the image drawn}}, so a test can read the PNG back."""
    import numpy as np
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.colors import to_rgb
    from matplotlib.figure import Figure
    from ..plots.style import FONT, INK, INK2, SURFACE
    plan = layout(tiles)
    width, height = plan["width"], plan["height"]
    canvas = np.empty((height, width, 3), dtype=np.float32)
    canvas[:] = to_rgb(SURFACE)
    texts, boxes = [], {}
    for k, (label, scans) in enumerate(tiles):
        left = PAD + (k % plan["columns"]) * (plan["tile"][0] + PAD)
        top = TITLE_PX + (k // plan["columns"]) * (plan["tile"][1] + PAD)
        texts.append((left, top, label, 9, INK, "bold", "left"))
        for j, (name, *images) in enumerate(scans):
            x = left + (j % plan["across"]) * (2 * THUMB + GAP + SCAN_GAP)
            y = top + LABEL_PX + (j // plan["across"]) * (THUMB + CAPTION_PX)
            for v, image in enumerate(images):
                x0 = x + v * (THUMB + GAP)
                canvas[y:y + THUMB, x0:x0 + THUMB] = 0.0
                h, w = image.shape
                oy, ox = y + (THUMB - h) // 2, x0 + (THUMB - w) // 2
                canvas[oy:oy + h, ox:ox + w] = image[:, :, None]
                boxes[(k, j, v)] = (ox, oy, ox + w, oy + h)
            texts.append((x + THUMB + GAP // 2, y + THUMB + 2, _caption(name, 2 * THUMB + GAP, 7.5), 7.5, INK2,
                          "normal", "center"))
    fig = Figure(figsize=(width / 100, height / 100), dpi=100, facecolor=SURFACE)
    FigureCanvasAgg(fig)
    fig.figimage(canvas, 0, 0, origin="upper", resize=False)
    drawn = []

    def text(x, y, line, size, color, weight="normal", ha="left"):
        fig.text(x / width, 1 - y / height, line, ha=ha, va="top", fontsize=size, family=FONT, color=color,
                 weight=weight)
        drawn.append((line, size))
    text(PAD, 12, title, 13, INK, "bold")
    text(PAD, 36, _caption(note, width - 2 * PAD, 9), 9, INK2)
    for x, y, line, size, color, weight, ha in texts:
        text(x, y, line, size, color, weight, ha)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(str(path), format="png", dpi=100, facecolor=SURFACE)
    return {"lines": drawn, "boxes": boxes}


# ---- making them ---------------------------------------------------------------------------------------------------

def available():
    """None when the sheets can be drawn here, else what is missing."""
    lacking = [name for name in ("numpy", "matplotlib") if not deface._importable(name)]
    return f"the contact sheets need {deface._and(lacking)}: install mri-dicom-pipeline[plots]" if lacking else None


def _release_page(path, label, waiting, s):
    """A flagged session's page drawn from the release, for a session whose build drew none: qc.page with each
    released scan and no tint (the removed region is the scan's own black)."""
    by_name = {r["export"]: r for r in s["tried"]}
    rows = []
    for export in s["scans"]:
        r = by_name.get(export, {})
        moved = _number(r.get("displacement_mm"))
        rows.append({"name": export.split("/")[-1], "method": r.get("method", ""), "first_try": r.get("first_try", ""),
                     "removed": (_number(r.get("removed_percent")) or 0.0) / 100, "displacement": moved,
                     "no_face": r.get("no_face_in_view") == "true", "source": waiting / export, "keep": None,
                     "volume": deface.volume_index({"export": export.split("/", 2)[2]}, waiting / export)})
    left = [(r["export"].split("/")[-1], r["reason"]) for r in s["left"]]
    return qc.page(path, f"{label}  (drawn from the release)", rows, left,
                   note="Left: the mid-sagittal slice as released, the region removed black. Right: the side view "
                        "(maximum intensity) as released.")


def make(report, record, workers=1, stop=None, log=None):
    """The flagged sessions, their pages and the contact sheets of a run that waits, into report/qc/ (the module's
    docstring). Returns the counts: {"sessions", "flagged", "pages_missing", "sheets", "on_sheets", "scans"}. A stop
    raises deface.Stopped and leaves the earlier sheets as they were; so does any error."""
    import numpy as np  # noqa: F401  (before anything is written: views needs it)
    lacking = available()
    if lacking:
        raise ValueError(lacking)
    log = log or (lambda message: None)
    qc_folder = report / "qc"
    waiting = Path(record["waiting"])
    if not waiting.is_dir():
        raise ValueError(f"the waiting release is gone from {waiting}: discard the run and export again")
    sessions = read_run(report, record)
    drawn = bool(record.get("qc", {}).get("drawn"))
    flagged, on_sheets = {}, []
    for label in sorted(sessions):
        s = sessions[label]
        why = reasons(s, drawn, s["page"] is not None and (qc_folder / s["page"]).is_file())
        if why:
            flagged[label] = why
        elif s["scans"]:
            on_sheets.append(label)
    building = qc_folder / ".building_review"
    if building.exists():
        fsutil.remove_tree(building, report)
    building.mkdir(parents=True)
    fsutil.owner_only(qc_folder)
    fsutil.owner_only(building)
    try:
        scans = sum(len(sessions[label]["scans"]) for label in on_sheets)
        pages, missing = [], 0
        (building / "flagged").mkdir()
        for label, why in flagged.items():
            _check(stop)
            s, target = sessions[label], building / "flagged" / file_name(label)
            original = qc_folder / s["page"] if s["page"] else None
            try:
                if original is not None and original.is_file():
                    shutil.copyfile(original, target)
                else:
                    _release_page(target, label, waiting, s)
            except Exception:  # noqa: BLE001  (matplotlib or nibabel on an odd header: this page only)
                target.unlink(missing_ok=True)
                missing += 1
                log(f"A flagged session's page could not be drawn: {label}")
            pages.append({"session": label, "page": f"flagged/{target.name}" if target.is_file() else "",
                          "reasons": "; ".join(why)})
        reports.write_csv(building / "flagged.csv", pages, FLAGGED_FIELDS)
        sheets, listed = [], []
        count = math.ceil(len(on_sheets) / SHEET_SESSIONS)
        width = max(2, len(str(count)))
        (building / "sheets").mkdir()
        for k in range(count):
            _check(stop)
            labels = on_sheets[k * SHEET_SESSIONS:(k + 1) * SHEET_SESSIONS]
            shown = _all_views(waiting, sessions, [(label, export) for label in labels
                                                   for export in sessions[label]["scans"]], workers, stop)
            tiles = [(label, [(short(export), *shown[export]) for export in sessions[label]["scans"]])
                     for label in labels]
            name = f"sheet_{k + 1:0{width}d}.png"
            draw_sheet(building / "sheets" / name, f"Contact sheet {k + 1} of {count}  ·  run {record['run_id']}",
                       tiles)
            sheets.append({"item": f"sheet {k + 1}", "file": f"sheets/{name}", "sessions": len(labels),
                           "sha256": fsutil.sha256(building / "sheets" / name)})
            listed += [{"sheet": k + 1, "tile": j + 1, "session": label,
                        "scans": ";".join(e.split("/", 2)[2] for e in sessions[label]["scans"])}
                       for j, label in enumerate(labels)]
        reports.write_csv(building / "sheets.csv", listed, SHEET_FIELDS)
        _check(stop)
        (qc_folder / REVIEW).unlink(missing_ok=True)  # no review.json while the old and the new are mixed
        for name in ("sheets", "flagged", "sheets.csv", "flagged.csv"):
            old = qc_folder / name
            if old.is_dir():
                fsutil.remove_tree(old, report)
            else:
                old.unlink(missing_ok=True)
            fsutil.retry_locked(lambda new=building / name, old=old: new.rename(old))
    finally:
        fsutil.remove_tree(building, report)
    counts = {"sessions": len(sessions), "flagged": len(flagged), "pages_missing": missing, "sheets": count,
              "on_sheets": len(on_sheets), "scans": scans}
    fsutil.atomic_json(qc_folder / REVIEW, {
        "format": FORMAT, "run_id": record["run_id"], "package_version": __version__, "made": _now(),
        "flags": FLAGS, "counts": counts, "sheets": sheets,
        "pages": [{"item": f"page {p['session']}", "file": p["page"] or None,
                   "sha256": fsutil.sha256(qc_folder / p["page"]) if p["page"] else None} for p in pages],
        "sheets_csv_sha256": fsutil.sha256(qc_folder / "sheets.csv"),
        "flagged_csv_sha256": fsutil.sha256(qc_folder / "flagged.csv")}, indent=1)
    log(f"QC review made: {_n(count, 'contact sheet')} of {_n(len(on_sheets), 'session')}, "
        f"{_n(len(flagged), 'flagged session')} ({missing} without a page)")
    return counts


def _check(stop):
    if stop is not None and stop.is_set():
        raise deface.Stopped


def _all_views(waiting, sessions, jobs, workers, stop):
    """{export path: (mid-sagittal, side view)} of every job (label, export path) of one sheet, workers at a time;
    each file checked against the manifest as it is read. A sheet at a time, so only one sheet's views are held."""
    def one(label, export):
        _check(stop)
        path = waiting / export
        volume = deface.volume_index({"export": export.split("/", 2)[2]}, path)
        return export, views(path, volume, sessions[label]["sha256"][export])
    out = {}
    with futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        running = [pool.submit(one, label, export) for label, export in jobs]
        try:
            for job in futures.as_completed(running):
                export, shown = job.result()
                out[export] = shown
        except BaseException:
            for job in running:
                job.cancel()
            raise
    return out


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")

"""Rebuild the README's review-page screenshot, docs/images/review-row.png, from synthetic data (a 3-D head phantom).

Run it again when the review pages change, from the repository root with the test environment's Python (it needs
numpy, pydicom and the package itself, and Microsoft Edge):

    .venv/Scripts/python.exe tools/docs/screenshots.py OUT_DIR [--images]

OUT_DIR must be new or empty. The script builds a synthetic project in OUT_DIR with the test suite's helpers
(tests/support.py): one subject, S001, whose 20260725 exam holds three repeats of one 3D T1 protocol and a few
small series. A stand-in for dcm2niix runs the test suite's fake converter and then writes a head phantom (3-D
ellipsoids, after the Shepp-Logan phantom) as each large volume's voxels, so `select` leaves the T1 to review
and `review` draws the phantom on the row page. Headless Edge then photographs that page, and the PNG is
rewritten with no ancillary chunks (no text, time or EXIF chunk can carry a path or a machine name).
With --images the finished PNG is also copied into docs/images/. Nothing else is written outside OUT_DIR,
no network is used, and no project data is read.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import zlib

import numpy as np

REPO = Path(__file__).resolve().parents[2]
EDGE_PATHS = (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
              "/usr/bin/microsoft-edge", "/usr/bin/microsoft-edge-stable")

# The exam's fields, as tests/test_selection.py writes them (a GE-like 3 T scanner).
COMMON = {"Manufacturer": "GE MEDICAL SYSTEMS", "ManufacturerModelName": "SIGNA Premier", "MagneticFieldStrength": 3.0,
          "AcquisitionMatrix": [0, 10, 10, 0], "InPlanePhaseEncodingDirection": "ROW",
          "ImageType": ["ORIGINAL", "PRIMARY", "OTHER"]}
T1 = {"MRAcquisitionType": "3D", "ScanningSequence": ["GR"], "SequenceVariant": ["SS"], "ScanOptions": ["IR_GEMS"],
      "RepetitionTime": 6.0, "EchoTime": 2.4, "InversionTime": 450.0, "FlipAngle": 13.0}
FLAIR = {"MRAcquisitionType": "3D", "ScanningSequence": ["SE", "IR"], "RepetitionTime": 6000.0, "EchoTime": 120.0,
         "InversionTime": 1700.0, "FlipAngle": 90.0}
T2 = {"MRAcquisitionType": "2D", "ScanningSequence": ["SE"], "RepetitionTime": 7000.0, "EchoTime": 100.0,
      "FlipAngle": 90.0, "SliceThickness": 4.0}
# The small series are 10 x 10 x 10 mm, so the coverage screen is switched off, as in the tests.
PROFILE = {"roles": {role: {"min_extent_mm": None} for role in ("T1", "T1_POST", "T2", "FLAIR")}}
SIZE = 128  # the T1 grid: 128 x 128 x 128 voxels of 1 mm
# Each T1 repeat (series number): how its phantom differs, so the three columns are told apart.
VARIANTS = {"3": {"turn": 0.0, "shift": 0.0, "noise": 0.0},
            "11": {"turn": 7.0, "shift": 0.04, "noise": 0.0},
            "12": {"turn": 0.0, "shift": 0.0, "noise": 0.05}}

PHANTOM_CONVERTER = r'''
"""dcm2niix stand-in for the screenshots: the test suite's fake converter, then a head phantom as the voxels of
every volume at least 64 voxels on each side. The phantom is 3-D ellipsoids after the Shepp-Logan phantom,
in RAS voxel order (1 mm voxels, no rotation), so the review pages show it as a head."""
import json, os, pathlib, struct, subprocess, sys
import numpy as np

# intensity, semi-axes (x, y, z), centre (x, y, z), turn about the z axis in degrees; on a -1..1 cube
ELLIPSOIDS = [(1.00, (.69, .92, .81), (0, 0, 0), 0),
              (-.55, (.6624, .874, .78), (0, -.0184, 0), 0),
              (-.30, (.11, .31, .22), (.22, 0, 0), -18),
              (-.30, (.16, .41, .28), (-.22, 0, 0), 18),
              (.15, (.21, .25, .41), (0, .35, -.15), 0),
              (.25, (.046, .046, .05), (0, .1, .25), 0),
              (.25, (.046, .046, .05), (0, -.1, .25), 0),
              (.25, (.046, .023, .05), (-.08, -.605, 0), 0),
              (.25, (.023, .023, .02), (0, -.606, 0), 0),
              (.25, (.023, .046, .02), (.06, -.605, 0), 0)]


def phantom(shape, turn=0.0, shift=0.0, noise=0.0, seed=1):
    axes = [np.linspace(-1, 1, n) for n in shape]
    x, y, z = np.meshgrid(*axes, indexing="ij")
    t = np.radians(turn)
    x, y = x * np.cos(t) + y * np.sin(t) - shift, -x * np.sin(t) + y * np.cos(t)
    image = np.zeros(shape)
    for value, (a, b, c), (x0, y0, z0), phi in ELLIPSOIDS:
        p = np.radians(phi)
        u, v = (x - x0) * np.cos(p) + (y - y0) * np.sin(p), -(x - x0) * np.sin(p) + (y - y0) * np.cos(p)
        image[(u / a) ** 2 + (v / b) ** 2 + ((z - z0) / c) ** 2 <= 1] += value
    head = image > 0
    if noise:
        image[head] += np.random.default_rng(seed).normal(0, noise, int(head.sum()))
    image[head] = np.clip(image[head], 0.01, None)  # the background stays exactly 0
    return np.round(image * 1000).astype("<i2")


args = sys.argv[1:]
here = pathlib.Path(__file__).parent
out = pathlib.Path(args[args.index("-o") + 1])
variants = json.loads((here / "variants.json").read_text())
code = subprocess.call([sys.executable, str(here / "fake_converter.py"), *args],
                       env=dict(os.environ, FAKE_CONVERTER_DIMS="1"))
for nii in sorted(out.glob("*.nii")):
    sidecar = nii.with_suffix(".json")
    if not sidecar.exists():
        continue
    raw = bytearray(nii.read_bytes())
    ndim = struct.unpack_from("<h", raw, 40)[0]
    shape = struct.unpack_from("<%dh" % ndim, raw, 42)
    if ndim != 3 or min(shape) < 64:
        continue
    number = str(json.loads(sidecar.read_text()).get("SeriesNumber"))
    voxels = phantom(shape, **variants.get(number, {}))
    struct.pack_into("<8f", raw, 76, 1, 1, 1, 1, 0, 0, 0, 0)  # pixdim: 1 mm voxels
    nii.write_bytes(bytes(raw[:352]) + voxels.tobytes(order="F"))
sys.exit(code)
'''


def series(scratch, study, frame, number, description, time, fields, slices=10, size=10, positions=None):
    from support import mr_series
    f = dict(COMMON, FrameOfReferenceUID=frame, AcquisitionTime=time, SeriesTime=time, **fields)
    if size != 10:
        f["AcquisitionMatrix"] = [0, size, size, 0]
    return mr_series(scratch, slices=slices, study=study, positions=positions, fields=f, description=description,
                     series_number=number, rows=size, columns=size)[1]


def exam(scratch):
    """Localizer, three repeats of a 3D T1 (128 mm cube), 3D FLAIR, 2D T2."""
    from pydicom.uid import generate_uid
    study, frame = generate_uid(), generate_uid()
    objects = series(scratch, study, frame, 2, "3-pl Localizer", "100000",
                     {"ImageType": ["ORIGINAL", "PRIMARY", "LOCALIZER"]}, slices=3)
    for number, time in ((3, "100500"), (11, "103000"), (12, "104000")):
        objects += series(scratch, study, frame, number, "AX 3D T1 BRAVO", time, T1, slices=SIZE, size=SIZE)
    objects += series(scratch, study, frame, 5, "SAG 3D FLAIR", "101000", FLAIR)
    objects += series(scratch, study, frame, 7, "AX T2 FSE", "101500", T2, positions=[i * 4.0 for i in range(10)])
    return objects


def build_sheet(out):
    """The synthetic project and its review sheet; returns the sheet folder."""
    sys.path[:0] = [str(REPO / "tests"), str(REPO / "src")]
    from support import FAKE_CONVERTER, archive_objects, call
    from mri_dicom_pipeline import runner

    project, scratch = out / "project", out / "dicom"
    project.mkdir()
    scratch.mkdir()
    (project / "sessions.csv").write_text("subject_id,scan_date\nS001,2026-07-25\n")
    archive_objects(project, "S001_20260725.zip", exam(scratch))
    tools = out / "converter"
    tools.mkdir()
    (tools / "fake_converter.py").write_text(FAKE_CONVERTER)
    (tools / "phantom_converter.py").write_text(PHANTOM_CONVERTER)
    (tools / "variants.json").write_text(json.dumps(VARIANTS))
    (out / "profile.json").write_text(json.dumps(PROFILE))
    codes = {"prepare": call(project, "prepare"),
             "convert": call(project, "convert", "--dcm2niix-bin", tools / "phantom_converter.py")}
    codes["select"] = runner.main("select", ["--project-root", str(project), "--profile", str(out / "profile.json")])
    codes["review"] = runner.main("review", ["--project-root", str(project)])
    if codes != {"prepare": 0, "convert": 0, "select": 2, "review": 0}:
        raise SystemExit(f"unexpected exit codes: {codes}")
    [sheet] = [p for p in (project / "Reports" / "review").iterdir() if p.is_dir()]
    return sheet


def edge():
    for path in EDGE_PATHS:
        if os.path.exists(path):
            return path
    found = shutil.which("msedge") or shutil.which("microsoft-edge")
    if not found:
        raise SystemExit("Microsoft Edge was not found")
    return found


def screenshot(page, target, profile, width, height, scale):
    command = [edge(), "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
               "--no-default-browser-check", "--disable-extensions", "--disable-sync", "--disable-background-networking",
               "--disable-component-update", "--no-pings", f"--user-data-dir={profile}",
               f"--force-device-scale-factor={scale}", f"--window-size={round(width / scale)},{round(height / scale)}",
               f"--screenshot={target}", page.resolve().as_uri()]
    subprocess.run(command, check=True, capture_output=True, timeout=120)
    if not target.exists():
        raise SystemExit(f"Edge wrote no screenshot of {page.name}")


# ---- PNG: read, crop, write with no ancillary chunk ---------------------------------------------------------------

def chunks(data):
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    at = 8
    while at < len(data):
        length = struct.unpack(">I", data[at:at + 4])[0]
        yield data[at + 4:at + 8], data[at + 8:at + 8 + length]
        at += 12 + length


def read_png(path):
    """An 8-bit RGB or RGBA, non-interlaced PNG as a (height, width, 3) uint8 array (alpha dropped)."""
    idat, header = b"", None
    for kind, body in chunks(Path(path).read_bytes()):
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
    width, height, depth, colour, _c, _f, interlace = header
    if depth != 8 or colour not in (2, 6) or interlace:
        raise SystemExit(f"unexpected PNG format {header}")
    bpp = 3 if colour == 2 else 4
    raw = zlib.decompress(idat)
    stride = width * bpp
    out, prior = bytearray(), bytearray(stride)
    for r in range(height):
        kind, line = raw[r * (stride + 1)], bytearray(raw[r * (stride + 1) + 1:(r + 1) * (stride + 1)])
        if kind == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 255
        elif kind == 2:
            line = bytearray((a + b) & 255 for a, b in zip(line, prior))
        elif kind == 3:
            for i in range(stride):
                line[i] = (line[i] + (((line[i - bpp] if i >= bpp else 0) + prior[i]) >> 1)) & 255
        elif kind == 4:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                b = prior[i]
                c = prior[i - bpp] if i >= bpp else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        out += line
        prior = line
    out = np.frombuffer(bytes(out), np.uint8).reshape(height, width, bpp)
    return out[:, :, :3]


def write_png(path, rgb):
    """IHDR, IDAT and IEND only. Each row takes the filter (none, sub or up) with the smallest sum of bytes."""
    height, width, _ = rgb.shape
    flat = rgb.reshape(height, width * 3).astype(np.int16)
    rows, prior = [], np.zeros(width * 3, np.int16)
    for line in flat:
        sub = (line - np.concatenate([np.zeros(3, np.int16), line[:-3]])) & 255
        up = (line - prior) & 255
        options = [(0, line), (1, sub), (2, up)]
        kind, best = min(options, key=lambda o: int(np.minimum(o[1], 256 - o[1]).sum()))
        rows.append(bytes([kind]) + best.astype(np.uint8).tobytes())
        prior = line

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head)
                           + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))


def trim(rgb, margin=18):
    """Cut the blank page below and right of the content, keeping a margin; the page colour is the last pixel's."""
    paper = rgb[-1, -1].astype(np.int16)
    ink = np.where((np.abs(rgb.astype(np.int16) - paper) > 6).any(axis=2))
    bottom, right = ink[0].max() + margin, ink[1].max() + margin
    return rgb[:min(bottom, rgb.shape[0]), :min(right, rgb.shape[1])]


# Output name: (page in the sheet, window width and height in device pixels, device scale factor). At scale 1.5 the
# page's 14 px text is 21 px in the image, and still about 13 px when GitHub fits the image to its ~880 px column.
SHOTS = {"review-row.png": ("rows/R001.html", 1400, 2200, 1.5)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", type=Path, help="a new or empty folder for the synthetic project and the images")
    parser.add_argument("--images", action="store_true", help="also copy the finished PNGs into docs/images/")
    args = parser.parse_args(argv)
    out = args.out.resolve()
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"{out} is not empty")
    out.mkdir(parents=True, exist_ok=True)
    os.environ["TMP"] = os.environ["TEMP"] = os.environ["TMPDIR"] = str(out / "tmp")
    (out / "tmp").mkdir()
    sheet = build_sheet(out)
    raw, final = out / "raw", out / "images"
    raw.mkdir()
    final.mkdir()
    for name, (page, width, height, scale) in SHOTS.items():
        screenshot(sheet / page, raw / name, out / "edge-profile", width, height, scale)
        write_png(final / name, trim(read_png(raw / name)))
    if args.images:
        target = REPO / "docs" / "images"
        target.mkdir(exist_ok=True)
        for png in sorted(final.glob("*.png")):
            shutil.copyfile(png, target / png.name)
    for png in sorted(final.glob("*.png")):
        kinds = [k.decode() for k, _ in chunks(png.read_bytes())]
        print(f"{png.name}: {png.stat().st_size // 1024} KB, chunks {' '.join(dict.fromkeys(kinds))}")


if __name__ == "__main__":
    main()

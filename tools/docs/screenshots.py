"""Rebuild the README's review-page screenshot, docs/images/review-row.png, from synthetic data (a computed head).

Run it again when the review pages change, from the repository root with the test environment's Python (it needs
numpy, pydicom and the package itself, and Microsoft Edge):

    .venv/Scripts/python.exe tools/docs/screenshots.py OUT_DIR [--images]

OUT_DIR must be new or empty. The script builds a synthetic project in OUT_DIR with the test suite's helpers
(tests/support.py): one subject, S001, whose 20260725 exam holds three repeats of one 3D T1 protocol and a few
small series. A stand-in for dcm2niix runs the test suite's fake converter and then writes a synthetic T1-weighted
head (drawn from simple shapes and seeded noise; no scan data) as each large volume's voxels, so `select` leaves
the T1 to review and `review` draws that head on the row page. Headless Edge then photographs that page, and the PNG is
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
# Each T1 repeat (series number): how its head differs, so the three columns are told apart.
VARIANTS = {"3": {"turn": 0.0, "shift": 0.0, "noise": 0.0},
            "11": {"turn": 7.0, "shift": 0.04, "noise": 0.0},
            "12": {"turn": 0.0, "shift": 0.0, "noise": 0.05}}

PHANTOM_CONVERTER = r'''
"""dcm2niix stand-in for the screenshots: the test suite's fake converter, then a synthetic T1-weighted head as the
voxels of every volume at least 64 voxels on each side. The head is drawn from simple shapes and seeded noise (scalp,
skull, folded cortex, white matter, ventricles, deep grey matter, brainstem, cerebellum, orbits and neck), in RAS
voxel order (1 mm voxels, no rotation), so the review pages show it like a T1 scan. No scan data is used."""
import json, os, pathlib, struct, subprocess, sys
import numpy as np


def _blur(volume, sigma):
    """Gaussian blur (sigma in voxels) through the FFT; edges wrap, which only touches the empty border."""
    freqs = [np.fft.fftfreq(n) for n in volume.shape]
    kx, ky, kz = np.meshgrid(*freqs, indexing="ij", sparse=True)
    kernel = np.exp(-2 * np.pi ** 2 * sigma ** 2 * (kx ** 2 + ky ** 2 + kz ** 2))
    return np.real(np.fft.ifftn(np.fft.fftn(volume) * kernel))


def _field(shape, rng, fine, coarse):
    """Band-limited noise with unit spread: structures between `fine` and `coarse` voxels across."""
    white = rng.standard_normal(shape)
    band = _blur(white, fine) - _blur(white, coarse)
    return band / band.std()


def _sample(volume, x, y, z):
    """Nearest value of a volume laid out on -1..1 at the points (x, y, z)."""
    n = np.array(volume.shape) - 1
    i = np.clip(np.rint((x + 1) / 2 * n[0]), 0, n[0]).astype(int)
    j = np.clip(np.rint((y + 1) / 2 * n[1]), 0, n[1]).astype(int)
    k = np.clip(np.rint((z + 1) / 2 * n[2]), 0, n[2]).astype(int)
    return volume[i, j, k]


def _radius(x, y, z, centre, axes):
    return np.sqrt(((x - centre[0]) / axes[0]) ** 2 + ((y - centre[1]) / axes[1]) ** 2
                   + ((z - centre[2]) / axes[2]) ** 2)


# T1-weighted intensities, 0..1
FAT, SKIN, BONE, MARROW, CSF, GREY, WHITE, DEEP, STEM, MUSCLE, VITREOUS, LENS = (
    .95, .62, .04, .38, .10, .50, .80, .60, .68, .42, .08, .70)


def phantom(shape, turn=0.0, shift=0.0, noise=0.0, seed=1):
    rng = np.random.default_rng(7)  # the anatomy is the same for every repeat; only `seed` changes the noise
    axes = [np.linspace(-1, 1, n) for n in shape]
    x, y, z = np.meshgrid(*axes, indexing="ij")
    t = np.radians(turn)
    x, y = x * np.cos(t) + y * np.sin(t) - shift, -x * np.sin(t) + y * np.cos(t)

    lumpy = _field(shape, rng, 6, 14)                    # gentle irregularity of the outlines
    gyri = _field(shape, rng, 2.4, 6)                    # the folding pattern, read on the brain's surface
    warp = _field(shape, rng, 4, 10)
    image = np.zeros(shape)

    # head: an ellipsoid with a neck; scalp (skin over fat), skull with marrow, then the CSF space
    head = _radius(x, y, z, (0, 0, .06), (.74, .93, .88)) + .012 * lumpy
    neck = _radius(x, y, np.minimum(z, -.35), (0, -.1, -.35), (.52, .6, 9)) + .012 * lumpy
    low = z < -.35
    head = np.where(low, np.minimum(head, neck), head)
    image[head <= 1] = SKIN
    image[head <= .985] = FAT
    image[head <= .955] = MUSCLE
    skull = (head <= .945) & (z > -.42 + .35 * np.clip(-y, 0, 1) - .25 * np.clip(y, 0, 1))
    image[skull] = BONE
    image[skull & (head <= .925) & (head > .905)] = MARROW
    image[skull & (head <= .89)] = CSF * 1.3

    # neck and face below the skull: muscle with fat planes, the spine, the airway
    soft = (head <= .955) & ~skull
    image[soft] = np.where(lumpy[soft] > .9, FAT * .85, MUSCLE)
    for v in range(6):                                     # vertebral bodies and discs
        zc = -.5 - v * .13
        body = (np.abs(x) < .1) & (np.abs(z - zc) < .05) & (np.abs(y + .02 + .1 * (zc + .5)) < .07)
        image[body & soft] = MARROW * 1.4
    airway = ((x / .06) ** 2 + ((y - .17) / .05) ** 2 <= 1) & (z < -.35) & (z > -1)
    image[airway & soft] = 0.0

    # orbits: fat, globe, lens
    for side in (-1, 1):
        orbit = _radius(x, y, z, (side * .27, .66, -.17), (.17, .22, .15))
        image[(orbit <= 1) & (head <= .97)] = FAT
        image[_radius(x, y, z, (side * .27, .75, -.17), (.11, .11, .11)) <= 1] = VITREOUS
        image[_radius(x, y, z, (side * .27, .855, -.17), (.05, .015, .05)) <= 1] = LENS

    # cerebrum and temporal lobes: depth below a folded surface sets cortex, sulci and white matter
    centre, size = (0, -.02, .12), (.635, .82, .69)
    r = _radius(x, y, z, centre, size)
    r = np.where(z < centre[2], _radius(x, y, z, centre, (size[0], size[1], .5)), r) + .015 * lumpy
    depth = (1 - r) * .62
    px, py, pz = [(v - c) / np.maximum(r, .2) * .97 + c + .06 * warp for v, c in zip((x, y, z), centre)]
    folds = _sample(gyri, px, py, pz)
    for side in (-1, 1):
        tc = (side * .4, .06, -.16)
        rt = _radius(x, y, z, tc, (.2, .36, .17)) + .02 * lumpy
        dt = (1 - rt) * .2
        tf = _sample(gyri, (x - tc[0]) / np.maximum(rt, .2) + tc[0] + .06 * warp,
                     (y - tc[1]) / np.maximum(rt, .2) + tc[1], (z - tc[2]) / np.maximum(rt, .2) + tc[2])
        folds = np.where(dt > depth, tf, folds)
        depth = np.maximum(depth, dt)

    # the midline: above the corpus callosum the hemispheres meet at a thin fissure lined with cortex
    cc = _radius(np.zeros_like(x), y, z, (0, -.03, .08), (1, .36, .17))
    mid_x = -.008
    above = (cc > 1.2) & ((z > -.08) | (np.abs(y + .03) > .4))
    medial = np.where(above, np.abs(x - mid_x), 9.0)
    medial_folds = _sample(gyri, np.full_like(x, .5) + .1 * warp, y + .04 * warp, z)
    folds = np.where(medial < depth, medial_folds, folds)
    depth = np.minimum(depth, medial)

    brain = depth > 0
    taper = np.clip(1 - depth / .15, 0, 1)               # sulci narrow with depth and stop at about 10 mm
    sulcus = brain & (np.abs(folds) < .24 * taper)
    cortex = brain & ((depth < .055) | ((np.abs(folds) < 1.1 * taper + .2) & (depth < .15)))
    image[brain] = WHITE
    image[cortex] = GREY
    image[sulcus] = CSF
    # the medial surface: the cingulate sulcus follows the corpus callosum, the others run out from it
    on_mid = brain & above & (medial < .035)
    spoke = np.arctan2(z - .08, (y + .03) * .5)
    medial_sulcus = (np.abs(np.sin(spoke * 7 + 1.2 * warp)) < .14) & (cc > 1.9)
    medial_sulcus |= np.abs(cc - 1.62 - .05 * warp) < .05
    image[on_mid] = GREY
    image[on_mid & medial_sulcus & (cc < (1 - depth / .62) * 9)] = CSF
    image[on_mid & ~medial_sulcus & (np.abs(np.sin(spoke * 7 + 1.2 * warp)) > .75) & (cc > 2.1)
          & (depth > .045)] = WHITE * .9
    image[brain & (np.abs(x - mid_x) < .008) & above] = CSF

    # lateral (Sylvian) fissures, a little wavy
    for side in (-1, 1):
        line = .0 + .3 * (y - .05) + .03 * warp
        sylvian = brain & (side * x > .4) & (np.abs(z - line) < .02) & (y > -.3) & (y < .4)
        image[sylvian] = CSF

    # corpus callosum, ventricles and deep grey matter
    callosum = (cc > 1.0) & (cc <= 1.2) & (z > .05) & (np.abs(x) < .3)
    image[callosum] = WHITE
    for side in (-1, 1):
        zc = .14 + .35 * (y + .05) ** 2
        horn = (((x - side * .07) / .06) ** 2 + ((y + .05) / .33) ** 2 + ((z - zc) / .06) ** 2) <= 1
        image[horn & brain] = CSF
        image[_radius(x, y, z, (side * .15, .17, .11), (.05, .09, .08)) <= 1] = DEEP     # caudate
        image[_radius(x, y, z, (side * .25, .05, .03), (.05, .15, .1)) <= 1] = DEEP * .97  # putamen
        image[_radius(x, y, z, (side * .09, -.13, .0), (.08, .13, .09)) <= 1] = DEEP     # thalamus
        image[_radius(x, y, z, (side * .4, .05, -.17), (.025, .12, .022)) <= 1] = CSF    # temporal horn
    image[(np.abs(x) < .01) & (cc < 1) & (z > .09) & ~callosum] = CSF * 1.6                 # septum
    image[(np.abs(x) < .012) & (_radius(0 * x, y, z, (0, -.06, -.01), (1, .1, .07)) <= 1)] = CSF  # third ventricle

    # brainstem, spinal cord and cerebellum
    yc = -.17 + .3 * (z + .05)
    stem = (((x / .1) ** 2 + ((y - yc) / .11) ** 2) <= 1) & (z < .02) & (z > -1)
    pons = _radius(x, y, z, (0, yc * 0 - .14, -.3), (.13, .12, .12)) <= 1
    cord = (((x / .055) ** 2 + ((y - yc) / .055) ** 2) <= 1) & (z < -.62)
    canal = (((x / .08) ** 2 + ((y - yc) / .08) ** 2) <= 1) & (z < -.62)
    image[(stem & (z > -.62)) | pons] = STEM
    image[canal] = CSF
    image[cord] = STEM
    cb_c, cb_a = (0, -.5, -.32), (.46, .29, .22)
    cb = _radius(x, y, z, cb_c, cb_a) + .015 * lumpy
    inside = (cb <= 1) & ~pons & ~stem
    image[inside] = CSF
    angle = np.arctan2(z - cb_c[2], y - cb_c[1])
    folia = np.sin(cb * 110 + 1.5 * gyri + 2 * np.cos(3 * angle)) > .35
    arbor = (cb < .42) | ((np.cos(angle * 6 + 4 * cb) > .55) & (cb < .82))
    cereb = np.where(arbor, WHITE * .95, GREY * 1.04)
    cereb = np.where(folia & ~arbor & (cb > .45), CSF * 2.5, cereb)
    core = inside & (cb <= .94)
    image[core] = cereb[core]
    image[_radius(x, y, z, (0, -.34, -.24), (.035, .05, .08)) <= 1] = CSF                   # fourth ventricle

    # acquisition: soft edges, a coil shading, then noise inside the head
    image = _blur(image, .6)
    shade = 1 + .1 * np.clip(_blur(rng.standard_normal(shape), 18) * 25, -1, 1) + .06 * (y + z)
    image *= shade
    inside_head = head <= 1
    texture = np.random.default_rng(seed)
    image[inside_head] += texture.normal(0, .018 + noise, int(inside_head.sum()))
    image[~inside_head] = 0
    image[inside_head] = np.clip(image[inside_head], .01, None)  # the background stays exactly 0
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

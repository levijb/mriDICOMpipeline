"""The middle slice of a NIfTI volume in each plane, as PNG images, with the standard library only.

A port of the middle-slice part of tools/realdata/inspect_images.py without numpy or nibabel: the same plane
orientation (the subject's left on the left, the neurological view), the same display window and the same PNG
writer. Each file is read once: its sha256 is computed over every byte while only the header and the first
volume are decompressed.
"""

from __future__ import annotations

import array
from collections import Counter
import hashlib
import io
import math
import struct
import sys
import zlib

from .. import nifti

BLOCK = 1024 * 1024
SAMPLE = 200_000  # voxels of the first volume the display window is computed from, at most
MAX_VOLUME_BYTES = 1024 * 1024 * 1024
PLANES = ("sag", "cor", "ax")
PLANE_NAMES = {"sag": "sagittal", "cor": "coronal", "ax": "axial"}
# Per plane: the RAS axis held at its middle, then the RAS axes of the image's columns and rows. Rows run from the
# top (superior, or anterior in the axial plane) down; columns from the subject's left, or posterior, across.
PLANE_AXES = {"sag": (0, 1, 2), "cor": (1, 0, 2), "ax": (2, 0, 1)}
# Letters at the image edges (top, bottom, left, right) in the neurological view: the subject's left on the left.
PLANE_LABELS = {"sag": ("S", "I", "P", "A"), "cor": ("S", "I", "L", "R"), "ax": ("A", "P", "L", "R")}
# NIfTI datatype code: (array kind, bytes per voxel); kind "f" is floating point, "s" signed, "u" unsigned.
TYPES = {2: ("u", 1), 4: ("s", 2), 8: ("s", 4), 16: ("f", 4), 64: ("f", 8), 256: ("s", 1), 512: ("u", 2),
         768: ("u", 4), 1024: ("s", 8), 1280: ("u", 8)}
NOT_SHOWN = {128: "colour (RGB) image", 2304: "colour (RGBA) image", 32: "complex image", 1792: "complex image",
             2048: "complex image", 1: "binary image"}
INVERT = bytes(range(255, -1, -1))


class _Inflater:
    """Decompresses a gzip stream fed in blocks, only until the NIfTI header and the first volume are complete.

    A file of several gzip members (as some compressors write) is read across its members. Errors are kept in
    error rather than raised, so the caller can go on hashing the file.
    """

    def __init__(self):
        self.d = zlib.decompressobj(31)
        self.out = bytearray()
        self.need = 4
        self.header = None
        self.done = False
        self.error = None

    def feed(self, block):
        data = block
        try:
            while data and not self.done:
                self.out += self.d.decompress(data, max(self.need - len(self.out), 1))
                data = self.d.unconsumed_tail
                if self.d.eof:
                    data = self.d.unused_data + data
                    self.d = zlib.decompressobj(31)
                self._advance()
        except (ValueError, zlib.error, struct.error) as e:
            self.error, self.done = _reason(e), True

    def _advance(self):
        while not self.done and len(self.out) >= self.need:
            if self.header is not None:
                self.done = True
            elif self.need == 4:
                size = struct.unpack("<i", self.out[:4])[0]
                if size not in (348, 540):
                    size = struct.unpack(">i", self.out[:4])[0]
                if size not in (348, 540):
                    raise ValueError("not a NIfTI file")
                self.need = size
            else:
                self.header = nifti.read_header(io.BytesIO(bytes(self.out[:self.need])))
                size = volume_bytes(self.header)
                if size > MAX_VOLUME_BYTES:
                    raise ValueError("volume too large to show")
                self.need = self.header["vox_offset"] + size


def _reason(error):
    text = str(error)
    return text if isinstance(error, ValueError) and text and len(text) < 80 else type(error).__name__


def spatial_dims(header):
    dims = header["dims"]
    return [int(dims[i]) if i <= dims[0] else 1 for i in (1, 2, 3)]


def volume_bytes(header):
    nx, ny, nz = spatial_dims(header)
    return nx * ny * nz * header["bitpix"] // 8


def render(path):
    """Read path once; return its sha256 and PNGs of the middle slice of its first volume in each plane.

    Returns {"sha256", "images": {plane: PNG bytes}, "mm": {plane: (width_mm, height_mm)}, "note", "error"}.
    sha256 is None only when the file could not be read; error is None, or a short reason when no image could
    be made ("colour (RGB) image", "truncated NIfTI file", an error type). note says which volume of a 4-D file is
    shown. Never raises for an unreadable or unusual file.
    """
    result = {"sha256": None, "images": {}, "mm": {}, "note": "", "error": None}
    digest, inflater = hashlib.sha256(), _Inflater()
    try:
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(BLOCK), b""):
                digest.update(block)
                if not inflater.done:
                    inflater.feed(block)
    except OSError as e:
        result["error"] = type(e).__name__
        return result
    result["sha256"] = digest.hexdigest()
    try:
        result.update(_slices(inflater))
    except (ValueError, struct.error, OverflowError, MemoryError) as e:
        result["error"] = _reason(e)
    return result


def _typecode(kind, size):
    codes = {"f": "fd", "s": "bhilq", "u": "BHILQ"}[kind]
    for code in codes:
        if array.array(code).itemsize == size:
            return code
    raise ValueError(f"no {size}-byte type on this platform")


def affine(fields):
    """The voxel-to-world 3 x 3 matrix (rows: world x, y, z) from the sform, else the qform, else the voxel sizes,
    as metadata.nifti_grid takes it."""
    if fields["sform_code"][0] > 0:
        return [list(fields[name][:3]) for name in ("srow_x", "srow_y", "srow_z")]
    pixdim = fields["pixdim"]
    zoom = [pixdim[1], pixdim[2], pixdim[3] * (-1 if pixdim[0] < 0 else 1)]
    if fields["qform_code"][0] <= 0:
        return [[zoom[i] if j == i else 0.0 for j in range(3)] for i in range(3)]
    b, c, d = fields["quatern_bcd"]
    a = math.sqrt(max(0.0, 1 - b * b - c * c - d * d))
    rotation = [[a * a + b * b - c * c - d * d, 2 * (b * c - a * d), 2 * (b * d + a * c)],
                [2 * (b * c + a * d), a * a + c * c - b * b - d * d, 2 * (c * d - a * b)],
                [2 * (b * d - a * c), 2 * (c * d + a * b), a * a + d * d - c * c - b * b]]
    return [[rotation[i][j] * zoom[j] for j in range(3)] for i in range(3)]


def orientation(matrix):
    """(axes, flips): the RAS axis each voxel axis points along most, and whether it points the negative way.

    Each voxel axis (a column, normalized) is paired with a world axis, the largest remaining entry first, as
    nibabel's io_orientation does for the near-orthogonal affines dcm2niix writes. A zero or invalid matrix gives
    the voxel order unchanged, as inspect_images.py does.
    """
    identity = ([0, 1, 2], [False, False, False])
    columns = []
    for j in range(3):
        column = [matrix[i][j] for i in range(3)]
        norm = math.sqrt(sum(x * x for x in column))
        if not math.isfinite(norm) or norm == 0:
            return identity
        columns.append([x / norm for x in column])
    axes, flips = [0, 0, 0], [False, False, False]
    rows, cols = {0, 1, 2}, {0, 1, 2}
    for _ in range(3):
        i, j = max(((i, j) for i in sorted(rows) for j in sorted(cols)), key=lambda p: abs(columns[p[1]][p[0]]))
        if columns[j][i] == 0:
            return identity
        axes[j], flips[j] = i, columns[j][i] < 0
        rows.discard(i)
        cols.discard(j)
    return axes, flips


def _fill(sample):
    """The value that fills at least 10 % of the sample (a background, or a no-data value), else None."""
    value, count = Counter(sample).most_common(1)[0]
    return value if count >= 0.10 * len(sample) else None


def _percentile(ordered, q):
    k = (len(ordered) - 1) * q / 100
    f = math.floor(k)
    c = min(f + 1, len(ordered) - 1)
    return ordered[f] + (ordered[c] - ordered[f]) * (k - f)


def window(values, floating):
    """Display range from a sample of the stored values, leaving out a fill value: symmetric about zero for signed
    data such as phase, else from the lowest value (or a zero background) to the 99.5th percentile."""
    sample = values[::max(1, len(values) // SAMPLE)].tolist()
    if floating:
        sample = [v for v in sample if math.isfinite(v)]
    if not sample:
        return 0.0, 1.0
    fill = _fill(sample)
    rest = [v for v in sample if v != fill] if fill is not None else sample
    if not rest:
        return fill - 1.0, fill + 1.0
    lo, top = min(rest), max(rest)
    if lo < 0 and -lo > 0.1 * max(top, 0):
        m = _percentile(sorted(abs(v) for v in rest), 99.5) or max(-lo, top) or 1.0
        return -m, m
    hi = _percentile(sorted(rest), 99.5)
    if fill is not None and 0 <= fill <= lo:
        lo = fill
    return (lo, hi) if hi > lo else (lo, top if top > lo else lo + 1.0)


def plane_rows(values, n, axes, flips, plane):
    """The rows of one plane's middle slice, from the top, each a run of voxel values from the left edge."""
    fixed, col, row = PLANE_AXES[plane]
    voxel = {axes[j]: j for j in range(3)}  # RAS axis -> voxel axis
    jf, jc, jr = voxel[fixed], voxel[col], voxel[row]
    stride = (1, n[0], n[0] * n[1])
    middle = n[jf] // 2  # the middle in RAS order, as inspect_images.py takes it
    base = (n[jf] - 1 - middle if flips[jf] else middle) * stride[jf]
    span = (n[jc] - 1) * stride[jc] + 1
    rows = []
    for r in range(n[jr] - 1, -1, -1):  # the top row is the highest RAS position on the row axis
        start = base + (n[jr] - 1 - r if flips[jr] else r) * stride[jr]
        line = values[start:start + span:stride[jc]]
        rows.append(line[::-1] if flips[jc] else line)
    return rows


def to_bytes(line, lo, hi, floating):
    k = 255.0 / (hi - lo)
    if floating:
        return bytes(0 if v != v else 0 if v <= lo else 255 if v >= hi else int((v - lo) * k) for v in line)
    return bytes(0 if v <= lo else 255 if v >= hi else int((v - lo) * k) for v in line)


def png(rows, width):
    """PNG bytes of an 8-bit grey image given as rows of bytes."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    head = struct.pack(">IIBBBBB", width, len(rows), 8, 0, 0, 0, 0)
    raw = b"".join(b"\0" + r for r in rows)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")


def _slices(inflater):
    if inflater.error:
        raise ValueError(inflater.error)
    header = inflater.header
    if header is None or len(inflater.out) < inflater.need:
        raise ValueError("truncated NIfTI file")
    fields = header["fields"]
    datatype = fields["datatype"][0]
    if datatype in NOT_SHOWN:
        return {"error": NOT_SHOWN[datatype] + ": not shown"}
    if datatype not in TYPES:
        return {"error": f"data type {datatype}: not shown"}
    kind, size = TYPES[datatype]
    if header["bitpix"] != 8 * size:
        raise ValueError("bit depth does not match the data type")
    dims = header["dims"]
    n = spatial_dims(header)
    volumes = 1
    for d in dims[4:dims[0] + 1]:
        volumes *= int(d)
    values = array.array(_typecode(kind, size))
    start = header["vox_offset"]
    values.frombytes(bytes(inflater.out[start:start + n[0] * n[1] * n[2] * size]))
    if (header["endian"] == "<") != (sys.byteorder == "little"):
        values.byteswap()
    slope = fields["scl_slope"][0]
    invert = math.isfinite(slope) and slope < 0  # the window is on stored values; a negative slope flips it
    axes, flips = orientation(affine(fields))
    zooms = [abs(z) if math.isfinite(z) and z else 1.0 for z in fields["pixdim"][1:4]]
    ras_n, ras_mm = [1, 1, 1], [1.0, 1.0, 1.0]
    for j in range(3):
        ras_n[axes[j]], ras_mm[axes[j]] = n[j], zooms[j]
    floating = kind == "f"
    lo, hi = window(values, floating)
    images, mm = {}, {}
    for plane in PLANES:
        _, col, row = PLANE_AXES[plane]
        lines = [to_bytes(line, lo, hi, floating) for line in plane_rows(values, n, axes, flips, plane)]
        if invert:
            lines = [line.translate(INVERT) for line in lines]
        images[plane] = png(lines, ras_n[col])
        mm[plane] = (max(ras_n[col] * ras_mm[col], 0.1), max(ras_n[row] * ras_mm[row], 0.1))
    return {"images": images, "mm": mm, "note": f"volume 1 of {volumes}" if volumes > 1 else ""}

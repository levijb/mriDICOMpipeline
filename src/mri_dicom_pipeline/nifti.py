"""NIfTI validation and gzip, and JSON sidecar filtering."""

from __future__ import annotations

import gzip
import hashlib
import json
import math
from pathlib import Path
import struct
import zlib


# Private conversion and selection sidecars keep these scanner names for scan identification.
# Keep them separate from the technical allowlist used by export.
DESCRIPTION_FIELDS = ("SeriesDescription", "ProtocolName", "StudyDescription", "ProcedureStepDescription")
TECH_FIELDS = {"Modality", "Manufacturer", "ManufacturersModelName", "MagneticFieldStrength",
    "SeriesNumber", "EchoNumber", "EchoTime", "RepetitionTime", "InversionTime", "FlipAngle",
    "ImageType", "ImageOrientationPatientDICOM", "PixelSpacing", "SliceThickness",
    "SpacingBetweenSlices", "MRAcquisitionType", "ScanningSequence", "SequenceVariant",
    "PhaseEncodingDirection", "TotalReadoutTime", "EffectiveEchoSpacing", "DiffusionBValue",
    "ConversionSoftware", "ConversionSoftwareVersion"}


# The header's geometry and scaling fields: name -> ((NIfTI-1 offset, format), (NIfTI-2 offset, format)).
# Selection compares them to confirm that two duplicate copies hold the same image (image_signature).
# Free text (descrip, aux_file, intent_name, db_name), extensions and vox_offset may differ between copies.
GEOMETRY_FIELDS = {
    "sizeof_hdr": ((0, "i"), (0, "i")), "datatype": ((70, "h"), (12, "h")), "bitpix": ((72, "h"), (14, "h")),
    "dim": ((40, "8h"), (16, "8q")), "pixdim": ((76, "8f"), (104, "8d")),
    "scl_slope": ((112, "f"), (176, "d")), "scl_inter": ((116, "f"), (184, "d")),
    "qform_code": ((252, "h"), (344, "i")), "sform_code": ((254, "h"), (348, "i")),
    "quatern_bcd": ((256, "3f"), (352, "3d")), "qoffset_xyz": ((268, "3f"), (376, "3d")),
    "srow_x": ((280, "4f"), (400, "4d")), "srow_y": ((296, "4f"), (432, "4d")), "srow_z": ((312, "4f"), (464, "4d")),
    "xyzt_units": ((123, "B"), (500, "i")),
}
# scl_slope and scl_inter match within this relative tolerance; every other field must be equal. Philips
# exports can save the rescale slope of two copies of one series with different precision: in 46 true copies
# on real data (2026-12-03) the voxel bytes were identical and the slopes differed by at most 7e-7 relative,
# a few float32 steps.
SCALING_REL_TOL = 1e-5
SCALING_FIELDS = ("scl_slope", "scl_inter")


def read_header(src):
    """The header of a single-file NIfTI-1 or NIfTI-2 image, read from the start of a binary stream (Q10).

    Returns {"bytes", "size", "endian", "dims", "bitpix", "vox_offset", "fields"} with the GEOMETRY_FIELDS
    decoded in the file's byte order; the stream is left just after the header. Raises ValueError for a
    truncated header, another format, or invalid dimensions, bit depth or voxel offset.
    """
    first = src.read(4)
    if len(first) != 4:
        raise ValueError("Truncated NIfTI header")
    endian = "<" if struct.unpack("<i", first)[0] in (348, 540) else ">"
    size = struct.unpack(endian + "i", first)[0]
    if size not in (348, 540):
        raise ValueError("Invalid NIfTI header size")
    header = first + src.read(size - 4)
    if len(header) != size:
        raise ValueError("Truncated NIfTI header")
    if size == 348:
        if header[344:348] != b"n+1\0":
            raise ValueError("Expected single-file NIfTI-1")
        dims = struct.unpack_from(endian + "8h", header, 40)
        bitpix = struct.unpack_from(endian + "h", header, 72)[0]
        raw_offset = struct.unpack_from(endian + "f", header, 108)[0]
        if not math.isfinite(raw_offset) or raw_offset != int(raw_offset):
            raise ValueError("Invalid NIfTI voxel offset")
        offset = int(raw_offset)
    else:
        if header[4:12] != b"n+2\0\r\n\x1a\n":
            raise ValueError("Expected single-file NIfTI-2")
        dims = struct.unpack_from(endian + "8q", header, 16)
        bitpix = struct.unpack_from(endian + "h", header, 14)[0]
        offset = struct.unpack_from(endian + "q", header, 168)[0]
    if not 1 <= dims[0] <= 7 or any(d <= 0 for d in dims[1:dims[0]+1]) or bitpix <= 0:
        raise ValueError("Invalid NIfTI dimensions/bit depth")
    if not size + 4 <= offset <= 16 * 1024 * 1024:
        raise ValueError("Invalid or unusually large NIfTI extension area")
    layout = 0 if size == 348 else 1
    fields = {name: struct.unpack_from(endian + spec[layout][1], header, spec[layout][0])
              for name, spec in GEOMETRY_FIELDS.items()}
    return {"bytes": header, "size": size, "endian": endian, "dims": dims, "bitpix": bitpix, "vox_offset": offset,
            "fields": fields}


def _signature_fields(header):
    return {name: tuple("nan" if isinstance(x, float) and math.isnan(x) else x for x in values)
            for name, values in header["fields"].items()}


def image_signature(path):
    """(header fields, voxel digest) of a gzipped single-file NIfTI-1 or NIfTI-2 image (see same_image).

    The fields are the GEOMETRY_FIELDS as decoded values, NaN given as "nan"; the digest is the sha256 of
    every byte from vox_offset to the end of the file, hashed as stored. Raises OSError, EOFError or
    ValueError when the file cannot be read as such an image.
    """
    try:
        with gzip.open(path, "rb") as f:
            header = read_header(f)
            skip = header["vox_offset"] - header["size"]
            while skip:
                block = f.read(min(skip, 1024 * 1024))
                if not block:
                    raise ValueError("Truncated NIfTI extension area")
                skip -= len(block)
            digest = hashlib.sha256()
            for block in iter(lambda: f.read(1024 * 1024), b""):
                digest.update(block)
    except (zlib.error, struct.error) as e:
        raise ValueError(f"Unreadable NIfTI data ({type(e).__name__})") from None
    return _signature_fields(header), digest.hexdigest()


def same_image(first, second):
    """True when two image_signature results describe the same image.

    The voxel digests and every GEOMETRY_FIELD must be equal, except scl_slope and scl_inter, which match
    within SCALING_REL_TOL; NaN matches only NaN. Header free text, extensions and the gzip stream may differ.
    """
    return first[1] == second[1] and same_geometry(first, second)


def same_geometry(first, second):
    """same_image without the voxels: every GEOMETRY_FIELD of two image_signature results (the geometry, the data
    type and the scaling) matches. A defaced copy (export, 0.18.0) keeps its source's geometry, not its voxels."""
    (fields_a, _), (fields_b, _) = first, second
    if fields_a.keys() != fields_b.keys():
        return False
    for name, values in fields_a.items():
        other = fields_b[name]
        if name not in SCALING_FIELDS:
            if values != other:
                return False
        elif len(values) != len(other) or not all(
                x == y == "nan" or ("nan" not in (x, y) and math.isclose(x, y, rel_tol=SCALING_REL_TOL))
                for x, y in zip(values, other)):
            return False
    return True


def validate_and_gzip(source, destination):
    """Check a NIfTI file's structure, then gzip it with every byte unchanged (Q10).

    The header, the extension area and the voxel data are written exactly as
    the converter wrote them, so the output decompresses to the converter's
    bytes. Header text therefore reaches the output (a documented privacy
    channel). Gzip settings (no file name, mtime 0, level 6) keep the output
    repeatable. The destination is deleted on any failure.
    """
    destination = Path(destination)
    try:
        opener = gzip.open if str(source).endswith(".gz") else open
        with opener(source, "rb") as src:
            parsed = read_header(src)
            header, size, offset = parsed["bytes"], parsed["size"], parsed["vox_offset"]
            dims, bitpix = parsed["dims"], parsed["bitpix"]
            extensions = src.read(offset - size)
            if len(extensions) != offset - size:
                raise ValueError("Truncated NIfTI extension area")
            required = (math.prod(dims[1:dims[0]+1]) * bitpix + 7) // 8
            count = 0
            with destination.open("wb") as raw_out:
                with gzip.GzipFile(filename="", fileobj=raw_out, mode="wb", mtime=0, compresslevel=6) as out:
                    out.write(header)
                    out.write(extensions)
                    for block in iter(lambda: src.read(1024 * 1024), b""):
                        count += len(block)
                        out.write(block)
            if count < required:
                raise ValueError("Truncated NIfTI pixel data")
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


# The header's text: (start, end) byte ranges by header size. NIfTI-1: data_type, db_name, descrip, aux_file and
# intent_name; NIfTI-2: descrip, aux_file, intent_name and unused_str. dcm2niix writes TE=...;Time=... (the time of
# day) into descrip. export (0.18.0) zeroes them all (clean_header), and its leak check reads them back.
TEXT_FIELDS = {348: ((4, 14), (14, 32), (148, 228), (228, 252), (328, 344)),
               540: ((240, 320), (320, 344), (508, 524), (525, 540))}


def clean_header(header):
    """A read_header result as bytes to write before the voxel data: every text field zeroed, no extension (the
    4-byte extension flag 0) and vox_offset the header size plus 4. Every other byte is unchanged, so the geometry,
    the data type and the scaling are too."""
    data = bytearray(header["bytes"])
    for start, end in TEXT_FIELDS[header["size"]]:
        data[start:end] = bytes(end - start)
    if header["size"] == 348:
        struct.pack_into(header["endian"] + "f", data, 108, 352.0)
    else:
        struct.pack_into(header["endian"] + "q", data, 168, 544)
    return bytes(data) + bytes(4)


class _Reading:
    """A binary file read through, hashed on the way."""
    def __init__(self, raw):
        self.raw, self.digest = raw, hashlib.sha256()

    def read(self, size=-1):
        data = self.raw.read(size)
        self.digest.update(data)
        return data


class _Writing:
    """A binary file written through, hashed and counted on the way."""
    def __init__(self, raw):
        self.raw, self.digest, self.size = raw, hashlib.sha256(), 0

    def write(self, data):
        self.digest.update(data)
        self.size += len(data)
        return self.raw.write(data)

    def flush(self):
        self.raw.flush()


class SourceChanged(ValueError):
    """A file no longer matches the SHA-256 its inventory records."""


def volume_layout(header):
    """(bytes per 3D volume, number of volumes) of a read_header result: the volumes are every index of dims 4 to 7,
    in file order; a 2D or 3D image is one volume."""
    dims = header["dims"]
    spatial = math.prod(int(d) if i < dims[0] else 1 for i, d in enumerate(dims[1:4]))
    count = math.prod(int(d) for d in dims[4:dims[0] + 1]) if dims[0] > 3 else 1
    return (spatial * header["bitpix"] + 7) // 8, count


def _skip_extensions(src, header):
    skip = header["vox_offset"] - header["size"]
    while skip:
        block = src.read(min(skip, 1024 * 1024))
        if not block:
            raise ValueError("Truncated NIfTI extension area")
        skip -= len(block)


def _read_exactly(src, size):
    data = src.read(size)
    if len(data) != size:
        raise ValueError("Truncated NIfTI pixel data")
    return data


def voxel_blocks(path):
    """A gzipped single-file NIfTI image read volume by volume, never whole in memory: yields read_header's result,
    then each volume's stored bytes (volume_layout), then the bytes after the last volume (b"" when none). Raises
    ValueError for a file that can't be read as such an image."""
    try:
        with gzip.open(path, "rb") as src:
            header = read_header(src)
            _skip_extensions(src, header)
            yield header
            size, count = volume_layout(header)
            for _ in range(count):
                yield _read_exactly(src, size)
            yield src.read()
    except (zlib.error, struct.error, EOFError, gzip.BadGzipFile) as e:
        raise ValueError(f"Unreadable NIfTI data ({type(e).__name__})") from None


def write_clean(source, destination, sha256=None, volume=None):
    """Copy a gzipped single-file NIfTI image with clean_header's header (export, 0.18.0).

    The voxel data are copied byte for byte; the header's text and extensions are not, nor is any byte after the voxel
    data the header declares (0.25.0). With volume (defacing), each 3D volume's stored bytes (volume_layout) pass
    through volume(data), which returns as many bytes. The gzip stream has no file name, an mtime of 0 and level 6,
    as validate_and_gzip writes. The source is hashed as it is read: when sha256 is given and differs, SourceChanged
    is raised. Returns {"size", "sha256"} of the written file and "signature", the source's image_signature (of the
    declared voxel data), computed on the way, for same_image (or, defaced, same_geometry) against the copy. The
    destination is deleted on any failure.
    """
    destination = Path(destination)
    try:
        with open(source, "rb") as raw:
            reading = _Reading(raw)
            try:
                with gzip.GzipFile(fileobj=reading, mode="rb") as src:
                    header = read_header(src)
                    _skip_extensions(src, header)
                    dims = header["dims"]
                    required = (math.prod(dims[1:dims[0] + 1]) * header["bitpix"] + 7) // 8
                    voxels, count = hashlib.sha256(), 0
                    with destination.open("wb") as raw_out:
                        writing = _Writing(raw_out)
                        with gzip.GzipFile(filename="", fileobj=writing, mode="wb", mtime=0, compresslevel=6) as out:
                            out.write(clean_header(header))
                            if volume is not None:
                                size, n = volume_layout(header)
                                for _ in range(n):
                                    data = _read_exactly(src, size)
                                    voxels.update(data)
                                    count += len(data)
                                    changed = volume(data)
                                    if len(changed) != size:
                                        raise ValueError("A defaced volume changed size")
                                    out.write(changed)
                            while count < required:
                                block = src.read(min(required - count, 1024 * 1024))
                                if not block:
                                    raise ValueError("Truncated NIfTI pixel data")
                                voxels.update(block)
                                count += len(block)
                                out.write(block)
                    while src.read(1024 * 1024):
                        pass  # to the end, so the stream's own checksum is checked
            except (zlib.error, struct.error, EOFError, gzip.BadGzipFile) as e:
                raise ValueError(f"Unreadable NIfTI data ({type(e).__name__})") from None
            while reading.read(1024 * 1024):
                pass
        if sha256 is not None and reading.digest.hexdigest() != sha256:
            raise SourceChanged("the file differs from its inventory")
        return {"size": writing.size, "sha256": writing.digest.hexdigest(),
                "signature": (_signature_fields(header), voxels.hexdigest())}
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


def check_companion(path):
    """Diffusion companions (.bval, .bvec) must contain only finite numbers."""
    values = Path(path).read_text().split()
    if not values or not all(math.isfinite(float(x)) for x in values):
        raise ValueError("Invalid diffusion companion values")


def clean_metadata(metadata):
    """Keep technical fields, never patient identifiers, dates or free text."""
    result = {}
    for key in TECH_FIELDS:
        value = metadata.get(key)
        if value is None:
            continue
        # No nested dictionaries/unknown metadata containers are propagated.
        if isinstance(value, (str, int, float, bool)) or (isinstance(value, list) and all(isinstance(x, (str, int, float, bool)) for x in value)):
            try:
                json.dumps(value, allow_nan=False)
                result[key] = value
            except ValueError:
                pass
    return result


def descriptions(metadata):
    """The nonempty scanner descriptions, with only surrounding space removed."""
    return {key: value.strip() for key in DESCRIPTION_FIELDS
            if isinstance(value := metadata.get(key), str) and value.strip()}

"""The duplicate-copy safeguard: which NIfTI files hold the same image (rules revision 4).

Files are written here with struct and gzip from the NIfTI-1 and NIfTI-2 header layouts (nifti1.h, nifti2.h),
independently of the package's field table.
"""
import gzip
import logging
import struct
from types import SimpleNamespace

import pytest

from mri_dicom_pipeline import nifti
from mri_dicom_pipeline.selection import command, identity

VOXELS = struct.pack("<8h", 1, 2, 3, 4, 5, 6, 7, 8)


def nifti_bytes(version=1, endian="<", voxels=VOXELS, dim=(3, 2, 2, 2, 1, 1, 1, 1), datatype=4, bitpix=16,
                pixdim=(1.0, 1.0, 1.0, 1.0, 0.0, 0.0, 0.0, 0.0), slope=1.0, inter=0.0, qform=1, sform=1,
                quatern=(0.0, 0.0, 0.0), qoffset=(-1.0, -2.0, -3.0),
                srow=((1.0, 0.0, 0.0, -1.0), (0.0, 1.0, 0.0, -2.0), (0.0, 0.0, 1.0, -3.0)), units=10,
                descrip=b"", aux=b"", intent=b"", db_name=b"", extension=b"", cal=(0.0, 0.0)):
    """Uncompressed single-file NIfTI bytes; ``extension`` (a multiple of 16 bytes) follows the 4-byte flag."""
    e = endian
    if version == 1:
        h = bytearray(348)
        struct.pack_into(e + "i", h, 0, 348)
        h[14:14 + len(db_name)] = db_name
        struct.pack_into(e + "8h", h, 40, *dim)
        struct.pack_into(e + "2h", h, 70, datatype, bitpix)
        struct.pack_into(e + "8f", h, 76, *pixdim)
        struct.pack_into(e + "3f", h, 112, slope, inter, 0.0)
        h[123] = units
        struct.pack_into(e + "2f", h, 124, *cal)
        h[148:148 + len(descrip)] = descrip
        h[228:228 + len(aux)] = aux
        struct.pack_into(e + "2h", h, 252, qform, sform)
        struct.pack_into(e + "6f", h, 256, *quatern, *qoffset)
        struct.pack_into(e + "12f", h, 280, *srow[0], *srow[1], *srow[2])
        h[328:328 + len(intent)] = intent
        h[344:348] = b"n+1\0"
        offset_at, offset_format = 108, "f"
    else:
        h = bytearray(540)
        struct.pack_into(e + "i", h, 0, 540)
        h[4:12] = b"n+2\0\r\n\x1a\n"
        struct.pack_into(e + "2h", h, 12, datatype, bitpix)
        struct.pack_into(e + "8q", h, 16, *dim)
        struct.pack_into(e + "8d", h, 104, *pixdim)
        struct.pack_into(e + "2d", h, 176, slope, inter)
        struct.pack_into(e + "2d", h, 192, *cal)
        h[240:240 + len(descrip)] = descrip
        h[320:320 + len(aux)] = aux
        struct.pack_into(e + "2i", h, 344, qform, sform)
        struct.pack_into(e + "6d", h, 352, *quatern, *qoffset)
        struct.pack_into(e + "12d", h, 400, *srow[0], *srow[1], *srow[2])
        struct.pack_into(e + "i", h, 500, units)
        h[508:508 + len(intent)] = intent
        offset_at, offset_format = 168, "q"
    flag = bytes([1 if extension else 0, 0, 0, 0])
    struct.pack_into(e + offset_format, h, offset_at, len(h) + 4 + len(extension))
    return bytes(h) + flag + extension + voxels


def write(path, compresslevel=6, mtime=0, **header):
    with open(path, "wb") as raw, gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=mtime,
                                                compresslevel=compresslevel) as out:
        out.write(nifti_bytes(**header))
    return path


def same(tmp_path, first, second):
    """True when the two files written with these header settings hold the same image."""
    a = write(tmp_path / "a.nii.gz", **first)
    b = write(tmp_path / "b.nii.gz", **second)
    return nifti.same_image(nifti.image_signature(a), nifti.image_signature(b))


def f32(value, steps=0):
    """value as a float32, moved the given number of float32 steps (units in the last place)."""
    bits = struct.unpack("<i", struct.pack("<f", value))[0]
    return struct.unpack("<f", struct.pack("<i", bits + steps))[0]


BE_VOXELS = struct.pack(">8h", 1, 2, 3, 4, 5, 6, 7, 8)
SLOPE = 1.2345679  # a rescale slope as Philips writes one, not a round number


@pytest.mark.parametrize("first, second", [
    ({}, {}),
    ({}, {"descrip": b"TE=2.4;Time=100500.000"}),
    ({}, {"aux": b"copy", "intent": b"S1003", "db_name": b"archive"}),
    ({}, {"extension": b"\x10\x00\x00\x00\x06\x00\x00\x00" + b"<copy/>\0"}),  # a header extension: vox_offset 368
    ({"cal": (0.0, 0.0)}, {"cal": (0.0, 4000.0)}),  # not a geometry or scaling field
    ({"compresslevel": 1}, {"compresslevel": 9, "mtime": 12345}),  # other gzip bytes
    ({"slope": float("nan")}, {"slope": float("nan")}),
    ({"slope": f32(SLOPE)}, {"slope": f32(SLOPE, 4)}),  # saved with other precision: about 4e-7 relative
    ({"slope": f32(SLOPE)}, {"slope": f32(SLOPE, -6)}),
    ({"inter": f32(-1024.25)}, {"inter": f32(-1024.25, 3)}),
    ({"version": 2, "slope": SLOPE}, {"version": 2, "slope": SLOPE * (1 + 7e-7)}),  # the largest gap seen
    ({"version": 2}, {"version": 2, "descrip": b"copy"}),
    ({"endian": ">", "voxels": BE_VOXELS}, {"endian": ">", "voxels": BE_VOXELS, "descrip": b"copy"}),
    ({"version": 2, "endian": ">", "voxels": BE_VOXELS}, {"version": 2, "endian": ">", "voxels": BE_VOXELS,
                                                          "aux": b"copy"}),
], ids=["identical", "descrip", "aux-intent-db_name", "extension", "cal_max", "gzip-bytes", "nan-slope",
        "scl_slope-4-float32-steps", "scl_slope-6-float32-steps", "scl_inter-3-float32-steps",
        "nifti2-scl_slope-7e-7", "nifti2-descrip", "big-endian-descrip", "nifti2-big-endian-aux"])
def test_copies_with_the_same_voxels_and_geometry_match(tmp_path, first, second):
    assert same(tmp_path, first, second)


@pytest.mark.parametrize("first, second", [
    ({"slope": SLOPE}, {"slope": SLOPE * (1 + 1e-3)}),  # 100 times the tolerance
    ({"slope": 0.0}, {"slope": 1.0}),  # both mean "no scaling", but the field differs
    ({"slope": float("nan")}, {"slope": 1.0}),
    ({}, {"inter": -1024.0}),
    ({"inter": -1024.0}, {"inter": -1024.0 * (1 + 1e-3)}),
    ({}, {"voxels": VOXELS[:-1] + b"\x09"}),
    ({}, {"srow": ((1.0, 0.0, 0.0, -1.5), (0.0, 1.0, 0.0, -2.0), (0.0, 0.0, 1.0, -3.0))}),
    ({}, {"qoffset": (-1.0, -2.0, -3.5)}),
    ({}, {"quatern": (0.0, 0.0, 1.0)}),
    ({}, {"pixdim": (-1.0, 1.0, 1.0, 1.0, 0.0, 0.0, 0.0, 0.0)}),  # qfac
    ({}, {"pixdim": (1.0, 1.0, 1.0, 1.2, 0.0, 0.0, 0.0, 0.0)}),
    ({}, {"dim": (3, 2, 4, 1, 1, 1, 1, 1)}),
    ({}, {"sform": 2}),
    ({}, {"units": 2}),
    ({}, {"datatype": 512, "bitpix": 16}),
    ({"version": 2}, {"version": 2, "slope": 2.0}),
    ({"version": 2}, {"version": 2, "voxels": VOXELS[:-1] + b"\x09"}),
    ({"endian": ">", "voxels": BE_VOXELS}, {"endian": ">", "voxels": BE_VOXELS, "inter": 1.0}),
    ({"endian": ">", "voxels": BE_VOXELS}, {"endian": ">", "voxels": BE_VOXELS[:-1] + b"\x09"}),
    ({}, {"endian": ">", "voxels": BE_VOXELS}),  # the same values byte-swapped: the stored voxels differ
    ({}, {"version": 2}),  # NIfTI-1 against NIfTI-2
], ids=["scl_slope-1e-3", "scl_slope-0-1", "scl_slope-nan-number", "scl_inter-0-1024", "scl_inter-1e-3", "voxel",
        "srow", "qoffset", "quatern", "qfac", "pixdim", "dim", "sform_code", "xyzt_units", "datatype", "nifti2-scl_slope", "nifti2-voxel", "big-endian-scl_inter",
        "big-endian-voxel", "byte-swapped", "nifti1-nifti2"])
def test_copies_that_differ_in_voxels_geometry_or_scaling_do_not_match(tmp_path, first, second):
    assert not same(tmp_path, first, second)


def unreadable(path, kind):
    good = gzip.compress(nifti_bytes(), mtime=0)
    if kind == "not-gzip":
        path.write_bytes(nifti_bytes())
    elif kind == "truncated-gzip":
        path.write_bytes(good[:-12])
    elif kind == "corrupt-gzip":
        path.write_bytes(good[:20] + bytes(len(good) - 28) + good[-8:])
    elif kind == "not-nifti":
        path.write_bytes(gzip.compress(b"\0" * 400, mtime=0))
    elif kind == "truncated-extension":  # vox_offset 368, but the file ends 16 bytes earlier
        path.write_bytes(gzip.compress(nifti_bytes(extension=bytes(16))[:352], mtime=0))
    return path


KINDS = ["missing", "not-gzip", "truncated-gzip", "corrupt-gzip", "not-nifti", "truncated-extension"]


@pytest.mark.parametrize("kind", KINDS)
def test_an_unreadable_file_raises_a_read_error(tmp_path, kind):
    path = unreadable(tmp_path / "x.nii.gz", kind)
    with pytest.raises((OSError, EOFError, ValueError)):
        nifti.image_signature(path)


def volume(relpath):
    v = identity.Volume(relpath=relpath, sha256="0" * 64, folder="T1", token="t", companions=[], sidecar={},
                        dims=[3, 2, 2, 2], gradients=None, series=None)
    v.vid = identity.short_hash(relpath)
    return v


@pytest.mark.parametrize("kind", KINDS)
def test_select_comparer_treats_an_unreadable_file_as_no_match_and_logs_it(tmp_path, caplog, kind):
    root = tmp_path / "Niftis"
    root.mkdir()
    write(root / "a.nii.gz")
    unreadable(root / "b.nii.gz", kind)
    cost = {"pairs": 0, "files": 0, "seconds": 0.0}
    logger = logging.getLogger("test_image_compare")
    same_image = command.image_comparer(SimpleNamespace(niftis=root), logger, "S001/20260725", cost)
    a, b = volume("a.nii.gz"), volume("b.nii.gz")
    with caplog.at_level(logging.WARNING, logger="test_image_compare"):
        assert same_image(a, b) is False
        assert same_image(b, a) is False
    [record] = caplog.records  # each file is read once per visit
    assert b.vid in record.getMessage() and "S001/20260725" in record.getMessage()
    assert str(tmp_path) not in record.getMessage() and "b.nii.gz" not in record.getMessage()
    assert (cost["pairs"], cost["files"]) == (2, 2)


def test_select_comparer_reads_each_file_once_per_visit(tmp_path):
    root = tmp_path / "Niftis"
    root.mkdir()
    write(root / "a.nii.gz")
    write(root / "b.nii.gz", descrip=b"copy")
    write(root / "c.nii.gz", voxels=VOXELS[::-1])
    cost = {"pairs": 0, "files": 0, "seconds": 0.0}
    same_image = command.image_comparer(SimpleNamespace(niftis=root), logging.getLogger("t"), "k", cost)
    a, b, c = volume("a.nii.gz"), volume("b.nii.gz"), volume("c.nii.gz")
    assert same_image(a, b) and not same_image(a, c)
    assert (cost["pairs"], cost["files"]) == (2, 3)
    fresh = command.image_comparer(SimpleNamespace(niftis=root), logging.getLogger("t"), "k", cost)
    assert fresh(a, b) and cost["files"] == 5  # a new visit reads again: nothing is kept between visits


def test_validation_still_accepts_both_formats_and_refuses_a_bad_header(tmp_path):
    for version in (1, 2):
        source = tmp_path / f"v{version}.nii"
        source.write_bytes(nifti_bytes(version=version, descrip=b"kept"))
        nifti.validate_and_gzip(source, tmp_path / f"v{version}.nii.gz")
        assert gzip.decompress((tmp_path / f"v{version}.nii.gz").read_bytes()) == source.read_bytes()
    bad = tmp_path / "bad.nii"
    bad.write_bytes(nifti_bytes()[:200])
    with pytest.raises(ValueError, match="Truncated NIfTI header"):
        nifti.validate_and_gzip(bad, tmp_path / "bad.nii.gz")
    assert not (tmp_path / "bad.nii.gz").exists()

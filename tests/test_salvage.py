"""Recover StudyDate from synthetic ZIP members without modifying the archive."""

import io
import random
import zipfile

import pydicom
from pydicom.dataset import Dataset
import pytest

from mri_dicom_pipeline.salvage import exam_dates


class NonSeekable(io.BytesIO):
    def seek(self, *args):
        raise io.UnsupportedOperation("stream cannot seek")


def dicom(day, payload=b""):
    ds = Dataset()
    ds.StudyDate = day
    if payload:
        ds.add_new((0x0011, 0x1001), "OB", payload)
    body = io.BytesIO()
    pydicom.dcmwrite(body, ds, implicit_vr=True, little_endian=True)
    return body.getvalue()


def archive(members, method=zipfile.ZIP_DEFLATED, streamed=False):
    stream = NonSeekable() if streamed else io.BytesIO()
    with zipfile.ZipFile(stream, "w", method) as output:
        for i, member in enumerate(members):
            output.writestr(f"image-{i}", member)
    return stream.getvalue()


def check_read(tmp_path, data, expected):
    path = tmp_path / "exam.zip"
    path.write_bytes(data)
    before = path.stat().st_mtime_ns
    assert exam_dates(path) == expected
    assert path.read_bytes() == data and path.stat().st_mtime_ns == before
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("streamed", [False, True], ids=["deflated", "with-descriptors"])
def test_dates_from_zip_cut_at_sixty_percent(tmp_path, streamed):
    member = dicom("20310409", random.Random(31).randbytes(4096))
    data = archive([member] * 5, streamed=streamed)
    assert bool(data[6] & 8) == streamed
    check_read(tmp_path, data[:len(data) * 3 // 5], ({"20310409"}, 3, ""))


@pytest.mark.parametrize("case, reason", [
    ("truncated", "damaged before the first complete DICOM file"),
    ("empty", "empty file"),
    ("html", "a web page, not a ZIP"),
    ("text", "not a ZIP"),
    ("encrypted", "encrypted"),
    ("stored-descriptor", "damaged before the first complete DICOM file"),
])
def test_why_no_date_was_recovered(tmp_path, case, reason):
    member = dicom("20310409", random.Random(31).randbytes(4096))
    data = archive([member])
    cases = {
        "truncated": data[:len(data) // 2],
        "empty": b"",
        "html": b"\n\t        <html>Download error</html>",
        "text": b"some bytes unrelated to ZIPs",
        "encrypted": data[:6] + bytes([data[6] | 1]) + data[7:],
        "stored-descriptor": archive([member], method=zipfile.ZIP_STORED, streamed=True),
    }
    check_read(tmp_path, cases[case], (set(), 0, reason))


@pytest.mark.parametrize("method", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED], ids=["stored", "deflated"])
def test_two_dates_in_an_intact_zip_with_a_non_dicom_member(tmp_path, method):
    data = archive([b"a text file", dicom("20310409"), dicom("20310411"), dicom("20310409")], method=method)
    check_read(tmp_path, data, ({"20310409", "20310411"}, 3, ""))


def test_deflate_reads_a_member_across_chunks(tmp_path):
    payload = random.Random(4).randbytes((1 << 20) + 16)
    data = archive([dicom("20310409", payload), dicom("20310411", b"x" * len(payload))], streamed=True)
    check_read(tmp_path, data, ({"20310409", "20310411"}, 2, ""))


def test_deflate_drains_buffered_output_at_the_end_of_the_file(tmp_path):
    data = archive([dicom("20310409", b"x" * (1 << 20))])
    cut = data.index(b"PK\x01\x02")
    check_read(tmp_path, data[:cut], ({"20310409"}, 1, ""))


def test_stops_after_ten_dated_files(tmp_path):
    data = archive([b"abc", *[dicom("20310409")] * 10, dicom("20310411")])
    check_read(tmp_path, data, ({"20310409"}, 10, ""))


def test_stops_after_three_hundred_members(tmp_path):
    data = archive([*[b"abc"] * 299, dicom("20310409"), dicom("20310411")])
    check_read(tmp_path, data, ({"20310409"}, 1, ""))

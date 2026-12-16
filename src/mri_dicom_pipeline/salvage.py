"""Read exam dates from complete members at the start of a damaged ZIP."""

from datetime import date
import io
import logging
from pathlib import Path
import re
import struct
from threading import get_ident
import warnings
from zipfile import ZIP_DEFLATED, ZIP_STORED
import zlib


_LOCAL_HEADER = b"PK\x03\x04"
_HEADER = struct.Struct("<4sHHHHHIIIHH")
_CHUNK_SIZE = 1 << 20
_MAX_MEMBERS = 300
_MAX_DICOM_FILES = 10
_DAMAGED = "damaged before the first complete DICOM file"


def _inflate(stream, body):
    """Copy one raw deflate stream, leaving the input just after its compressed bytes."""
    decoder = zlib.decompressobj(-15)
    while chunk := stream.read(_CHUNK_SIZE):
        while True:
            block = decoder.decompress(chunk, _CHUNK_SIZE)
            body.write(block)
            if decoder.eof:
                stream.seek(-len(decoder.unused_data), io.SEEK_CUR)
                return True
            chunk = decoder.unconsumed_tail
            if not chunk and len(block) < _CHUNK_SIZE:
                break
            # After a full output block, the decoder may still have bytes buffered with no input left.
    return False


def _copy_stored(stream, body, size):
    while size:
        chunk = stream.read(min(size, _CHUNK_SIZE))
        if not chunk:
            return False
        body.write(chunk)
        size -= len(chunk)
    return True


def _study_date(body, dcmread):
    body.seek(0)
    try:
        ds = dcmread(body, stop_before_pixels=True, force=True, specific_tags=["StudyDate"])
        value = str(ds.get("StudyDate", "") or "").strip()
        if re.fullmatch(r"[0-9]{8}", value):
            date.fromisoformat(value)
            return value
    except Exception:
        pass  # A complete ZIP member can still contain an unreadable DICOM header or an invalid date.
    return None


def _read_dates(stream, dcmread):
    dates, count = set(), 0
    reason = _DAMAGED
    for _ in range(_MAX_MEMBERS):
        header = stream.read(_HEADER.size)
        if len(header) < _HEADER.size or not header.startswith(_LOCAL_HEADER):
            break
        _, _, flags, method, _, _, _, size, _, name_len, extra_len = _HEADER.unpack(header)
        if flags & 1:
            reason = "encrypted"
            break
        stream.seek(name_len + extra_len, io.SEEK_CUR)
        with io.BytesIO() as body:
            if method == ZIP_DEFLATED:
                try:
                    complete = _inflate(stream, body)
                except zlib.error:
                    break
            elif method == ZIP_STORED and not flags & 8 and size != 0xFFFFFFFF:
                complete = _copy_stored(stream, body, size)
            else:
                break
            if not complete:
                break
            study_date = _study_date(body, dcmread)
        if study_date:
            dates.add(study_date)
            count += 1
            if count == _MAX_DICOM_FILES:
                break
        # A streamed member may have a data descriptor between it and the next local header.
        position = stream.tell()
        offset = stream.read(64).find(_LOCAL_HEADER)
        if offset < 0:
            break
        stream.seek(position + offset)
    return dates, count, "" if dates else reason


def exam_dates(path):
    """Return (StudyDates, number of DICOM files with dates, reason if none). I/O errors propagate."""
    with Path(path).open("rb") as stream:
        start = stream.read(len(_LOCAL_HEADER))
        if not start:
            return set(), 0, "empty file"
        if start != _LOCAL_HEADER:
            while start and not start.strip():
                start = stream.read(_CHUNK_SIZE)
            reason = "a web page, not a ZIP" if start.lstrip().startswith(b"<") else "not a ZIP"
            return set(), 0, reason

        from pydicom import dcmread

        # Parser diagnostics for damaged headers can contain values from the exam.
        logger = logging.getLogger("pydicom")
        reader_thread = get_ident()

        def other_threads(_record):
            return get_ident() != reader_thread

        logger.addFilter(other_threads)
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                stream.seek(0)
                return _read_dates(stream, dcmread)
        finally:
            logger.removeFilter(other_threads)

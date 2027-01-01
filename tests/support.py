"""Shared synthetic-data helpers for the test suite. Never reads research archives."""
import csv
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import zipfile
import zlib

import pydicom
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.encaps import encapsulate
from pydicom.uid import ExplicitVRLittleEndian, JPEGBaseline8Bit, MRImageStorage, RLELossless, generate_uid

from mri_dicom_pipeline import roster, runner


CSA_NON_IMAGE_STORAGE = '1.3.12.2.1107.5.9.1'

# Classes other than MR image storage that scanner exports carry: name -> (SOP class UID, Modality).
OTHER_SOP_CLASSES = {
    'secondary capture': ('1.2.840.10008.5.1.4.1.1.7', 'OT'),
    'basic text SR': ('1.2.840.10008.5.1.4.1.1.88.11', 'SR'),
    'grayscale presentation state': ('1.2.840.10008.5.1.4.1.1.11.1', 'PR'),
    'key object selection': ('1.2.840.10008.5.1.4.1.1.88.59', 'KO'),
    'raw data': ('1.2.840.10008.5.1.4.1.1.66', 'MR'),
    'MR spectroscopy': ('1.2.840.10008.5.1.4.1.1.4.2', 'MR'),
    'private (GE)': ('1.2.840.113619.4.26', 'MR'),
}


def dicom_bytes(tmp_path, value=1, study=None, series=None, description='AX Diffusion_ADC',
                series_number=3, slice_index=None, rows=2, columns=2, pixel_count=None, sop_uid=None,
                overlay=False, sop_class=MRImageStorage, fields=None):
    """One synthetic image object, MR Image Storage unless ``sop_class`` says otherwise.

    With ``slice_index`` set, the object also carries the slice geometry and
    instance number that a real converter needs to stack slices into a volume.
    ``pixel_count`` writes fewer pixels than ``rows`` x ``columns`` declare.
    ``overlay`` adds graphics overlay planes marking the first pixel: True or 1
    for one plane (group 6000), 2 for a second one (group 6002), and so on.
    ``fields`` sets further elements by DICOM keyword, after the defaults; a
    value of None removes the element.
    """
    meta = FileMetaDataset()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    meta.MediaStorageSOPClassUID = sop_class
    meta.MediaStorageSOPInstanceUID = sop_uid or generate_uid()
    ds = FileDataset(None, {}, file_meta=meta, preamble=b'\0' * 128)
    ds.SOPClassUID, ds.SOPInstanceUID = sop_class, meta.MediaStorageSOPInstanceUID
    ds.StudyInstanceUID, ds.SeriesInstanceUID = study or generate_uid(), series or generate_uid()
    ds.PatientName, ds.PatientID = 'FAKE_PRIVATE_NAME', 'FAKE_PRIVATE_ID'
    ds.StudyDate, ds.Modality, ds.SeriesNumber = '20260725', 'MR', series_number
    ds.SeriesDescription = description
    ds.Rows, ds.Columns, ds.BitsAllocated = rows, columns, 16
    ds.BitsStored, ds.HighBit, ds.SamplesPerPixel, ds.PixelRepresentation = 16, 15, 1, 0
    ds.PhotometricInterpretation = 'MONOCHROME2'
    if slice_index is not None:
        ds.InstanceNumber = slice_index + 1
        ds.ImagePositionPatient = [0.0, 0.0, float(slice_index)]
        ds.ImageOrientationPatient = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0]
        ds.PixelSpacing = [1.0, 1.0]
        ds.SliceThickness = 1.0
    for plane in range(int(overlay)):
        bits = bytearray((rows * columns + 15) // 16 * 2)  # one bit per pixel, padded to a word
        bits[0] = 1
        for element, vr, data in ((0x0010, 'US', rows), (0x0011, 'US', columns), (0x0040, 'CS', 'G'),
                                  (0x0050, 'SS', [1, 1]), (0x0100, 'US', 1), (0x0102, 'US', 0),
                                  (0x3000, 'OW', bytes(bits))):
            ds.add_new((0x6000 + 2 * plane, element), vr, data)
    for keyword, field_value in (fields or {}).items():
        if field_value is None:
            if keyword in ds:
                delattr(ds, keyword)
        else:
            setattr(ds, keyword, field_value)
    count = rows * columns if pixel_count is None else pixel_count
    ds.PixelData = struct.pack(f'<{count}H', *([value]*count))
    p = tmp_path / (generate_uid() + '.dcm')
    ds.save_as(p, enforce_file_format=True)
    return p.read_bytes()


def mr_series(tmp_path, slices=3, study=None, positions=None, fields=None, **kwargs):
    """A stackable synthetic MR series in one study: (SeriesInstanceUID, list of object bytes).

    Pass the same ``study`` to series that share a ZIP, or preparation holds
    the ZIP as a multi-study export (Q20). ``positions`` gives each slice's
    position along the slice axis (default 0, 1, 2, ...), for uneven spacing.
    """
    series, study = generate_uid(), study or generate_uid()
    positions = range(slices) if positions is None else positions
    return series, [dicom_bytes(tmp_path, value=i + 1, study=study, series=series, slice_index=i,
                                fields=dict(fields or {}, ImagePositionPatient=[0.0, 0.0, float(z)]), **kwargs)
                    for i, z in enumerate(positions)]


UNCONVERTIBLE_SYNTAXES = {
    # dcm2niix refuses 16-bit JPEG Baseline before decoding anything.
    'jpeg-baseline-16bit': JPEGBaseline8Bit,
    # The pixel data is not valid RLE, so decoding fails.
    'undecodable-rle': RLELossless,
}


def unconvertible_series(tmp_path, kind, slices=3, study=None, **kwargs):
    """A series that preparation accepts but dcm2niix cannot convert.

    The objects declare a compressed transfer syntax and carry pixel data that
    the syntax cannot decode. Preparation skips its size check for compressed
    syntaxes, so the series reaches the converter.
    """
    series, objects = mr_series(tmp_path, slices=slices, study=study, **kwargs)
    result = []
    for data in objects:
        path = tmp_path / (generate_uid() + '.dcm')
        path.write_bytes(data)
        ds = pydicom.dcmread(path)
        ds.file_meta.TransferSyntaxUID = UNCONVERTIBLE_SYNTAXES[kind]
        ds.PixelData = encapsulate([b'\xff\xd8 not decodable pixel data \xff\xd9'])
        ds['PixelData'].VR = 'OB'
        ds.save_as(path, enforce_file_format=True)
        result.append(path.read_bytes())
    return series, result


def non_image_bytes(tmp_path, sop_class, study=None, series=None, modality='MR'):
    """A synthetic object of the given SOP class in its own series, with no pixel data."""
    meta = FileMetaDataset()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    meta.MediaStorageSOPClassUID = sop_class
    meta.MediaStorageSOPInstanceUID = generate_uid()
    ds = FileDataset(None, {}, file_meta=meta, preamble=b'\0' * 128)
    ds.SOPClassUID, ds.SOPInstanceUID = sop_class, meta.MediaStorageSOPInstanceUID
    ds.StudyInstanceUID, ds.SeriesInstanceUID = study or generate_uid(), series or generate_uid()
    ds.StudyDate, ds.Modality, ds.SeriesNumber = '20260725', modality, 99
    ds.SeriesDescription = 'PhoenixZIPReport'
    p = tmp_path / (generate_uid() + '.dcm')
    ds.save_as(p, enforce_file_format=True)
    return p.read_bytes()


def csa_non_image_bytes(tmp_path, study=None, series=None):
    """A synthetic Siemens CSA Non-Image object: a SOP class and series, no pixel data."""
    return non_image_bytes(tmp_path, CSA_NON_IMAGE_STORAGE, study, series)


def other_class_objects(tmp_path, study):
    """One object of each class in OTHER_SOP_CLASSES, each in its own series of the study.

    Only the secondary capture has pixels (a screen save, with no slice geometry).
    """
    objects = []
    for name, (sop_class, modality) in OTHER_SOP_CLASSES.items():
        if name == 'secondary capture':
            objects.append(dicom_bytes(tmp_path, study=study, sop_class=sop_class, description='Screen Save',
                                       series_number=90, fields={'Modality': modality}))
        else:
            objects.append(non_image_bytes(tmp_path, sop_class, study=study, modality=modality))
    return objects


def write_nifti(path):
    """A minimal valid single-file NIfTI-1 volume (2 x 2 x 1, int16), as the fake converter writes it."""
    h = bytearray(352)
    struct.pack_into('<i', h, 0, 348)
    struct.pack_into('<8h', h, 40, 3, 2, 2, 1, 1, 1, 1, 1)
    struct.pack_into('<h', h, 70, 4)
    struct.pack_into('<h', h, 72, 16)
    struct.pack_into('<f', h, 108, 352)
    h[344:348] = b'n+1\0'
    Path(path).write_bytes(bytes(h) + struct.pack('<4h', 1, 2, 3, 4))
    return Path(path)


def archive_with_damaged_member(root, relative, name, data, compression=zipfile.ZIP_DEFLATED):
    """A ZIP in Uploads/ whose one member has its last byte changed but still carries the CRC of ``data``.

    The archive is structurally valid, so only a CRC check finds the damage.
    """
    damaged = data[:-1] + bytes([data[-1] ^ 0xFF])
    p = root / 'DicomUploads' / 'Uploads' / relative
    p.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(p, 'w', compression) as z:
        z.writestr(name, damaged)
    raw = bytearray(p.read_bytes())
    good, bad = (struct.pack('<I', zlib.crc32(content)) for content in (data, damaged))
    # The CRC sits 14 bytes into the local file header and 16 bytes into the central directory entry.
    for at in (raw.index(b'PK\x03\x04') + 14, raw.rindex(b'PK\x01\x02') + 16):
        assert raw[at:at + 4] == bad
        raw[at:at + 4] = good
    p.write_bytes(bytes(raw))
    return p


def set_aside_path(root, upload, folder='HELD_FOR_REVIEW'):
    """Where prepare sets a ZIP from Uploads/ aside (0.20.0): folder/Subjects/<subject>/<its name>. The subject is
    the ID in its name; for an unnamed ZIP, its folder's name when the project's sessions.csv lists it; otherwise
    UNKNOWN_SUBJECT/<its folder's name> (the 0.20.0 fix-up: a roster fix still releases it), or UNKNOWN_SUBJECT
    itself for a ZIP straight in Uploads/ or in DUPLICATES. (Until 0.20.0: the same relative path below folder.)"""
    upload = Path(upload)
    try:
        subject = roster.parse_name(upload.name)[0]
    except ValueError:
        with (Path(root) / 'sessions.csv').open(newline='') as f:
            listed = {row[0] for row in csv.reader(f)}
        parent = upload.parent.name
        if parent in listed:
            subject = parent
        elif (folder == 'DUPLICATES' or upload.parent == Path(root) / 'DicomUploads' / 'Uploads'
              or parent in ('Subjects', 'UNKNOWN_SUBJECT')):
            subject = 'UNKNOWN_SUBJECT'
        else:
            subject = f'UNKNOWN_SUBJECT/{parent}'
    return Path(root) / 'DicomUploads' / folder / 'Subjects' / subject / upload.name


def archive(root, relative, data):
    p = root / 'DicomUploads' / 'Uploads' / relative
    p.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(p, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('exam/random/extensionless', data)
        z.writestr('ddv/viewer.dll', b'not a dicom')
        z.writestr('exam/preview.jpg', b'preview')
    return p


def archive_objects(root, relative, objects):
    """A ZIP in Uploads/ holding each object as its own extensionless member."""
    p = root / 'DicomUploads' / 'Uploads' / relative
    p.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(p, 'w', zipfile.ZIP_DEFLATED) as z:
        for i, data in enumerate(objects, 1):
            z.writestr(f'exam/{i:05d}', data)
    return p


FAKE_CONVERTER = '''
"""Fake dcm2niix for tests: one volume per input image series, named by the -f pattern.

The pattern's %o is the UID of the series' first image, %j its SeriesInstanceUID, %s its
series number and %e the echo number 1.

Switches (environment variables):
  FAKE_CONVERTER_EXIT     exit code (default 0)
  FAKE_CONVERTER_SKIP     comma-separated SeriesInstanceUIDs to leave out
  FAKE_CONVERTER_PRINTED  file to create after printing the identifying diagnostic line
  FAKE_CONVERTER_SLEEP    seconds to sleep before exiting
  FAKE_CONVERTER_CHILD    file to write the PID of a sleeping child process into
  FAKE_CONVERTER_KEEP     folder to copy the raw .nii output into
  FAKE_CONVERTER_OVERLAY  also write <volume>_ROI1.nii, a mask with no sidecar, as dcm2niix does
                          for a DICOM overlay plane
  FAKE_CONVERTER_COMPANIONS  comma-separated <series number>:<suffix> pairs, for example
                          "3:_Eq_1,3:_Tilt_1": also write <volume><suffix>.nii with no sidecar, as dcm2niix
                          does for an evenly resampled (_Eq_1) or tilt-corrected (_Tilt_1) copy
  FAKE_CONVERTER_XA       write the SeriesTime for %j, as dcm2niix does for Siemens XA images
                          exported as classic DICOM (its issue 394)
  FAKE_CONVERTER_DIMS     realistic output for selection tests: dims (Columns, Rows, images in the
                          series), sidecar timing and sequence fields from the DICOM, and .bval/.bvec
                          only for a series whose ImageComments is JSON with "bval" and "bvec"
                          (4D then); a "sidecar" object in that JSON adds sidecar fields
  FAKE_CONVERTER_COPY_MARK  mark each volume with its SeriesNumber, as copies of one acquisition
                          under two series numbers can differ: "header" in intent_name (voxels
                          unchanged), "voxels" as every voxel's value
  FAKE_CONVERTER_PATTERN  with FAKE_CONVERTER_DIMS, voxel values from their coordinates (x + 10 y + 100 z
                          + 1000 * volume) instead of zeros, so review pages show an image
  FAKE_CONVERTER_HEADER_TEXT  header text in every field, descrip as dcm2niix writes it (TE=...;Time=..., the
                          time of day), and a 16-byte header extension, so export has something to clear
  FAKE_CONVERTER_SCANNER  the sidecar's Manufacturer, ManufacturersModelName and MagneticFieldStrength from the
                          DICOM, as dcm2niix writes them
  FAKE_CONVERTER_GEOMETRY  an sform: "<mm>[,<series number>:<mm>,...]" gives every voxel that size (a listed series
                          its own), RAS, the volume centred on 0, so export's defacing tests have a head with a
                          front, and series of different sizes different grids
  FAKE_CONVERTER_AFFINE   with FAKE_CONVERTER_DIMS, an sform from each series' ImageOrientationPatient, its slices'
                          ImagePositionPatient and its PixelSpacing (LPS turned to RAS, millimetres), so the NIfTI's
                          grid is the DICOM's, and ImageOrientationPatientDICOM in the sidecar, as dcm2niix writes
                          it: the brain-coverage tests (0.29.0) measure real-looking stacks
  FAKE_CONVERTER_HEAD     with FAKE_CONVERTER_DIMS, an image for the image check (0.31.0) instead of zeros: a ball
                          (the head, 1000) in the middle of noisy air (sigma 20), the noise seeded by the StudyDate
                          and the SeriesNumber. A series whose ImageComments is JSON with "image" has a fault:
                          "noisy" (four times the noise), "ghost" (a copy at 0.3, half the image along y),
                          "top" (the ball's middle on the last slice) or "dark_slice" (the middle slice at a fifth)
"""
import json, os, pathlib, shutil, struct, subprocess, sys, time
import pydicom

args = sys.argv
out, source = pathlib.Path(args[args.index('-o') + 1]), pathlib.Path(args[-1])
pattern = args[args.index('-f') + 1]
skip = set(filter(None, os.environ.get('FAKE_CONVERTER_SKIP', '').split(',')))
dims_mode = bool(os.environ.get('FAKE_CONVERTER_DIMS'))
# Classes with functional groups: whether the sidecar has an orientation is all select learns of their position.
ENHANCED = {'1.2.840.10008.5.1.4.1.1.4.1', '1.2.840.10008.5.1.4.1.1.4.3', '1.2.840.10008.5.1.4.1.1.4.4'}
series, counts, places = {}, {}, {}
for path in sorted(source.iterdir()):
    ds = pydicom.dcmread(path, stop_before_pixels=True, force=True)
    if 'Rows' in ds and str(ds.get('SeriesInstanceUID', '')) not in skip:
        series.setdefault(str(ds.SeriesInstanceUID), ds)
        counts[str(ds.SeriesInstanceUID)] = counts.get(str(ds.SeriesInstanceUID), 0) + 1
        if 'ImagePositionPatient' in ds:
            places.setdefault(str(ds.SeriesInstanceUID), []).append([float(v) for v in ds.ImagePositionPatient])
for uid, ds in series.items():
    series_uid = str(ds.get('SeriesTime', '')) if os.environ.get('FAKE_CONVERTER_XA') else uid
    stem = (pattern.replace('%o', str(ds.file_meta.get('MediaStorageSOPInstanceUID', '')))
            .replace('%j', series_uid).replace('%s', str(ds.get('SeriesNumber', 1))).replace('%e', '1'))
    comments = str(ds.get('ImageComments', ''))
    extra = json.loads(comments) if dims_mode and comments.startswith('{') else {}
    shape = (2, 2, 1)
    if dims_mode:
        shape = (int(ds.Columns), int(ds.Rows), counts[uid]) + ((len(extra['bval']),) if extra.get('bval') else ())
    voxels = 1
    for n in shape:
        voxels *= n
    h = bytearray(352)
    struct.pack_into('<i', h, 0, 348)
    struct.pack_into('<8h', h, 40, len(shape), *shape, *([1] * (7 - len(shape))))
    struct.pack_into('<h', h, 70, 4)
    struct.pack_into('<h', h, 72, 16)
    struct.pack_into('<f', h, 108, 352)
    h[344:348] = b'n+1\\0'
    h[148:165] = b'FAKE_PRIVATE_NAME'
    h[228:243] = b'FAKE_PRIVATE_ID'
    data = bytes(2 * voxels) if dims_mode else struct.pack('<4h', 1, 2, 3, 4)
    if dims_mode and os.environ.get('FAKE_CONVERTER_PATTERN'):
        nx, ny, nz = shape[:3]
        data = struct.pack('<%dh' % voxels, *[(i % nx) + 10 * (i // nx % ny) + 100 * (i // (nx * ny) % nz)
                                              + 1000 * (i // (nx * ny * nz)) for i in range(voxels)])
    if dims_mode and os.environ.get('FAKE_CONVERTER_HEAD'):
        import math, random
        rng = random.Random('%s %s' % (ds.get('StudyDate', ''), ds.get('SeriesNumber', 1)))
        nx, ny, nz = shape[:3]
        fault = extra.get('image', '')
        sigma = 80 if fault == 'noisy' else 20
        radius = 0.35 * min(nx, ny, nz)
        centre = ((nx - 1) / 2, (ny - 1) / 2, nz - 1 if fault == 'top' else (nz - 1) / 2)

        def ball(x, y, z):
            return 1000.0 if math.dist((x, y, z), centre) <= radius else 0.0

        values = []
        for z in range(nz):
            for y in range(ny):
                for x in range(nx):
                    signal = ball(x, y, z) + (0.3 * ball(x, (y + ny // 2) % ny, z) if fault == 'ghost' else 0)
                    if fault == 'dark_slice' and z == nz // 2:
                        signal *= 0.2
                    values.append(min(32767, round(math.hypot(signal + rng.gauss(0, sigma), rng.gauss(0, sigma)))))
        data = struct.pack('<%dh' % len(values), *values) * (voxels // len(values))
    mark = os.environ.get('FAKE_CONVERTER_COPY_MARK')
    if mark == 'header':
        h[328:344] = ('S%d' % int(ds.get('SeriesNumber', 1))).encode().ljust(16, b'\\0')
    elif mark == 'voxels':
        data = struct.pack('<h', int(ds.get('SeriesNumber', 1))) * voxels
    geometry = os.environ.get('FAKE_CONVERTER_GEOMETRY')
    if geometry:
        sizes = dict(pair.split(':') for pair in geometry.split(',')[1:])
        mm = float(sizes.get(str(ds.get('SeriesNumber', 1)), geometry.split(',')[0]))
        struct.pack_into('<8f', h, 76, 1, mm, mm, mm, 1, 1, 1, 1)
        h[123] = 2  # millimetres
        struct.pack_into('<h', h, 254, 1)  # sform_code
        for axis in range(3):
            row = [0.0, 0.0, 0.0, -(shape[axis] - 1) / 2 * mm]
            row[axis] = mm
            struct.pack_into('<4f', h, 280 + 16 * axis, *row)
    if dims_mode and os.environ.get('FAKE_CONVERTER_AFFINE') and 'ImageOrientationPatient' in ds and uid in places:
        iop = [float(v) for v in ds.ImageOrientationPatient]
        x, y = iop[:3], iop[3:]
        normal = [x[1] * y[2] - x[2] * y[1], x[2] * y[0] - x[0] * y[2], x[0] * y[1] - x[1] * y[0]]
        along = sorted((sum(p[i] * normal[i] for i in range(3)), p) for p in places[uid])
        first = along[0][1]
        step = ((along[-1][0] - along[0][0]) / (len(along) - 1) if len(along) > 1
                else float(ds.get('SliceThickness', 1)))
        row_mm, column_mm = (float(v) for v in ds.PixelSpacing)  # between rows, between columns
        steps = [[v * column_mm for v in x], [v * row_mm for v in y], [v * step for v in normal]]
        struct.pack_into('<8f', h, 76, 1, column_mm, row_mm, step, 1, 1, 1, 1)
        h[123] = 2  # millimetres
        struct.pack_into('<h', h, 254, 1)  # sform_code
        for axis, sign in enumerate((-1, -1, 1)):  # LPS to RAS
            struct.pack_into('<4f', h, 280 + 16 * axis, *[sign * s[axis] for s in steps], sign * first[axis])
    if os.environ.get('FAKE_CONVERTER_HEADER_TEXT'):
        h[4:14] = b'FAKE_TYPE\\0'
        h[14:32] = b'FAKE_DB_NAME'.ljust(18, b'\\0')
        h[148:228] = ('TE=30;Time=%s.000' % ds.get('SeriesTime', '101500')).encode().ljust(80, b'\\0')
        h[328:344] = b'FAKE_INTENT'.ljust(16, b'\\0')
        struct.pack_into('<f', h, 108, 368)
        h[348:352] = struct.pack('<i', 1)
        h += struct.pack('<ii', 16, 6) + b'FAKE_EXT'  # esize, ecode (a comment), 8 bytes of data
    (out / (stem + '.nii')).write_bytes(bytes(h) + data)
    for pair in filter(None, os.environ.get('FAKE_CONVERTER_COMPANIONS', '').split(',')):
        number, _, suffix = pair.partition(':')
        if number == str(ds.get('SeriesNumber', 1)):
            (out / (stem + suffix + '.nii')).write_bytes(bytes(h) + data)
    if os.environ.get('FAKE_CONVERTER_OVERLAY'):
        struct.pack_into('<hh', h, 70, 2, 8)  # uint8
        (out / (stem + '_ROI1.nii')).write_bytes(bytes(h) + bytes([1]) + bytes(voxels - 1))  # sized like the volume
    sidecar = {'SeriesDescription': str(ds.get('SeriesDescription', '')), 'PatientName': 'FAKE_PRIVATE_NAME',
               'PatientID': 'FAKE_PRIVATE_ID', 'AccessionNumber': 'FAKE_PRIVATE_ACCESSION',
               'SeriesNumber': int(ds.get('SeriesNumber', 1)), 'EchoTime': 0.03,
               'ConversionSoftware': 'fake', 'ConversionSoftwareVersion': 'fake-1.0'}
    for field, tag in (('ProtocolName', 'ProtocolName'), ('StudyDescription', 'StudyDescription'),
                       ('ProcedureStepDescription', 'PerformedProcedureStepDescription')):
        if tag in ds:
            sidecar[field] = str(ds.get(tag))
    if os.environ.get('FAKE_CONVERTER_PRINT_DESCRIPTIONS'):
        print(' | '.join(str(sidecar.get(field, '')) for field in (
            'SeriesDescription', 'ProtocolName', 'StudyDescription', 'ProcedureStepDescription')), flush=True)
    if 'ImageType' in ds:
        sidecar['ImageType'] = list(ds.ImageType)
    if dims_mode:
        sidecar.pop('EchoTime')
        for key, scale in (('RepetitionTime', 1000.0), ('EchoTime', 1000.0), ('InversionTime', 1000.0),
                           ('FlipAngle', 1.0)):
            if key in ds:
                sidecar[key] = float(ds.get(key)) / scale
        if 'MRAcquisitionType' in ds:
            sidecar['MRAcquisitionType'] = str(ds.MRAcquisitionType)
        for key in ('ScanningSequence', 'SequenceVariant'):
            if key in ds:
                value = ds.get(key)
                sidecar[key] = value if isinstance(value, str) else '_'.join(value)
        if 'EchoNumbers' in ds:
            sidecar['EchoNumber'] = int(ds.EchoNumbers)
        if os.environ.get('FAKE_CONVERTER_SCANNER'):
            for key, name in (('Manufacturer', 'Manufacturer'), ('ManufacturerModelName', 'ManufacturersModelName'),
                              ('MagneticFieldStrength', 'MagneticFieldStrength')):
                if key in ds:
                    value = ds.get(key)
                    sidecar[name] = float(value) if key == 'MagneticFieldStrength' else str(value)
        if (os.environ.get('FAKE_CONVERTER_AFFINE') or str(ds.get('SOPClassUID', '')) in ENHANCED) and ds.get(
                'ImageOrientationPatient'):
            sidecar['ImageOrientationPatientDICOM'] = [float(v) for v in ds.ImageOrientationPatient]
        sidecar.update(extra.get('sidecar', {}))
    (out / (stem + '.json')).write_text(json.dumps(sidecar))
    if not dims_mode:
        (out / (stem + '.bval')).write_text('0 1000')
        (out / (stem + '.bvec')).write_text('0 1\\n0 0\\n0 0\\n')
    elif extra.get('bval'):
        (out / (stem + '.bval')).write_text(' '.join(str(b) for b in extra['bval']))
        (out / (stem + '.bvec')).write_text('\\n'.join(' '.join(str(x) for x in row) for row in extra['bvec']) + '\\n')
keep = os.environ.get('FAKE_CONVERTER_KEEP')
if keep:
    pathlib.Path(keep).mkdir(parents=True, exist_ok=True)
    for path in out.glob('*.nii'):
        shutil.copyfile(path, pathlib.Path(keep) / path.name)
print('PatientName=FAKE_PRIVATE_NAME', flush=True)
print('Conversion diagnostic: done', flush=True)
if os.environ.get('FAKE_CONVERTER_PRINTED'):
    pathlib.Path(os.environ['FAKE_CONVERTER_PRINTED']).write_text('')
if os.environ.get('FAKE_CONVERTER_CHILD'):
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])
    pathlib.Path(os.environ['FAKE_CONVERTER_CHILD']).write_text(str(child.pid))
time.sleep(float(os.environ.get('FAKE_CONVERTER_SLEEP', '0')))
sys.exit(int(os.environ.get('FAKE_CONVERTER_EXIT', '0')))
'''


def fake_converter_script(path):
    """Write the fake dcm2niix (FAKE_CONVERTER) to path and return the path."""
    Path(path).write_text(FAKE_CONVERTER)
    return Path(path)


def call(root, phase, *extra):
    return runner.main(phase, ['--project-root', str(root), '--workers', '2', *map(str, extra)])


def state(root):
    return json.loads((root / 'Reports/.state/index.json').read_text())


# Crash points for run_with_crash: (kind, rule). A "rename" point kills the
# process right after a Path.rename that matches the rule (source, target), a "before-rename" point right before it.
CRASH_POINTS = {
    # A description update has an intent but has not created its staging folder.
    'description-intent': ('replace', lambda src, dst: Path(dst).parent.name == 'intents'),
    # The upload ZIP was renamed into SubjectsSorted; no publish intent yet.
    'zip-moved': ('rename', lambda src, dst: src.suffix.lower() == '.zip'),
    # The stage became .incoming_*; the old destination has not moved aside.
    'staged': ('rename', lambda src, dst: dst.name.startswith('.incoming_')),
    # The old destination became .previous_*; .incoming_* has not replaced it.
    'moved-aside': ('rename', lambda src, dst: dst.name.startswith('.previous_')),
    # .incoming_* became the destination; the result event is not saved yet.
    'swapped': ('rename', lambda src, dst: src.name.startswith('.incoming_')),
    # Reconciliation renamed .previous_* back to the destination; its intent remains.
    'rolling-back': ('rename', lambda src, dst: src.name.startswith('.previous_')),
    # A cross-device publish, killed after two files were copied into .incoming_*.
    'copying': ('copy', 2),
    # The result event's journal is written; its intent is not cleared yet.
    'journaled': ('clear-intents', None),
    # index.json became index.json.bak; the new index is not in place yet.
    'index-rotated': ('replace', lambda src, dst: Path(dst).name == 'index.json.bak'),
    # A held ZIP was set aside in HELD_FOR_REVIEW/ or CORRUPTED_FILE/; its state event is not saved yet.
    'set-aside': ('rename', lambda src, dst: bool(HELD_FOLDERS & set(dst.parts)) and not HELD_FOLDERS & set(src.parts)),
    # A ZIP is on the set-aside record for its folder's CSV, and not yet moved into Subjects/ (0.20.0): from Uploads/,
    # or from outside Subjects/ in a set-aside folder.
    'set-aside-recorded': ('before-rename', lambda src, dst: 'Subjects' in dst.parts and 'Subjects' not in src.parts
                           and bool(SET_ASIDE_FOLDERS & set(dst.parts))),
    # A copy of a prepared session was set aside in DUPLICATES/ (0.8.0); nothing after the rename has run.
    'duplicate-aside': ('rename', lambda src, dst: 'DUPLICATES' in dst.parts),
    # The state has forgotten a copy of a prepared session; it has not moved to DUPLICATES/ yet.
    'duplicate-forgotten': ('before-rename', lambda src, dst: 'DUPLICATES' in dst.parts),
}
HELD_FOLDERS = {'HELD_FOR_REVIEW', 'CORRUPTED_FILE'}
SET_ASIDE_FOLDERS = HELD_FOLDERS | {'DUPLICATES'}


def child_env(**extra):
    """Environment for a child Python process: the package and test helpers first on PYTHONPATH."""
    tests = Path(__file__).resolve().parent
    paths = [str(tests.parent / 'src'), str(tests)] + [p for p in os.environ.get('PYTHONPATH', '').split(os.pathsep) if p]
    return dict(os.environ, PYTHONPATH=os.pathsep.join(paths), **extra)


def run_with_crash(root, phase, point, *extra):
    """Run a command in a child process that is killed at the named crash point.

    Returns the exit code: 137 when the crash point was reached.
    """
    env = child_env()
    code = 'import sys, support; support._crash_child(sys.argv[1], sys.argv[2], sys.argv[3:])'
    workers = [] if phase == 'select' else ['--workers', '1']  # select has no workers option
    args = [sys.executable, '-c', code, point, phase, '--project-root', str(root), *workers, *map(str, extra)]
    result = subprocess.run(args, env=env, capture_output=True, text=True)
    if result.returncode != 137:
        print(f'crash point {point!r} not reached; child output:\n{result.stdout[-3000:]}\n{result.stderr[-3000:]}')
    return result.returncode


def _crash_child(point, phase, argv):
    """Body of the run_with_crash child: patch the crash point, then run the command."""
    import errno
    import shutil
    from mri_dicom_pipeline import runner
    kind, rule = CRASH_POINTS[point]

    def die():
        os._exit(137)

    original_rename = Path.rename
    if kind in ('rename', 'before-rename'):
        def rename(self, target):
            matched = rule(Path(self), Path(target))
            if matched and kind == 'before-rename':
                die()
            result = original_rename(self, target)
            if matched:
                die()
            return result
        Path.rename = rename
    elif kind == 'copy':
        def rename(self, target):
            if Path(target).name.startswith('.incoming_'):
                raise OSError(errno.EXDEV, 'Invalid cross-device link (simulated)')
            return original_rename(self, target)
        Path.rename = rename
        original_copytree, copied = shutil.copytree, []

        def copy_then_die(copy_file, src, dst, *args, **kwargs):
            if len(copied) == rule:
                die()
            copied.append(src)
            return copy_file(src, dst, *args, **kwargs)

        def copytree(src, dst, *args, **kwargs):
            # copytree calls itself for subfolders, passing copy_function positionally.
            if len(args) < 3:
                copy_file = kwargs.get('copy_function', shutil.copy2)
                kwargs['copy_function'] = lambda src, dst, *a, **kw: copy_then_die(copy_file, src, dst, *a, **kw)
            return original_copytree(src, dst, *args, **kwargs)
        shutil.copytree = copytree
    elif kind == 'clear-intents':
        from mri_dicom_pipeline import recovery
        recovery.clear_intents = lambda *args, **kwargs: die()
    elif kind == 'replace':
        original_replace = os.replace

        def replace(src, dst, *args, **kwargs):
            original_replace(src, dst, *args, **kwargs)
            if rule(src, dst):
                die()
        os.replace = replace
    sys.exit(runner.main(phase, argv))

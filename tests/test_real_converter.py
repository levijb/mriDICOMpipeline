"""Smoke tests against the real dcm2niix (Q9; the P1 and Q19 hypotheses).

They run only when MRI_PIPELINE_DCM2NIIX names a dcm2niix executable, and they
use synthetic DICOM objects generated with pydicom, never study data. Each test
prints the dcm2niix version and the exit code it observed, so a CI log records
the evidence. Step 1 of the production-hardening plan checks dcm2niix's own
behavior; step 7 adds the session-level assertions.
"""
import csv
import gzip
import io
import json
import re
import struct
import subprocess

import pydicom
from pydicom.uid import generate_uid
import pytest

from mri_dicom_pipeline import nifti, runner
from mri_dicom_pipeline.selection import metadata as selection_metadata
from mri_dicom_pipeline.convert import CONVERTER_OPTIONS as CONVERTER_ARGS  # what convert_one passes before -o
from support import (CSA_NON_IMAGE_STORAGE, OTHER_SOP_CLASSES, UNCONVERTIBLE_SYNTAXES, archive_objects, call,
                     csa_non_image_bytes, dicom_bytes, mr_series, non_image_bytes, other_class_objects, state,
                     unconvertible_series)


def run_converter(binary, objects, tmp_path):
    """Run dcm2niix on the objects as the pipeline would; return the result and output folder."""
    source, output = tmp_path / 'dicom', tmp_path / 'raw'
    source.mkdir()
    output.mkdir()
    for i, data in enumerate(objects, 1):
        (source / f'{i:08d}.dcm').write_bytes(data)
    result = subprocess.run([binary, *CONVERTER_ARGS, '-o', str(output), str(source)],
                            capture_output=True, text=True)
    return result, output


def converted_uids(output, objects):
    """SeriesInstanceUIDs of the NIfTI volumes; a name series_<uid>_... carries the UID of the volume's first image."""
    series_of = {}
    for data in objects:
        ds = pydicom.dcmread(io.BytesIO(data), stop_before_pixels=True, force=True)
        series_of[str(ds.SOPInstanceUID)] = str(ds.SeriesInstanceUID)
    return {series_of.get(p.name.split('_', 2)[1]) for p in output.glob('series_*.nii')}


def record(capsys, binary, case, returncode):
    version = subprocess.run([binary, '-v'], capture_output=True, text=True).stdout.strip().splitlines()[-1]
    with capsys.disabled():
        print(f'\n[dcm2niix {version}] {case}: exit code {returncode}')


def test_real_converter_names_outputs_by_series_uid(project, tmp_path, real_dcm2niix):
    """Output names carry their first image's UID, which maps to its series, so output keys equal inventory keys (Q6)."""
    study = generate_uid()
    _, first = mr_series(tmp_path, study=study, description='T1 MPRAGE', series_number=2)
    _, second = mr_series(tmp_path, study=study, description='AX FLAIR', series_number=4)
    archive_objects(project, 'S001_20260725.zip', first + second)
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', real_dcm2niix) == 0
    inventory = json.loads((project / 'DicomExtracted/Subjects/S001/20260725/.inventory.json').read_text())
    sidecars = [p for p in (project / 'Niftis/Subjects/S001/20260725').rglob('*.json') if not p.name.startswith('.')]
    output_keys = {json.loads(p.read_text())['source_series_key'] for p in sidecars}
    assert output_keys == {row['series_key'] for row in inventory['series']}
    assert len(output_keys) == 2


def test_real_converter_scan_descriptions(project, tmp_path, real_dcm2niix):
    study = generate_uid()
    _, first = mr_series(tmp_path, study=study, series_number=3, description="AX T1 MPRAGE",
                         fields={"ProtocolName": "T1 synthetic protocol", "StudyDescription": "Synthetic Study",
                                 "PerformedProcedureStepDescription": "Synthetic Step",
                                 "ScheduledProcedureStepDescription": "Other synthetic step"})
    _, second = mr_series(tmp_path, study=study, series_number=7, description="")
    expected = {"SeriesDescription": "AX T1 MPRAGE", "ProtocolName": "T1 synthetic protocol",
                "StudyDescription": "Synthetic Study", "ProcedureStepDescription": "Synthetic Step"}
    result, raw = run_converter(real_dcm2niix, first + second, tmp_path)
    assert result.returncode == 0
    raw = [json.loads(p.read_text()) for p in raw.glob("*.json")]
    assert {m["SeriesNumber"]: nifti.descriptions(m) for m in raw} == {3: expected, 7: {}}
    archive_objects(project, "S001_20260725.zip", first + second)
    assert call(project, "prepare") == 0
    assert call(project, "convert", "--dcm2niix-bin", real_dcm2niix) == 0
    niftis = project / "Niftis/Subjects/S001/20260725"
    # 0.29.0: the T1's 2 x 2 x 3 mm grid is under every minimum, so it is in partial_coverage/T1/.
    published = [json.loads(p.read_text()) for p in niftis.rglob("*.json") if not p.name.startswith(".")]
    assert {m["SeriesNumber"]: nifti.descriptions(m) for m in published} == {3: expected, 7: {}}


def session_conversion(project):
    return state(project)['sessions']['S001/20260725']['conversion']


def test_real_converter_with_non_image_object_converts(project, tmp_path, real_dcm2niix, capsys):
    """Q19 hypothesis: a non-image object in the input does not make dcm2niix exit nonzero.

    Session level (step 7): the pipeline converts the session and excuses the
    non-image series.
    """
    study = generate_uid()
    uid, image = mr_series(tmp_path, study=study, description='T1 MPRAGE', series_number=2)
    non_image = csa_non_image_bytes(tmp_path, study=study)
    result, output = run_converter(real_dcm2niix, image + [non_image], tmp_path)
    record(capsys, real_dcm2niix, 'image series plus a CSA Non-Image object', result.returncode)
    assert result.returncode == 0, ('dcm2niix exited nonzero with a non-image object present; '
                                    'Q19 must be reopened\n' + result.stdout + result.stderr)
    assert converted_uids(output, image + [non_image]) == {uid}
    archive_objects(project, 'S001_20260725.zip', image + [non_image])
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', real_dcm2niix) == 0
    conversion = session_conversion(project)
    assert conversion['status'] == 'converted' and len(conversion['coverage']['excused']) == 1


@pytest.mark.parametrize('kind', sorted(UNCONVERTIBLE_SYNTAXES))
def test_real_converter_unconvertible_series_makes_session_partial(project, tmp_path, real_dcm2niix, capsys, kind):
    """P1 evidence: dcm2niix converts the good series and skips the one it cannot decode.

    The exit code is recorded, not asserted. With dcm2niix v1.0.20261029 it is
    0 for 16-bit JPEG Baseline (a skipped series with a success code, as P1
    describes) and 8 ("converted some but not all") for undecodable RLE.
    Session level (step 7): either way the session is partial, not converted.
    """
    study = generate_uid()
    good, image = mr_series(tmp_path, study=study, description='T1 MPRAGE', series_number=2)
    _, bad = unconvertible_series(tmp_path, kind, study=study, description='AX FLAIR', series_number=4)
    result, output = run_converter(real_dcm2niix, image + bad, tmp_path)
    record(capsys, real_dcm2niix, f'good series plus an unconvertible series ({kind})', result.returncode)
    assert converted_uids(output, image + bad) == {good}
    archive_objects(project, 'S001_20260725.zip', image + bad)
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', real_dcm2niix) == 2
    conversion = session_conversion(project)
    assert conversion['status'] == 'partial' and len(conversion['coverage']['missing']) == 1


def test_real_converter_output_byte_identical(project, tmp_path, real_dcm2niix):
    """Invariant 8: the tested dcm2niix writes no NIfTI header extensions.

    Session level (step 7, Q10): the published .nii.gz decompresses to the
    bytes dcm2niix writes for the same input.
    """
    _, image = mr_series(tmp_path, description='T1 MPRAGE', series_number=2)
    result, output = run_converter(real_dcm2niix, image, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    volumes = sorted(output.glob('*.nii'))
    assert volumes
    for path in volumes:
        header = path.read_bytes()[:352]
        assert struct.unpack('<i', header[:4])[0] == 348, f'{path.name} is not a little-endian NIfTI-1 file'
        assert header[348] == 0, f'{path.name} carries a NIfTI header extension'
    archive_objects(project, 'S001_20260725.zip', image)
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', real_dcm2niix) == 0
    [published] = (project / 'Niftis/Subjects/S001/20260725').rglob('*.nii.gz')
    assert gzip.decompress(published.read_bytes()) == volumes[0].read_bytes()


def test_real_converter_overlay_published_with_its_volume(project, tmp_path, real_dcm2niix, capsys):
    """dcm2niix saves a DICOM overlay plane as <volume>_ROI1.nii, with no sidecar of its own.

    Seen in production (2026-11-10). The pipeline publishes the mask next to
    its volume, and the session converts.
    """
    _, image = mr_series(tmp_path, description='AX FLAIR', series_number=6, overlay=True)
    result, output = run_converter(real_dcm2niix, image, tmp_path)
    record(capsys, real_dcm2niix, 'series with an overlay plane', result.returncode)
    [volume] = [p for p in output.glob('*.nii') if '_ROI' not in p.name]
    assert sorted(p.name for p in output.iterdir() if '_ROI' in p.name) == [volume.stem + '_ROI1.nii']
    archive_objects(project, 'S001_20260725.zip', image)
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', real_dcm2niix) == 0
    [mask] = (project / 'Niftis/Subjects/S001/20260725').rglob('*_ROI1.nii.gz')
    assert gzip.decompress(mask.read_bytes()) == (output / (volume.stem + '_ROI1.nii')).read_bytes()
    assert session_conversion(project)['n_volumes'] == 1


# ---- Output names beyond one volume per series (plan D-04, D-05, D-07) ---------------

def output_names(output):
    """The converter's output file names, with the series UID shortened so they can be printed."""
    return sorted(p.name.replace(p.name.split('_')[1], 'UID') for p in output.iterdir())


def test_real_converter_two_overlay_planes(project, tmp_path, real_dcm2niix, capsys):
    """Guide: an overlay plane's mask is published as _ROI1, and _ROI2 and so on for further planes."""
    _, image = mr_series(tmp_path, description='AX FLAIR', series_number=6, overlay=2)
    result, output = run_converter(real_dcm2niix, image, tmp_path)
    record(capsys, real_dcm2niix, f'series with two overlay planes {output_names(output)}', result.returncode)
    [volume] = [p for p in output.glob('*.nii') if '_ROI' not in p.name]
    assert sorted(p.name for p in output.iterdir() if '_ROI' in p.name) == [volume.stem + '_ROI1.nii',
                                                                             volume.stem + '_ROI2.nii']
    archive_objects(project, 'S001_20260725.zip', image)
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', real_dcm2niix) == 0
    for plane in ('ROI1', 'ROI2'):
        [mask] = (project / 'Niftis/Subjects/S001/20260725').rglob(f'*_{plane}.nii.gz')
        assert gzip.decompress(mask.read_bytes()) == (output / f'{volume.stem}_{plane}.nii').read_bytes()
    assert session_conversion(project)['n_volumes'] == 1


SPLIT_SERIES = {
    # Each entry: the element values that differ between the parts of one series.
    'two-echoes': [{'EchoTime': 5.0, 'EchoNumbers': 1}, {'EchoTime': 10.0, 'EchoNumbers': 2}],
    'magnitude-and-phase': [{'ImageType': ['ORIGINAL', 'PRIMARY', 'M', 'ND']},
                            {'ImageType': ['ORIGINAL', 'PRIMARY', 'P', 'ND']}],
    'three-plane-localizer': [{'ImageOrientationPatient': [1, 0, 0, 0, 1, 0], 'axis': 2},
                              {'ImageOrientationPatient': [1, 0, 0, 0, 0, -1], 'axis': 1},
                              {'ImageOrientationPatient': [0, 1, 0, 0, 0, -1], 'axis': 0}],
}


@pytest.mark.parametrize('case', sorted(SPLIT_SERIES))
def test_real_converter_series_split_into_several_volumes(project, tmp_path, real_dcm2niix, capsys, case):
    """One series that dcm2niix saves as several volumes: echoes, magnitude and phase, or orientations.

    Each output has its own sidecar (names end in _1 and _2, in _ph, or in
    _i00001 and so on), so the session converts and every volume carries the
    one series key.
    """
    series, study, objects = generate_uid(), generate_uid(), []
    for part, fields in enumerate(SPLIT_SERIES[case]):
        fields = dict(fields)
        axis = fields.pop('axis', 2)
        for i in range(3):
            position = [float(i) if n == axis else 0.0 for n in range(3)]
            objects.append(dicom_bytes(tmp_path, value=3 * part + i + 1, study=study, series=series, slice_index=i,
                                       description='AX T2* GRE', series_number=7,
                                       fields=dict(fields, InstanceNumber=3 * part + i + 1,
                                                   ImagePositionPatient=position)))
    result, output = run_converter(real_dcm2niix, objects, tmp_path)
    record(capsys, real_dcm2niix, f'{case} in one series {output_names(output)}', result.returncode)
    parts = len(SPLIT_SERIES[case])
    assert result.returncode == 0 and len(list(output.glob('*.nii'))) == len(list(output.glob('*.json'))) == parts
    archive_objects(project, 'S001_20260725.zip', objects)
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', real_dcm2niix) == 0
    conversion = session_conversion(project)
    assert (conversion['status'], conversion['n_volumes']) == ('converted', parts)
    sidecars = [p for p in (project / 'Niftis/Subjects/S001/20260725').rglob('*.json') if not p.name.startswith('.')]
    assert len(sidecars) == parts
    assert {json.loads(p.read_text())['source_series_key'] for p in sidecars} == set(conversion['coverage']['required'])


def uneven_series(tmp_path):
    """A series with a gap in its slice positions, with signed pixels as GE scanners write them."""
    return mr_series(tmp_path, positions=[0, 1, 2, 4, 5], description='T1 MPRAGE', series_number=5,
                     fields={'PixelRepresentation': 1})[1]


def test_real_converter_adds_equalized_copy_without_sidecar(tmp_path, real_dcm2niix, capsys):
    """dcm2niix's own behavior (plan D-04): uneven slice spacing adds <volume>_Eq_1.nii, which has no sidecar."""
    result, output = run_converter(real_dcm2niix, uneven_series(tmp_path), tmp_path)
    record(capsys, real_dcm2niix, f'series with uneven slice spacing {output_names(output)}', result.returncode)
    [sidecar] = output.glob('*.json')
    assert result.returncode == 0
    assert sorted(p.name for p in output.iterdir()) == [sidecar.stem + '.json', sidecar.stem + '.nii',
                                                        sidecar.stem + '_Eq_1.nii']


def test_real_converter_uneven_slice_spacing_session_converts(project, tmp_path, real_dcm2niix):
    """SB-11: the equalized copy has no sidecar; it is published next to its volume, like _ROI1 since 9aadda0."""
    archive_objects(project, 'S001_20260725.zip', uneven_series(tmp_path))
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', real_dcm2niix) == 0
    assert (session_conversion(project)['status'], session_conversion(project)['n_volumes']) == ('converted', 1)
    [volume] = [p for p in (project / 'Niftis/Subjects/S001/20260725').rglob('*.nii.gz') if '_Eq_' not in p.name]
    assert volume.with_name(volume.name[:-len('.nii.gz')] + '_Eq_1.nii.gz').exists()
    # SB-17: a nonblocking warning says a slice may be missing; the exit code stays 0.
    assert list(state(project)['issues']) == ['spacing:S001/20260725']
    assert 'A slice may be missing' in state(project)['issues']['spacing:S001/20260725']['reason']


# ---- Other object classes and identifying fields (plan C-05, K-01) --------------------

def test_real_converter_with_other_sop_classes_converts(project, tmp_path, real_dcm2niix, capsys):
    """Q19: reports, presentation states, raw data and the like do not stop a session from converting.

    The secondary capture is an image, so dcm2niix converts it; it is published
    although its series is not required.
    """
    study = generate_uid()
    uid, image = mr_series(tmp_path, study=study, description='T1 MPRAGE', series_number=2)
    others = other_class_objects(tmp_path, study)
    result, output = run_converter(real_dcm2niix, image + others, tmp_path)
    record(capsys, real_dcm2niix, f'MR series plus {len(others)} objects of other classes', result.returncode)
    assert result.returncode == 0 and uid in converted_uids(output, image + others)
    archive_objects(project, 'S001_20260725.zip', image + others)
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', real_dcm2niix) == 0
    conversion, coverage = session_conversion(project), session_conversion(project)['coverage']
    assert (conversion['status'], conversion['n_volumes']) == ('converted', 2)
    assert (len(coverage['required']), len(coverage['excused']), coverage['missing']) == (1, len(OTHER_SOP_CLASSES), [])
    assert len(coverage['converted']) == 2


# A distinct value in each identifying element; the text before "^" is what the outputs are searched for.
SENTINELS = {
    'PatientName': 'ZQ01NAME^PATIENT', 'PatientID': 'ZQ02PATIENTID', 'AccessionNumber': 'ZQ03ACCESSION',
    'PatientBirthDate': '19010203', 'InstitutionName': 'ZQ05INSTITUTION', 'ReferringPhysicianName': 'ZQ06REFERRING^DOC',
    'PerformingPhysicianName': 'ZQ07PERFORMING^DOC', 'OperatorsName': 'ZQ08OPERATOR^TECH', 'StationName': 'ZQ09STATION',
    'DeviceSerialNumber': 'ZQ10SERIAL', 'StudyDescription': 'ZQ11STUDYDESC', 'ProtocolName': 'ZQ12PROTOCOL',
    'ImageComments': 'ZQ13IMAGECOMMENT', 'PatientComments': 'ZQ14PATIENTCOMMENT', 'StudyID': 'ZQ15STUDYID',
    'InstitutionAddress': 'ZQ16ADDRESS', 'OtherPatientIDs': 'ZQ17OTHERID', 'InstitutionalDepartmentName': 'ZQ18DEPARTMENT',
    'PatientAddress': 'ZQ19PATIENTADDRESS', 'RequestingPhysician': 'ZQ20REQUESTING^DOC', 'SeriesDescription': 'ZQ21SERIES T1',
    'AcquisitionTime': '101112.000',
    'PerformedProcedureStepDescription': 'ZQ22PROCEDURE',
}


def sentinels_in(data):
    """Names of the SENTINELS elements whose value appears in the bytes."""
    return {name for name, value in SENTINELS.items() if value.split('^')[0].split('.')[0].split()[0].encode() in data}


def test_real_converter_identifying_fields_stay_out_of_outputs(project, tmp_path, real_dcm2niix, capsys):
    """Guide "Privacy", measured with the real converter (plan K-01).

    The four descriptions are allowed in scan sidecars, scan CSVs and converter diagnostics.
    The NIfTI header carries the acquisition time ("TE=...;Time=...").
    """
    fields = dict(SENTINELS, EchoTime=3.0, RepetitionTime=2000.0, Manufacturer='GE MEDICAL SYSTEMS')
    description = fields.pop('SeriesDescription')
    _, image = mr_series(tmp_path, description=description, series_number=2, fields=fields)
    archive_objects(project, 'S001_20260725.zip', image)
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', real_dcm2niix) == 0
    volumes = list((project / 'Niftis').rglob('*.nii.gz'))
    checked = [p for folder in ('Niftis', 'Reports', '.work') for p in (project / folder).rglob('*')
               if p.is_file() and p not in volumes]
    assert volumes and len(checked) > 8
    expected = {'SeriesDescription', 'ProtocolName', 'StudyDescription', 'PerformedProcedureStepDescription'}
    sidecars = {p.with_name(p.name[:-7] + ".json") for p in volumes}
    spreadsheets = {project / "Niftis/sessions_scan_info.csv", project / "Niftis/Subjects/S001/sessions_scan_info.csv"}
    for path in checked:
        if path == project / "Reports/latest_convert.log":
            for line in path.read_bytes().splitlines():
                diagnostics = re.match(rb"\d{8} \d{2}:\d{2}:\d{2} INFO dcm2niix: ", line)
                assert sentinels_in(line) <= (expected if diagnostics else set()), path
        else:
            assert sentinels_in(path.read_bytes()) == (expected if path in sidecars | spreadsheets else set()), path
    in_header = set().union(*(sentinels_in(gzip.decompress(p.read_bytes())) for p in volumes))
    record(capsys, real_dcm2niix, f'identifying elements found in NIfTI header text: {sorted(in_header)}', 0)
    assert in_header == {'AcquisitionTime'}


# ---- Round 2: GE diffusion, physio logs, incomplete series (SB-14, SB-15, SB-20) ------------

GE = {'Manufacturer': 'GE MEDICAL SYSTEMS', 'ManufacturerModelName': 'SIGNA Premier'}
GE_CREATORS = [((0x0019, 0x0010), 'LO', 'GEMS_ACQU_01'), ((0x0021, 0x0010), 'LO', 'GEMS_RELA_01'),
               ((0x0043, 0x0010), 'LO', 'GEMS_PARM_01')]
ACQUISITION = {'ProtocolName': 'test', 'EchoTime': 30, 'RepetitionTime': 2000, 'MRAcquisitionType': '2D',
               'ImageType': ['ORIGINAL', 'PRIMARY', 'M', 'ND'], 'PixelRepresentation': 1}


def with_private(data, private):
    """The object with these private elements added: [(tag, VR, value), ...]."""
    ds = pydicom.dcmread(io.BytesIO(data))
    for tag, vr, value in private:
        ds.add_new(tag, vr, value)
    out = io.BytesIO()
    ds.save_as(out, enforce_file_format=True)
    return out.getvalue()


def volumes_of(tmp_path, volumes, slices=3, common=None, private=None, per_volume=None):
    """One series of volumes x slices objects; per_volume(v) gives that volume's private elements."""
    study, series, objects = generate_uid(), generate_uid(), []
    for v in range(volumes):
        for s in range(slices):
            n = len(objects) + 1
            fields = dict(ACQUISITION, **(common or {}), InstanceNumber=n, ImagePositionPatient=[0.0, 0.0, float(s)])
            data = dicom_bytes(tmp_path, value=n, study=study, series=series, slice_index=s, fields=fields)
            extra = list(private or []) + list(per_volume(v) if per_volume else [])
            objects.append(with_private(data, extra) if extra else data)
    return objects


def test_real_converter_ge_dwi_with_combined_image_converts(project, tmp_path, real_dcm2niix, capsys):
    """SB-14: a GE diffusion series with T2, the three direction images and the combined image.

    dcm2niix writes the combined images as <volume>_ADC.nii with no sidecar; it
    is published next to the volume. GE tags follow dcm2niix's nii_dicom.cpp
    comments; not checked against a real export.
    """
    flags, b_values = [14, 3, 4, 5, 15], [0, 1000, 1000, 1000, 1000]

    def diffusion(v):
        return [((0x0043, 0x1039), 'IS', [b_values[v], 8, 0, 0]), ((0x0019, 0x10BB), 'DS', 0),
                ((0x0019, 0x10BC), 'DS', 0), ((0x0019, 0x10BD), 'DS', 0), ((0x0019, 0x10E0), 'DS', 0),
                ((0x0043, 0x1030), 'SS', flags[v])]

    objects = volumes_of(tmp_path, 5, common=dict(GE, ScanningSequence='EP'), private=GE_CREATORS,
                         per_volume=diffusion)
    result, output = run_converter(real_dcm2niix, objects, tmp_path)
    record(capsys, real_dcm2niix, f'GE diffusion with the combined image {output_names(output)}', result.returncode)
    assert result.returncode == 0 and len(list(output.glob('*_ADC.nii'))) == 1
    assert not list(output.glob('*_ADC.json'))
    archive_objects(project, 'S001_20260725.zip', objects)
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', real_dcm2niix) == 0
    assert (session_conversion(project)['status'], session_conversion(project)['n_volumes']) == ('converted', 1)
    folder = project / 'Niftis/Subjects/S001/20260725'
    [volume] = [p for p in folder.rglob('*.nii.gz') if not p.name.endswith('_ADC.nii.gz')]
    stem = volume.name[:-len('.nii.gz')]
    assert all((volume.parent / (stem + suffix)).exists() for suffix in ('_ADC.nii.gz', '.bval', '.bvec', '.json'))


def physio_log_object(tmp_path, study):
    """A Siemens CMRR physio log (cardiac) stored in a CSA Non-Image object, as the PhysioLog series holds it."""
    lines = ['UUID        = 0f8fad5b-d9cb-469f-a165-70867728950e', 'ScanDate    = 20260725_101112',
             'LogVersion  = EJA_1', 'LogDataType = PULS', 'SampleTime  = 2', '',
             ' ACQ_TIME_TICS  CHANNEL  VALUE  SIGNAL'] + [f'  {14000000 + 2 * i}  PULS  {1600 + i}' for i in range(40)]
    body = ('\n'.join(lines) + '\n').encode()
    name = b'Physio_20260725_101112_x_PULS.log'
    blob = ((len(body).to_bytes(4, 'little') + len(name).to_bytes(4, 'little') + name).ljust(1024, b'\0')
            + body.ljust(3 * 1024, b'\0'))
    ds = pydicom.dcmread(io.BytesIO(non_image_bytes(tmp_path, CSA_NON_IMAGE_STORAGE, study=study)))
    ds.Manufacturer, ds.AcquisitionNumber, ds.SeriesDescription = 'SIEMENS', 4, 'fmri_PhysioLog'
    ds.add_new((0x7FE1, 0x0010), 'LO', 'SIEMENS CSA NON-IMAGE')
    ds.add_new((0x7FE1, 0x1010), 'OB', blob)
    out = io.BytesIO()
    ds.save_as(out, enforce_file_format=True)
    return out.getvalue()


def test_real_converter_physio_log_object_converts(project, tmp_path, real_dcm2niix, capsys):
    """SB-15: dcm2niix turns a physio log into two files and no image; they no longer make the session partial."""
    study = generate_uid()
    _, image = mr_series(tmp_path, study=study, description='T1 MPRAGE', series_number=2,
                         fields={'Manufacturer': 'SIEMENS'})
    objects = image + [physio_log_object(tmp_path, study)]
    result, output = run_converter(real_dcm2niix, objects, tmp_path)
    record(capsys, real_dcm2niix, f'image series plus a physio log {output_names(output)}', result.returncode)
    assert result.returncode == 0 and len(list(output.glob('*_physio.tsv.gz'))) == 1
    archive_objects(project, 'S001_20260725.zip', objects)
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', real_dcm2niix) == 0
    assert session_conversion(project)['status'] == 'converted'
    assert not list((project / 'Niftis').rglob('*physio*'))


def test_real_converter_incomplete_4d_series_needs_acceptance(project, tmp_path, real_dcm2niix, capsys):
    """SB-20: an aborted run (last volume incomplete) makes dcm2niix exit 1 and drop the sidecar.

    The session is partial until a person accepts it with --accept-partial.
    """
    objects = volumes_of(tmp_path, 3)[:-1]
    result, output = run_converter(real_dcm2niix, objects, tmp_path)
    record(capsys, real_dcm2niix, f'4D series with its last volume incomplete {output_names(output)}',
           result.returncode)
    assert result.returncode == 1
    archive_objects(project, 'S001_20260725.zip', objects)
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', real_dcm2niix) == 2
    reason = state(project)['issues']['convert:S001/20260725']['reason']
    assert 'dcm2niix exited with code 1' in reason and 'Missing/invalid JSON sidecar' in reason
    assert call(project, 'convert', '--dcm2niix-bin', real_dcm2niix, '--accept-partial', 'S001/20260725') == 0
    conversion = session_conversion(project)
    assert conversion['status'] == 'converted' and 'dcm2niix exited with code 1' in conversion['accepted_errors']
    assert list((project / 'Niftis/Subjects/S001/20260725/OTHER').glob('*.nii.gz'))
    assert not state(project)['issues']


# ---- scan selection on real converter output (design: scan selection, 10.5) -------------------------------------

SELECT_PROFILE = {'roles': {role: {'min_extent_mm': None} for role in ('T1', 'T1_POST', 'T2', 'FLAIR')}}


def run_select(project, tmp_path, *extra):
    profile = tmp_path / 'profile.json'
    profile.write_text(json.dumps(SELECT_PROFILE))
    return runner.main('select', ['--project-root', str(project), '--profile', str(profile), '--publish', *extra])


def test_real_converter_select_native_t1_and_reformat(project, tmp_path, real_dcm2niix):
    """The native 3D T1 is selected, its reformat goes to OTHER/T1, and real output names join their series."""
    study, frame = generate_uid(), generate_uid()
    t1 = {'MRAcquisitionType': '3D', 'ScanningSequence': ['GR'], 'SequenceVariant': ['SS'], 'ScanOptions': ['IR_GEMS'],
          'RepetitionTime': 6.0, 'EchoTime': 2.4, 'InversionTime': 450.0, 'FlipAngle': 13.0, 'FrameOfReferenceUID': frame,
          'AcquisitionTime': '100500', 'AcquisitionMatrix': [0, 16, 16, 0], 'InPlanePhaseEncodingDirection': 'ROW',
          'ImageType': ['ORIGINAL', 'PRIMARY', 'OTHER'], **GE}
    _, native = mr_series(tmp_path, slices=20, study=study, description='SAG 3D T1 BRAVO', series_number=3, rows=16,
                          columns=16, fields=t1)
    _, reformat = mr_series(tmp_path, slices=20, study=study, description='AX T1 REFORMAT', series_number=300,
                            rows=16, columns=16, fields=dict(t1, ImageType=['DERIVED', 'SECONDARY', 'REFORMATTED']))
    archive_objects(project, 'S001_20260725.zip', native + reformat)
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', real_dcm2niix) == 0
    assert run_select(project, tmp_path, '--extras') == 0
    out = project / 'Selected/Subjects/S001/20260725'
    assert len(list((out / 'T1').glob('*.nii.gz'))) == 1 and len(list((out / 'OTHER/T1').glob('*.nii.gz'))) == 1
    with (project / 'Selected/selection.csv').open(newline='') as f:
        t1_row = next(r for r in csv.DictReader(f) if r['role'] == 'T1')
    assert (t1_row['outcome'], t1_row['family'], t1_row['series_numbers']) == ('selected', 'T1_3D_IRGRE', '3')


def test_real_converter_select_leaves_the_t1s_reslice_and_overlay_mask_in_niftis(project, tmp_path, real_dcm2niix):
    """0.5.0: the T1 folder holds the scan and its sidecar only. Its overlay mask (_ROI1) and a Siemens XA style
    reslice (no MPR token, so a map linked to the scan, fate selected_derived) stay in Niftis/; the reports say why."""
    study, frame = generate_uid(), generate_uid()
    t1 = {'MRAcquisitionType': '3D', 'ScanningSequence': ['GR'], 'SequenceVariant': ['SS'], 'ScanOptions': ['IR_GEMS'],
          'RepetitionTime': 6.0, 'EchoTime': 2.4, 'InversionTime': 450.0, 'FlipAngle': 13.0, 'FrameOfReferenceUID': frame,
          'AcquisitionTime': '100500', 'AcquisitionMatrix': [0, 16, 16, 0], 'InPlanePhaseEncodingDirection': 'ROW',
          'ImageType': ['ORIGINAL', 'PRIMARY', 'OTHER'], **GE}
    _, native = mr_series(tmp_path, slices=20, study=study, description='SAG 3D T1 BRAVO', series_number=3, rows=16,
                          columns=16, fields=t1, overlay=True)
    reslice_type = ['DERIVED', 'PRIMARY', 'M', 'NONE', 'PARALLEL']
    _, reslice = mr_series(tmp_path, slices=20, study=study, description='AX T1 RESLICE', series_number=301,
                           rows=16, columns=16, fields=dict(t1, ImageType=reslice_type))
    archive_objects(project, 'S001_20260725.zip', native + reslice)
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', real_dcm2niix) == 0
    assert list((project / 'Niftis/Subjects/S001/20260725').rglob('*_ROI1.nii.gz'))
    assert run_select(project, tmp_path) == 0
    out = project / 'Selected/Subjects/S001/20260725'
    assert sorted(p.name.endswith('.nii.gz') for p in (out / 'T1').iterdir()) == [False, True]  # the scan and its .json
    with (project / 'Selected/selection_volumes.csv').open(newline='') as f:
        volumes = {r['series_number']: r for r in csv.DictReader(f)}
    assert (volumes['3']['fate'], volumes['3']['selected_path'].split('/')[0]) == ('selected', 'T1')
    assert (volumes['301']['kind'], volumes['301']['fate'], volumes['301']['export_status'],
            volumes['301']['export_reason']) == ('map', 'selected_derived', 'omitted', 'derived_not_exported')
    omitted = json.loads((out / 'selection.json').read_text())['omitted']
    assert sorted(o['reason'] for o in omitted) == ['companion_not_exported', 'derived_not_exported']


def test_real_converter_duplicate_copies_pass_the_image_check(project, tmp_path, real_dcm2niix):
    """Two series with the same pixel data under different SeriesNumber and SeriesInstanceUID: one acquisition
    saved twice. The copy's AcquisitionTime is 0.5 s later (still one acquisition identity), so dcm2niix writes
    another descrip and the files differ; select reads both, finds the same image and selects the lower series
    (rules revision 4)."""
    study, frame = generate_uid(), generate_uid()
    t1 = {'MRAcquisitionType': '3D', 'ScanningSequence': ['GR'], 'SequenceVariant': ['SS'], 'ScanOptions': ['IR_GEMS'],
          'RepetitionTime': 6.0, 'EchoTime': 2.4, 'InversionTime': 450.0, 'FlipAngle': 13.0, 'FrameOfReferenceUID': frame,
          'AcquisitionTime': '100500', 'AcquisitionMatrix': [0, 16, 16, 0], 'InPlanePhaseEncodingDirection': 'ROW',
          'ImageType': ['ORIGINAL', 'PRIMARY', 'OTHER'], **GE}
    _, native = mr_series(tmp_path, slices=20, study=study, description='SAG 3D T1 BRAVO', series_number=3, rows=16,
                          columns=16, fields=t1)
    _, copy = mr_series(tmp_path, slices=20, study=study, description='SAG 3D T1 BRAVO', series_number=1003,
                        rows=16, columns=16, fields=dict(t1, AcquisitionTime='100500.5'))
    archive_objects(project, 'S001_20260725.zip', native + copy)
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', real_dcm2niix) == 0
    # 0.29.0: 16 x 16 x 20 mm is under every minimum, so both copies are in partial_coverage/T1/; select reads T1.
    files = sorted((project / 'Niftis/Subjects/S001/20260725/partial_coverage/T1').glob('*.nii.gz'))
    assert len(files) == 2 and files[0].read_bytes() != files[1].read_bytes()
    assert run_select(project, tmp_path, '--extras') == 0
    with (project / 'Selected/selection.csv').open(newline='') as f:
        t1_row = next(r for r in csv.DictReader(f) if r['role'] == 'T1')
    assert (t1_row['outcome'], t1_row['decided_by'], t1_row['series_numbers']) == ('selected', 'duplicate_copy', '3')
    assert 'duplicate_copy_tiebreak' in t1_row['warnings'].split(';')
    out = project / 'Selected/Subjects/S001/20260725'
    assert len(list((out / 'T1').glob('*.nii.gz'))) == 1 and len(list((out / 'OTHER/T1').glob('*.nii.gz'))) == 1


def test_real_converter_select_sagittal_3d_t1(project, tmp_path, real_dcm2niix):
    """dcm2niix rotates a sagittal 3D acquisition, so its slices become the first NIfTI axis; the slice count
    check still matches it (real data, 2026-11-19: every sagittal 3D T1 and FLAIR was slice_count_mismatch)."""
    study, series = generate_uid(), generate_uid()
    t1 = {'MRAcquisitionType': '3D', 'ScanningSequence': ['GR'], 'SequenceVariant': ['SS'], 'ScanOptions': ['IR_GEMS'],
          'RepetitionTime': 6.0, 'EchoTime': 2.4, 'InversionTime': 450.0, 'FlipAngle': 13.0,
          'AcquisitionMatrix': [0, 16, 16, 0], 'InPlanePhaseEncodingDirection': 'ROW',
          'ImageType': ['ORIGINAL', 'PRIMARY', 'OTHER'], 'ImageOrientationPatient': [0, 1, 0, 0, 0, -1], **GE}
    objects = [dicom_bytes(tmp_path, value=i + 1, study=study, series=series, slice_index=i, series_number=3,
                           description='SAG 3D T1 BRAVO', rows=16, columns=16,
                           fields=dict(t1, ImagePositionPatient=[float(i), 0.0, 0.0])) for i in range(20)]
    archive_objects(project, 'S001_20260725.zip', objects)
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', real_dcm2niix) == 0
    # 0.29.0: 20 x 16 x 16 mm is under every minimum, so it is in partial_coverage/T1/. Its voxels tie (1 mm), so
    # the sidecar's ImageOrientationPatientDICOM gives the plane: sagittal, its slices along LR.
    [nifti] = (project / 'Niftis/Subjects/S001/20260725/partial_coverage/T1').glob('*.nii.gz')
    assert list(selection_metadata.nifti_header(nifti)[0][1:4]) == [20, 16, 16]  # rotated: slices first
    block = json.loads(nifti.with_name(nifti.name[:-7] + '.json').read_text())['coverage']
    assert (block['coverage_mm'], block['slice_plane'], block['fov_mm']) == ([20.0, 16.0, 16.0], 'sagittal',
                                                                             [16.0, 16.0])
    assert run_select(project, tmp_path) == 0
    with (project / 'Selected/selection.csv').open(newline='') as f:
        t1_row = next(r for r in csv.DictReader(f) if r['role'] == 'T1')
    assert (t1_row['outcome'], t1_row['family'], t1_row['reasons']) == ('selected', 'T1_3D_IRGRE', '')
    with (project / 'Selected/selection_volumes.csv').open(newline='') as f:
        assert next(r for r in csv.DictReader(f) if r['role'] == 'T1')['n_slices'] == '20'


def test_real_converter_select_keeps_the_adc_companion_with_its_dwi(project, tmp_path, real_dcm2niix):
    """The dcm2niix _ADC companion of a GE diffusion series is copied next to its volume, never as a candidate."""
    flags, b_values = [14, 3, 4, 5, 15], [0, 1000, 1000, 1000, 1000]

    def diffusion(v):
        return [((0x0043, 0x1039), 'IS', [b_values[v], 8, 0, 0]), ((0x0019, 0x10BB), 'DS', 0),
                ((0x0019, 0x10BC), 'DS', 0), ((0x0019, 0x10BD), 'DS', 0), ((0x0019, 0x10E0), 'DS', 0),
                ((0x0043, 0x1030), 'SS', flags[v])]

    objects = volumes_of(tmp_path, 5, common=dict(GE, ScanningSequence='EP', SeriesDescription='AX DWI'),
                         private=GE_CREATORS, per_volume=diffusion)
    archive_objects(project, 'S001_20260725.zip', objects)
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', real_dcm2niix) == 0
    run_select(project, tmp_path, '--extras')
    out = project / 'Selected/Subjects/S001/20260725'
    [volume] = [p for p in out.rglob('*.nii.gz') if not p.name.endswith('_ADC.nii.gz')]
    stem = volume.name[:-len('.nii.gz')]
    assert all((volume.parent / (stem + suffix)).exists() for suffix in ('_ADC.nii.gz', '.bval', '.bvec', '.json'))
    assert volume.parent.name == 'DWI' or volume.parent.parent.name == 'OTHER'


# ---- screenshots and secondary captures (0.32.0, test_burned_in_text.py) ---------------------------------------------

def test_real_converter_converts_a_picture_and_no_bids_root_holds_it(tmp_path, real_dcm2niix):
    """dcm2niix converts a secondary capture and a one-image screen save like any series, so the pictures reach
    Niftis/ under the name their description gives them. select marks both and a BIDS root holds neither."""
    from pydicom.uid import MRImageStorage
    from mri_dicom_pipeline.selection import bids
    from test_burned_in_text import DAY, marks, new_project, picture, scans, slices, volumes
    from test_selection import convert_sessions, select
    study, frame = generate_uid(), generate_uid()
    objects = (scans(tmp_path, study, frame, dwi=True) + picture(tmp_path, study, 90, 'ADC', BurnedInAnnotation='YES')
               + picture(tmp_path, study, 92, 'TOF MRA', sop_class=MRImageStorage, size=20,
                         image_type=('DERIVED', 'PRIMARY', 'MIP'), BurnedInAnnotation='YES'))
    project = new_project(tmp_path, ['7831'])
    convert_sessions(project, tmp_path, real_dcm2niix, {f'7831_{DAY}.zip': objects})
    assert marks(project, '7831') == {'3': [], '9': [], '90': ['burned_in_annotation', 'secondary_capture',
                                                                 'screen_save'], '92': ['burned_in_annotation']}
    assert select(project, tmp_path, '--bids', '--publish') in (0, 2)
    found = volumes(project / 'BIDS', '7831')
    assert {'90', '92'} <= set(found)  # both were converted
    for number in ('90', '92'):
        assert 'burned_in_text' in found[number]['warnings'] and found[number]['selected_path'] == ''
    assert all('burned_in_text' not in found[n]['warnings'] for n in set(found) - {'90', '92'})
    pictures = {found[n]['source'] for n in ('90', '92')}
    for path in (project / 'BIDS').glob(f'sub-*/ses-*/{bids.MANIFEST}'):
        manifest = json.loads(path.read_text())
        assert not pictures & {f['source'] for f in manifest['files']}
        assert {o['source'] for o in manifest['omitted'] if o['reason'] == 'burned_in_text'} <= pictures
    assert all(slices(p) > 1 for p in (project / 'BIDS').rglob('*.nii.gz'))


def test_real_converter_and_captures_stored_as_mr_images(tmp_path, real_dcm2niix):
    """dcm2niix converts a workstation's capture that is stored as an MR image, in grey or in colour, like a scan. No
    BIDS root holds it (0.33.2), and the scanner's own maps, projections and colour maps are not marked."""
    from mri_dicom_pipeline.selection import bids
    from test_burned_in_text import CAPTURES, DAY, SCANNER_MAPS, new_project, volumes, with_captures
    from test_selection import convert_sessions, select
    built = with_captures(tmp_path)
    project = new_project(tmp_path, built)
    convert_sessions(project, tmp_path, real_dcm2niix, {f'{code}_{DAY}.zip': o for code, o in built.items()})
    assert select(project, tmp_path, '--bids', '--publish') in (0, 2)
    found = volumes(project / 'BIDS', '7851')
    pictures = {found[str(number)]['source'] for number in CAPTURES}  # every one was converted
    assert {n for n, v in found.items() if 'burned_in_text' in v['warnings']} == {str(number) for number in CAPTURES}
    maps = volumes(project / 'BIDS', '7852')
    assert {str(number) for number in SCANNER_MAPS} <= set(maps)
    assert all('burned_in_text' not in v['warnings'] for v in maps.values())
    held = {f['source'] for path in (project / 'BIDS').glob(f'sub-*/ses-*/{bids.MANIFEST}')
            for f in json.loads(path.read_text())['files']}
    assert held and not pictures & held and {maps[n]['source'] for n in ('20', '21', '22')} <= held


def test_real_converter_and_images_with_a_sign_of_a_capture(tmp_path, real_dcm2niix, monkeypatch, capsys):
    """0.33.3: dcm2niix converts an Enhanced MR image and a photograph like a scan too, and writes no TR, TE or sequence
    for one that has none in its functional groups. Each converted image gets the signs its headers have, and export
    lists those it exports."""
    from test_burned_in_look_at import LISTED, cache_path, convert, exams
    from test_burned_in_text import DAY
    from test_export import report_rows, reports, run_export
    from test_selection import select
    project = convert(tmp_path, monkeypatch, exams(tmp_path), real_dcm2niix)
    assert select(project, tmp_path, '--bids', '--publish') in (0, 2)
    found = {(code, str(v['sidecar']['SeriesNumber'])): ';'.join(v['capture_signs'])
             for code in ('7861', '7862', '7863')
             for v in json.loads(cache_path(project, code).read_text())['volumes']}
    assert {key: signs for key, signs in found.items() if signs and key != ('7863', '90')} == LISTED
    capsys.readouterr()
    assert run_export(tmp_path, project / 'BIDS') == 0
    look = [r for r in report_rows(reports(tmp_path)[0] / 'burned_in.csv') if r['outcome'] == 'look_at']
    assert len(look) >= 3 and all((tmp_path / 'out' / r['export']).is_file() for r in look)
    assert {r['reasons'] for r in look} <= set(LISTED.values())
    assert all(r['visit'] != f'sub-7863/ses-{DAY}' for r in look)
    assert f'Look at before sharing: {len(look)} exported scans have a sign' in capsys.readouterr().out

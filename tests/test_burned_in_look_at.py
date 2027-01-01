"""Images with a sign of a screenshot that is no proof of one (0.33.3): they are exported like any scan, and export
lists them in burned_in.csv for someone to look at before the copy is shared.

A scanner's colour map has pixels for display, a workstation can file a real reformat as made at a workstation, and a
stripped header has neither settings nor a position (burned_in.py), so none of these leaves an image out. Every image
here is made up.
"""
import json

from pydicom.uid import EnhancedMRColorImageStorage, EnhancedMRImageStorage, MRImageStorage, generate_uid
import pytest

from mri_dicom_pipeline import burned_in
from mri_dicom_pipeline.selection import bids, metadata as selection_metadata
from support import dicom_bytes, fake_converter_script
from test_burned_in_text import (CAPTURES, COLOUR, DAY, NO_POSITION, NO_SETTINGS, SCANNER_MAPS, cache_path, header,
                                 mr_images, new_project, picture, scans, volumes)
from test_export import report_rows, reports, run_export
from test_selection import SWI, convert_sessions, select

LEGACY_ENHANCED = '1.2.840.10008.5.1.4.1.1.4.4'
PHOTOGRAPH = '1.2.840.10008.5.1.4.1.1.77.1.4'
OTHER = ['DERIVED', 'SECONDARY', 'OTHER']
FIELDS = ['visit', 'source', 'reasons', 'outcome', 'export']


def image(tmp, study, frame, number, description, sop_class, **fields):
    """One 10 x 10 image of a class other than MR Image Storage, which holds no functional groups."""
    values = dict(StudyDate=DAY, Manufacturer='GE MEDICAL SYSTEMS', FrameOfReferenceUID=frame, ImageType=OTHER,
                  SeriesTime='103000', AcquisitionTime='103000', **fields)
    return [dicom_bytes(tmp, value=7, study=study, sop_class=sop_class, description=description, series_number=number,
                        slice_index=0, rows=10, columns=10,
                        pixel_count=150 if values.get('SamplesPerPixel') == 3 else None, fields=values)]


def exams(tmp):
    """{study code: objects}. 7861: a DWI and three MR images with one sign or none that proves anything. 7862: a DWI
    with images of other classes. 7863: a DWI, its ADC map and scanner's maps without a sign, and a real capture. 7864:
    a DWI and images with an odd header (0.33.4), one of them an Enhanced MR image with settings and no position."""
    built = {}
    study, frame = generate_uid(), generate_uid()
    settings = dict(SWI, ImageType=OTHER)
    built['7861'] = (scans(tmp, study, frame, dwi=True)
                     + mr_images(tmp, study, frame, 90, 'ADC', dict(settings, **COLOUR))
                     + mr_images(tmp, study, frame, 91, 'SWI', dict(settings, ConversionType='WSD',
                                                                    SecondaryCaptureDeviceID='WS1'))
                     + mr_images(tmp, study, frame, 92, 'eADC', dict(NO_SETTINGS, **NO_POSITION, ImageType=OTHER)))
    study, frame = generate_uid(), generate_uid()
    built['7862'] = (scans(tmp, study, frame, dwi=True)
                     + image(tmp, study, frame, 90, 'ADC', EnhancedMRImageStorage, ConversionType='WSD', EchoTime=20.0,
                             RepetitionTime=30.0)
                     + image(tmp, study, frame, 91, 'SWI', EnhancedMRColorImageStorage, **COLOUR)
                     + image(tmp, study, frame, 92, 'SWI MinIP', LEGACY_ENHANCED)
                     + image(tmp, study, frame, 93, 'eADC', PHOTOGRAPH))
    study, frame = generate_uid(), generate_uid()
    built['7863'] = scans(tmp, study, frame, dwi=True, adc=True) + picture(tmp, study, 90, 'eADC') + [
        o for number in (20, 21, 22) for o in mr_images(tmp, study, frame, number, *SCANNER_MAPS[number])]
    study, frame = generate_uid(), generate_uid()
    built['7864'] = (scans(tmp, study, frame, dwi=True)
                     + mr_images(tmp, study, frame, 90, 'ADC', dict(settings, ConversionType='SYN'))
                     + mr_images(tmp, study, frame, 91, 'SWI', dict(settings, Modality='OT'))
                     + mr_images(tmp, study, frame, 92, 'eADC', dict(settings, BitsStored=8, HighBit=7))
                     + image(tmp, study, frame, 93, 'SWI MinIP', EnhancedMRImageStorage, EchoTime=20.0,
                             RepetitionTime=30.0, **NO_POSITION))
    return built


CODES = ('7861', '7862', '7863', '7864')
LISTED = {('7861', '90'): 'display_pixels', ('7861', '91'): 'conversion;capture_device',
          ('7861', '92'): 'no_scan_settings;no_position', ('7862', '90'): 'conversion',
          ('7862', '91'): 'display_pixels;no_scan_settings', ('7862', '92'): 'no_scan_settings',
          ('7862', '93'): 'other_class', ('7864', '90'): 'other_conversion', ('7864', '91'): 'other_modality',
          ('7864', '92'): 'grey_8_bits', ('7864', '93'): 'no_position'}


def convert(tmp, monkeypatch, built, converter=None):
    if converter is None:
        converter = fake_converter_script(tmp / 'fake_converter.py')
        for name in ('FAKE_CONVERTER_DIMS', 'FAKE_CONVERTER_SCANNER'):
            monkeypatch.setenv(name, '1')
    project = new_project(tmp, built)
    convert_sessions(project, tmp, converter, {f'{code}_{DAY}.zip': objects for code, objects in built.items()})
    return project


@pytest.fixture(scope='module')
def project(tmp_path_factory):
    """The four exams, converted and published as a BIDS root. Built once; no test changes it."""
    tmp = tmp_path_factory.mktemp('look_at')
    with pytest.MonkeyPatch.context() as mp:
        found = convert(tmp, mp, exams(tmp))
        assert select(found, tmp, '--bids', '--publish') in (0, 2)
    return found


def sources(project):
    """{(study code, series number): the converted file}."""
    return {(code, number): v['source'] for code in CODES
            for number, v in volumes(project / 'BIDS', code).items()}


# ---- the signs ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('sop_class, fields, signs', [
    (MRImageStorage, {}, set()),
    (MRImageStorage, dict(NO_SETTINGS, **NO_POSITION), {'no_scan_settings', 'no_position'}),
    # Its settings and position are in functional groups, which the header pass does not read.
    (EnhancedMRImageStorage, dict(NO_SETTINGS, **NO_POSITION), set()),
    (EnhancedMRImageStorage, dict(NO_SETTINGS, **NO_POSITION, ConversionType='WSD'), {'conversion'}),
    (EnhancedMRColorImageStorage, dict(COLOUR, **NO_SETTINGS), {'display_pixels'}),
    (LEGACY_ENHANCED, dict(NO_POSITION, SecondaryCaptureDeviceManufacturer='ACME'), {'capture_device'}),
    # An odd header (0.33.4).
    (MRImageStorage, dict(Modality='OT'), {'other_modality'}), (MRImageStorage, dict(Modality=''), {'other_modality'}),
    (EnhancedMRImageStorage, dict(Modality='SC'), {'other_modality'}),
    (MRImageStorage, dict(ConversionType='SYN'), {'other_conversion'}),
    (MRImageStorage, dict(ConversionType='XYZ'), {'other_conversion'}),
    (MRImageStorage, dict(ConversionType=['DV', 'XYZ']), {'conversion', 'other_conversion'}),
    (MRImageStorage, dict(ConversionType=''), set()), (MRImageStorage, dict(ConversionType='WSD'), {'conversion'}),
    (MRImageStorage, dict(BitsStored=8, HighBit=7), {'grey_8_bits'}),
    (EnhancedMRImageStorage, dict(BitsStored=6, HighBit=5), {'grey_8_bits'}),
    (MRImageStorage, dict(BitsStored=12, HighBit=11), set()),
    (MRImageStorage, dict(BitsAllocated=8, BitsStored=8, HighBit=7), {'display_pixels'}),
])
def test_the_signs_of_an_image_by_its_class(tmp_path, sop_class, fields, signs):
    ds = header(tmp_path, sop_class, **fields)
    assert burned_in.capture_signs(ds) == signs and burned_in.dataset_reasons(ds) == set()


def test_an_odd_header_never_marks_an_image(tmp_path):
    """The signs of 0.33.4 only list an image, even all three together and next to one of the four things that mark in
    twos: what is left out of a BIDS root is what 0.33.3 left out."""
    odd = dict(Modality='OT', ConversionType='SYN', BitsStored=8, HighBit=7)
    for fields in ({}, NO_SETTINGS, NO_POSITION, dict(SecondaryCaptureDeviceID='WS1')):
        ds = header(tmp_path, **dict(odd, **fields))
        assert set(burned_in.ODD_SIGNS) < burned_in.capture_signs(ds) | {'no_position'}
        assert burned_in.dataset_reasons(ds) == set()
    marked = header(tmp_path, **dict(odd, SecondaryCaptureDeviceID='WS1', **NO_SETTINGS))
    assert burned_in.dataset_reasons(marked) == {'workstation_capture'}


@pytest.mark.parametrize('classes, signs, sidecar, expected', [
    ([MRImageStorage], [], {}, []),
    ([MRImageStorage], ['no_position', 'conversion'], {}, ['conversion', 'no_position']),
    ([EnhancedMRImageStorage], [], {'RepetitionTime': 2.0, 'EchoTime': 0.03}, []),
    ([EnhancedMRImageStorage], [], {'ScanningSequence': 'GR'}, []),
    ([EnhancedMRImageStorage], [], {'EchoTime': 0, 'ScanningSequence': 'RM'}, ['no_scan_settings']),
    ([EnhancedMRImageStorage], ['display_pixels'], {}, ['display_pixels', 'no_scan_settings']),
    ([PHOTOGRAPH], [], {}, ['other_class']), ([MRImageStorage, PHOTOGRAPH], [], {}, ['other_class']),
])
def test_the_signs_of_a_converted_volume(classes, signs, sidecar, expected):
    row = {'sop_classes': [str(c) for c in classes]}
    assert burned_in.volume_signs(row, signs, sidecar) == expected
    # Of an Enhanced MR image the converter's orientation is all there is to go by (0.33.4); an MR image has its own.
    enhanced = EnhancedMRImageStorage in classes
    assert set(burned_in.volume_signs(row, signs, sidecar, oriented=False)) == set(expected) | (
        {'no_position'} if enhanced else set())


# ---- select ---------------------------------------------------------------------------------------------------------

def test_the_manifest_names_the_signs_of_an_image_and_nothing_else_changes(project):
    """The signs are in the manifest of a BIDS visit, on the image's own entry. No role, warning or name changes."""
    named = {}
    for path in (project / 'BIDS').glob(f'sub-*/ses-*/{bids.MANIFEST}'):
        manifest = json.loads(path.read_text())
        assert manifest['exporter_revision'] == bids.EXPORTER_REVISION == 6
        named |= {f['source']: ';'.join(f['capture_signs']) for f in manifest['files'] if 'capture_signs' in f}
    where = sources(project)
    assert named == {where[key]: signs for key, signs in LISTED.items()}
    for code in ('7861', '7862', '7864'):
        for number, v in volumes(project / 'BIDS', code).items():
            assert 'burned_in' not in v['warnings'] and (int(number) < 90 or v['selected_path'])


def test_a_visit_of_0_33_3_has_its_headers_read_once_more(tmp_path, monkeypatch):
    """The header cache keeps the signs it found and no header values, so the signs that 0.33.4 adds need the headers
    again: once, whatever release wrote the entry. The next select reads none."""
    import pydicom
    built = exams(tmp_path)
    project = convert(tmp_path, monkeypatch, {'7864': built['7864']})
    with monkeypatch.context() as mp:
        mp.setattr(selection_metadata, 'CACHE_VERSION', 4)
        mp.setattr(burned_in, 'ODD_SIGNS', ())
        original = burned_in.capture_signs
        mp.setattr(burned_in, 'capture_signs', lambda ds: original(ds) - {'other_conversion', 'grey_8_bits',
                                                                         'other_modality'})
        assert select(project, tmp_path, '--bids', '--publish') in (0, 2)
    path = project / f'BIDS/sub-7864/ses-{DAY}/{bids.MANIFEST}'
    before = [f.get('capture_signs') for f in json.loads(path.read_text())['files']]
    assert not any('other_modality' in signs for signs in before if signs)
    read, dcmread = [], pydicom.dcmread
    monkeypatch.setattr(pydicom, 'dcmread', lambda file, *a, **k: read.append(str(file)) or dcmread(file, *a, **k))
    assert select(project, tmp_path, '--bids', '--publish') in (0, 2)
    assert read
    named = {';'.join(f['capture_signs']) for f in json.loads(path.read_text())['files'] if 'capture_signs' in f}
    assert named == {signs for (code, _), signs in LISTED.items() if code == '7864'}
    entry = json.loads(cache_path(project, '7864').read_text())
    assert entry['cache_version'] == 6 and entry['burned_in']['revision'] == selection_metadata.BURNED_IN == 4
    read.clear()
    assert select(project, tmp_path, '--bids', '--publish') in (0, 2)
    assert not read


# ---- export ---------------------------------------------------------------------------------------------------------

def test_export_lists_the_images_to_look_at_and_exports_them(project, tmp_path, capsys):
    capsys.readouterr()
    assert run_export(tmp_path, project / 'BIDS') == 0
    console = capsys.readouterr().out
    assert ('Look at before sharing: 11 exported scans have a sign of a screenshot or another capture in their headers, '
            'which a real scan can have too; burned_in.csv in the private report names them (outcome look_at)'
            ) in console
    assert '7861' not in console.replace(str(tmp_path), '')
    report = reports(tmp_path)[0]
    listed = report_rows(report / 'burned_in.csv')
    assert list(listed[0]) == FIELDS
    where = sources(project)
    look = {r['source']: r for r in listed if r['outcome'] == 'look_at'}
    assert {source: r['reasons'] for source, r in look.items()} == {where[key]: s for key, s in LISTED.items()}
    # Each is in the export, under the name the row gives.
    exported = {r['export'] for r in report_rows(report / 'files.csv')}
    for r in look.values():
        assert r['export'] in exported and (tmp_path / 'out' / r['export']).is_file()
        assert r['visit'] == f"sub-{r['source'].split('/')[1]}/ses-{DAY}"
    # The marked picture is left out as before; the scanner's own maps are exported and not listed.
    assert [(r['source'], r['reasons'], r['export']) for r in listed if r['outcome'] == 'left_out'] == [
        (where[('7863', '90')], 'secondary_capture;screen_save', '')]
    assert len(listed) == 12 and sum('sub-7863' in name and name.endswith('.nii.gz') for name in exported) == 6
    assert json.loads((report / 'options.json').read_text())['counts']['look_at'] == 11
    log = (report / 'export.log').read_text()
    assert log.count('LOOK AT sub-') == 11


def test_the_list_gives_the_name_in_a_renumbered_export(project, tmp_path):
    assert run_export(tmp_path, project / 'BIDS', '--renumber', '--key', tmp_path / 'key.csv') == 0
    look = [r for r in report_rows(reports(tmp_path)[0] / 'burned_in.csv') if r['outcome'] == 'look_at']
    assert len(look) == 11
    assert all((tmp_path / 'out' / r['export']).is_file() and '786' not in r['export'] for r in look)


def test_a_listed_image_can_be_left_out_of_the_next_export(project, tmp_path, capsys):
    """What the guide says to do with one that shows text: list its name with --withhold and export again. A scan is
    withheld by its content, which the stand-in for dcm2niix makes the same for this visit's three."""
    assert run_export(tmp_path, project / 'BIDS') == 0
    first = reports(tmp_path)[0]
    name = next(r['export'] for r in report_rows(first / 'burned_in.csv')
                if r['reasons'] == 'conversion;capture_device')
    (tmp_path / 'out').rename(tmp_path / 'not_shared')
    rejected = tmp_path / 'rejected.csv'
    rejected.write_text(f'export_name\n{name}\n')
    run = json.loads((first / 'options.json').read_text())['run_id']
    capsys.readouterr()
    assert run_export(tmp_path, project / 'BIDS', '--withhold', rejected, '--withhold-run', run) == 0
    second = next(r for r in reports(tmp_path) if r != first)
    assert 'Look at before sharing: 8 exported scans have a sign' in capsys.readouterr().out
    assert name not in {r['export'] for r in report_rows(second / 'burned_in.csv')}
    assert not (tmp_path / 'out' / name).exists()
    assert (name, 'withheld_at_qc') in {(r['export'], r['reason']) for r in report_rows(second / 'omitted.csv')}


def test_a_dry_run_counts_them_and_an_export_without_one_says_nothing(project, tmp_path, monkeypatch, capsys):
    capsys.readouterr()
    assert run_export(tmp_path, project / 'BIDS', '--dry-run') == 0
    console = capsys.readouterr().out
    assert 'Look at before sharing: 11 exported scans have a sign' in console and 'burned_in.csv' not in console
    subjects = tmp_path / 'subjects.csv'
    subjects.write_text('subject_id\n7863\n')
    assert run_export(tmp_path, project / 'BIDS', '--subjects', subjects) == 0
    assert 'Look at before sharing' not in capsys.readouterr().out
    assert [r['outcome'] for r in report_rows(reports(tmp_path)[0] / 'burned_in.csv')] == ['left_out']


def test_a_marked_picture_is_never_only_listed(tmp_path):
    """Every capture that is left out of a BIDS root has a reason of its own; a sign alone never gives one."""
    for name, fields in CAPTURES.values():
        assert burned_in.dataset_reasons(header(tmp_path, **dict(NO_SETTINGS, **fields)))
    assert set(burned_in.SIGNS) & set(burned_in.REASONS) == set()

"""Scans that may hold burned-in text (0.32.0): screenshots, secondary captures and scanned documents, and since 0.33.2
a workstation's captures that are stored as MR images.

prepare marks a series from its headers (burned_in.py), select warns on every marked volume and leaves it out of a
BIDS root, and export refuses a root that was published before that check. The pictures here are synthetic image
objects with made-up header values, described like maps ("ADC", "SWI", "TOF MRA") as real screen saves can be; no
pixel is read anywhere, and every code and date is made up.
"""
import contextlib
import gzip
import json
from pathlib import Path
import shutil
import struct

from pydicom.uid import MRImageStorage, generate_uid
import pytest

from mri_dicom_pipeline import burned_in, prepare, receipts
from mri_dicom_pipeline.export import source
from mri_dicom_pipeline.selection import bids, metadata as selection_metadata
from support import archive_objects, call, dicom_bytes, fake_converter_script, mr_series, state
from test_bids_export import DWI_READOUT
from test_export import report_rows, reports, run_export
from test_selection import DWI, SWI, T1, T2, TEST_PROFILE, convert_sessions, old_release, rows, select, series, tree

SECONDARY_CAPTURE = '1.2.840.10008.5.1.4.1.1.7'
DAY = '20260725'
RELEASE_0_29_0 = 'a242ff4'  # main after PR #39, the last 0.29.0: no source hashes in an export's report
SCREEN_SAVE = ('DERIVED', 'SECONDARY', 'SCREEN SAVE')
ADC_MAP = dict({k: v for k, v in DWI.items() if k != 'ImageComments'},
               ImageType=['DERIVED', 'PRIMARY', 'DIFFUSION', 'ADC'])


def picture(tmp, study, number, description, sop_class=SECONDARY_CAPTURE, image_type=SCREEN_SAVE, size=16, **fields):
    """One small square image object without slice geometry, as a screen save or a scanned form is stored: a
    secondary capture unless sop_class says otherwise."""
    values = {'Manufacturer': 'GE MEDICAL SYSTEMS', 'StudyDate': DAY, **fields}
    if image_type:
        values['ImageType'] = list(image_type)
    return [dicom_bytes(tmp, value=7, study=study, sop_class=sop_class, description=description,
                        series_number=number, rows=size, columns=size, fields=values)]


def scans(tmp, study, frame, dwi=False, adc=False):
    """A 3D T1 and, when asked, a DWI and the scanner's own ADC map of it."""
    objects = series(tmp, study, frame, 3, 'SAG 3D T1 BRAVO', '100500', dict(T1, StudyDate=DAY))
    if dwi:
        objects += series(tmp, study, frame, 9, 'AX DWI', '102000', dict(DWI_READOUT, StudyDate=DAY))
    if adc:
        objects += series(tmp, study, frame, 10, 'ADC', '102000', dict(ADC_MAP, StudyDate=DAY))
    return objects


def exams(tmp):
    """{study code: objects}. 7801: a DWI and a screen save named ADC after it. 7802: no DWI; captures named ADC,
    SWI, TOF MRA (a projection) and MRV. 7803: an MR image object whose only mark is BurnedInAnnotation. 7804: a
    scanned form, and a GE screen save stored as an MR image. 7805: no picture, and a real ADC map."""
    built = {}
    study, frame = generate_uid(), generate_uid()
    built['7801'] = scans(tmp, study, frame, dwi=True) + picture(tmp, study, 90, 'ADC', BurnedInAnnotation='YES')
    study, frame = generate_uid(), generate_uid()
    built['7802'] = (scans(tmp, study, frame) + picture(tmp, study, 90, 'ADC') + picture(tmp, study, 91, 'SWI')
                     + picture(tmp, study, 92, 'TOF MRA', image_type=('DERIVED', 'SECONDARY', 'MIP'))
                     + picture(tmp, study, 93, 'MRV', image_type=None))
    study, frame = generate_uid(), generate_uid()
    built['7803'] = scans(tmp, study, frame) + picture(tmp, study, 90, 'ADC', sop_class=MRImageStorage,
                                                       image_type=('DERIVED', 'PRIMARY', 'ADC'),
                                                       BurnedInAnnotation='YES')
    study, frame = generate_uid(), generate_uid()
    built['7804'] = (scans(tmp, study, frame)
                     + picture(tmp, study, 90, 'eADC', image_type=('ORIGINAL', 'SECONDARY'), ConversionType='SD',
                               Modality='OT')
                     + picture(tmp, study, 91, 'SWI MinIP', sop_class=MRImageStorage))
    study, frame = generate_uid(), generate_uid()
    built['7805'] = scans(tmp, study, frame, dwi=True, adc=True)
    return built


def new_project(tmp, codes):
    project = tmp / 'project'
    project.mkdir()
    (project / 'sessions.csv').write_text('subject_id,scan_date\n' + ''.join(f'{code},{DAY}\n' for code in codes))
    return project


@pytest.fixture(scope='module')
def screened(tmp_path_factory):
    """A project with the five exams, prepared, converted and published as a BIDS root. Built once per module."""
    tmp = tmp_path_factory.mktemp('burned_in')
    built = exams(tmp)
    project = new_project(tmp, built)
    with pytest.MonkeyPatch.context() as mp:
        for name in ('FAKE_CONVERTER_DIMS', 'FAKE_CONVERTER_SCANNER'):
            mp.setenv(name, '1')
        convert_sessions(project, tmp, fake_converter_script(tmp / 'fake_converter.py'),
                         {f'{code}_{DAY}.zip': objects for code, objects in built.items()})
        assert select(project, tmp, '--bids', '--publish') == 0
    return project


def slices(path):
    with gzip.open(path, 'rb') as f:
        return struct.unpack_from('<8h', f.read(352), 40)[3]


def inventory_path(project, code):
    return project / 'DicomExtracted/Subjects' / code / DAY / receipts.INVENTORY


def marks(project, code):
    """{series number: its marks} of a prepared session's inventory."""
    series = json.loads(inventory_path(project, code).read_text())['series']
    return {row['series_number']: row['burned_in'] for row in series}


def volumes(root, code):
    return {v['series_number']: v for v in rows(root / 'selection_volumes.csv') if v['subject_id'] == code}


# ---- the header facts -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize('facts, reasons', [
    (dict(sop_class=MRImageStorage), []),
    (dict(sop_class=MRImageStorage, annotation='NO'), []),
    (dict(sop_class=MRImageStorage, annotation='YES'), ['burned_in_annotation']),
    (dict(sop_class=MRImageStorage, annotation=' yes '), ['burned_in_annotation']),
    (dict(sop_class=SECONDARY_CAPTURE), ['secondary_capture']),
    (dict(sop_class='1.2.840.10008.5.1.4.1.1.7.4'), ['secondary_capture']),
    (dict(sop_class=MRImageStorage, image_type=['DERIVED', 'SECONDARY', 'SCREEN SAVE']), ['screen_save']),
    (dict(sop_class=MRImageStorage, image_type='DERIVED\\SECONDARY\\SCREEN_SAVE'), ['screen_save']),
    (dict(sop_class=MRImageStorage, image_type=['ORIGINAL', 'SECONDARY', 'Screenshot']), ['screen_save']),
    (dict(sop_class=MRImageStorage, image_type=['DERIVED', 'SECONDARY', 'SCREEN']), ['screen_save']),  # 0.33.2
    (dict(sop_class=MRImageStorage, image_type=['DERIVED', 'SECONDARY', 'CAPTURE']), ['screen_save']),
    (dict(sop_class=MRImageStorage, image_type=['DERIVED', 'SECONDARY CAPTURE']), ['screen_save']),
    (dict(sop_class=MRImageStorage, conversion_type='SD'), ['scanned_document']),
    (dict(sop_class=MRImageStorage, conversion_type='WSD'), []),
    (dict(sop_class=MRImageStorage, modality='DOC'), ['scanned_document']),
    (dict(sop_class='1.2.840.10008.5.1.4.1.1.104.1'), ['scanned_document']),
    (dict(sop_class=SECONDARY_CAPTURE, annotation='YES', image_type=SCREEN_SAVE, conversion_type='SI'),
     ['burned_in_annotation', 'secondary_capture', 'screen_save', 'scanned_document']),
    # The scanners' own reformats, projections and maps say SECONDARY too: that alone marks nothing.
    (dict(sop_class=MRImageStorage, image_type=['DERIVED', 'SECONDARY', 'REFORMATTED', 'AVERAGE']), []),
    (dict(sop_class=MRImageStorage, image_type=['DERIVED', 'SECONDARY', 'MIP']), []),
    (dict(sop_class=MRImageStorage, image_type=['DERIVED', 'SECONDARY', 'ADC']), []),
])
def test_a_series_is_marked_from_its_header_facts(facts, reasons):
    assert burned_in.ordered(burned_in.object_reasons(**facts)) == reasons


COLOUR = dict(SamplesPerPixel=3, PhotometricInterpretation='RGB', PlanarConfiguration=0, BitsAllocated=8, BitsStored=8,
              HighBit=7)
NO_SETTINGS = dict(ScanningSequence=None, RepetitionTime=None, EchoTime=None)
NO_POSITION = dict(ImagePositionPatient=None, ImageOrientationPatient=None)


def header(tmp, sop_class=MRImageStorage, **fields):
    """An MR image of a slice with its position and scan settings, changed by fields (None removes one), as a header
    pass reads it."""
    import io
    import pydicom
    values = dict(ScanningSequence=['EP', 'SE'], RepetitionTime=8000.0, EchoTime=85.0,
                  ImageType=['DERIVED', 'SECONDARY', 'OTHER'])
    data = dicom_bytes(tmp, sop_class=sop_class, slice_index=3, fields=dict(values, **fields))
    return pydicom.dcmread(io.BytesIO(data), stop_before_pixels=True, specific_tags=list(burned_in.TAGS))


@pytest.mark.parametrize('fields', [
    dict(NO_SETTINGS, ConversionType='WSD'), dict(NO_POSITION, ConversionType='WSD'),
    dict(NO_SETTINGS, **NO_POSITION, ConversionType='WSD'), dict(NO_SETTINGS, ConversionType='DRW'),
    dict(NO_SETTINGS, ScanningSequence='', RepetitionTime='', EchoTime='', ConversionType='DV'),
    dict(COLOUR, **NO_SETTINGS), dict(COLOUR, **NO_POSITION), dict(COLOUR, ConversionType='WSD'),
    dict(NO_SETTINGS, BitsAllocated=8, BitsStored=8, HighBit=7),
    dict(NO_SETTINGS, PhotometricInterpretation='PALETTE COLOR'),
    # The tags of a secondary capture's equipment say where it was made, as ConversionType does.
    dict(NO_SETTINGS, SecondaryCaptureDeviceManufacturer='ACME'), dict(NO_POSITION, SecondaryCaptureDeviceID='WS1'),
    dict(NO_SETTINGS, **NO_POSITION, SecondaryCaptureDeviceManufacturerModelName='Viewer'),
    dict(NO_SETTINGS, SecondaryCaptureDeviceSoftwareVersions='1.0'), dict(COLOUR, DateOfSecondaryCapture=DAY),
    dict(NO_POSITION, TimeOfSecondaryCapture='101500'), dict(NO_SETTINGS, HardcopyDeviceManufacturer='ACME'),
    # A TR and TE of 0 and research mode are no scan settings.
    dict(COLOUR, ScanningSequence=None, RepetitionTime=0, EchoTime=0),
    dict(COLOUR, ScanningSequence='RM', RepetitionTime='0.0', EchoTime=''),
    dict(ConversionType='WSD', ScanningSequence='RM', RepetitionTime=None, EchoTime=None),
], ids=lambda fields: '-'.join(sorted(fields)))
def test_a_capture_stored_as_an_mr_image_is_marked(tmp_path, fields):
    """Two signs together: made at a workstation or pixels for display, and one more."""
    assert burned_in.dataset_reasons(header(tmp_path, **fields)) == {'workstation_capture'}


@pytest.mark.parametrize('fields', [
    dict(ImageType=['ORIGINAL', 'PRIMARY', 'M', 'ND']),
    # What scanners and their makers' workstations derive: grey, with the source scan's settings and a position.
    dict(ImageType=['DERIVED', 'PRIMARY', 'DIFFUSION', 'ADC']), dict(ImageType=['DERIVED', 'SECONDARY', 'ADC']),
    dict(ImageType=['ORIGINAL', 'PRIMARY', 'M', 'SWI']), dict(ImageType=['DERIVED', 'SECONDARY', 'MIP']),
    dict(ImageType=['DERIVED', 'SECONDARY', 'REFORMATTED', 'AVERAGE']), dict(ImageType=['DERIVED', 'SECONDARY', 'MPR']),
    # One sign alone is no proof: a scanner's colour map, a workstation's real reformat, a stripped header.
    dict(COLOUR, ImageType=['DERIVED', 'PRIMARY', 'DIFFUSION', 'FA']), dict(ConversionType='WSD'),
    dict(BitsAllocated=8, BitsStored=8, HighBit=7), dict(NO_SETTINGS), dict(NO_SETTINGS, **NO_POSITION),
    # One setting is enough to be a scan's, a synthetic image can be a map, and an unknown or empty type says nothing.
    dict(ScanningSequence=None, RepetitionTime=None, ConversionType='WSD'), dict(NO_SETTINGS, ConversionType='SYN'),
    dict(NO_SETTINGS, ConversionType=''), dict(NO_SETTINGS, ConversionType='XYZ'),
    # Research mode with a TR, a sequence with neither time, and a capture device: each alone, or saying the same as the
    # ConversionType. An empty device tag says nothing.
    dict(COLOUR, ScanningSequence='RM', EchoTime=None), dict(COLOUR, RepetitionTime=0, EchoTime=0),
    dict(ConversionType='WSD', ScanningSequence='RM', RepetitionTime=0), dict(ScanningSequence='RM'),
    dict(SecondaryCaptureDeviceManufacturer='ACME'), dict(ConversionType='WSD', SecondaryCaptureDeviceID='WS1'),
    dict(NO_SETTINGS, SecondaryCaptureDeviceManufacturer='', SecondaryCaptureDeviceID=''),
], ids=str)
def test_real_scans_and_scanner_maps_are_not_marked(tmp_path, fields):
    assert burned_in.dataset_reasons(header(tmp_path, **fields)) == set()


def test_only_ordinary_mr_images_are_judged_by_these_signs(tmp_path):
    """An enhanced MR object keeps its settings and positions in other places, so their absence says nothing."""
    from pydicom.uid import EnhancedMRImageStorage
    ds = header(tmp_path, EnhancedMRImageStorage, **NO_SETTINGS, **NO_POSITION, ConversionType='WSD')
    assert burned_in.dataset_reasons(ds) == set()


def test_no_public_mr_image_of_a_scanner_has_a_sign():
    """Real headers: those of the MR images that come with pydicom as its test files."""
    import pydicom
    import pydicom.data
    seen = 0
    for path in sorted((Path(pydicom.data.__file__).parent / 'test_files').rglob('*')):
        if not path.is_file():
            continue
        try:
            ds = pydicom.dcmread(path, stop_before_pixels=True)
        except Exception:  # noqa: BLE001 - some are broken on purpose, and some are no DICOM
            continue
        if ds.get('SOPClassUID') == MRImageStorage:
            seen += 1
            assert burned_in.capture_signs(ds) == set(), path
    assert seen


def test_a_malformed_number_fails_no_header_pass(tmp_path):
    """The settings are only looked for, never decoded: text where a number belongs still counts as a setting."""
    from pydicom.dataelem import RawDataElement
    from pydicom.tag import Tag
    ds = header(tmp_path, ConversionType='WSD', **NO_SETTINGS)
    ds[Tag('EchoTime')] = RawDataElement(Tag('EchoTime'), 'DS', 4, b'abcd', 0, False, True)
    assert burned_in.dataset_reasons(ds) == set()


def test_an_older_inventory_is_marked_by_its_object_classes():
    """An inventory written before 0.32.0 lists each series' classes and no marks: a secondary capture is found, and
    the inventory says that the tag was not read. One of 0.32.0 to 0.33.1 has marks and no revision: they are used,
    and count as not all read."""
    old = {'series': [{'series_key': 'a', 'sop_classes': [MRImageStorage]},
                      {'series_key': 'b', 'sop_classes': [SECONDARY_CAPTURE]}]}
    assert burned_in.inventory_marks(old) == ({'a': [], 'b': ['secondary_capture']}, False)
    new = {'series': [{'series_key': 'a', 'sop_classes': [MRImageStorage], 'burned_in': ['burned_in_annotation']},
                      {'series_key': 'b', 'sop_classes': [SECONDARY_CAPTURE], 'burned_in': []}]}
    assert burned_in.inventory_marks(new)[1] is False
    assert burned_in.inventory_marks(new, {'a': []})[1] is True
    new['burned_in_revision'] = burned_in.REVISION
    found, tag_read = burned_in.inventory_marks(new)
    assert tag_read and found == {'a': ['burned_in_annotation'], 'b': ['secondary_capture']}
    # A converted volume whose series the inventory does not have can't be checked, so it is marked.
    assert burned_in.volume_reasons(found, 'c') == ['source_series_unknown']
    assert burned_in.volume_reasons(found, 'b', ['DERIVED', 'SECONDARY', 'SCREEN SAVE']) == ['secondary_capture',
                                                                                              'screen_save']
    assert burned_in.volume_reasons({'a': []}, 'a', ['ORIGINAL', 'PRIMARY', 'M']) == []


# ---- prepare --------------------------------------------------------------------------------------------------------

def test_prepare_marks_each_series_in_its_inventory(screened):
    assert marks(screened, '7801') == {'3': [], '9': [], '90': ['burned_in_annotation', 'secondary_capture',
                                                                 'screen_save']}
    assert marks(screened, '7802') == {'3': [], '90': ['secondary_capture', 'screen_save'],
                                       '91': ['secondary_capture', 'screen_save'], '92': ['secondary_capture'],
                                       '93': ['secondary_capture']}
    assert marks(screened, '7803') == {'3': [], '90': ['burned_in_annotation']}
    assert marks(screened, '7804') == {'3': [], '90': ['secondary_capture', 'scanned_document'], '91': ['screen_save']}
    assert marks(screened, '7805') == {'3': [], '9': [], '10': []}


def test_prepare_counts_the_marked_series_in_its_note():
    assert prepare.burned_in_note({'series': [{'burned_in': []}, {}]}) == ''
    assert prepare.burned_in_note({'series': [{'burned_in': ['screen_save']}]}) == (
        '; 1 series marked as a screenshot, secondary capture or scanned document (may hold burned-in text; never '
        'exported)')
    assert '; 2 series marked as screenshots, secondary captures or scanned documents' in prepare.burned_in_note(
        {'series': [{'burned_in': ['screen_save']}, {'burned_in': ['secondary_capture']}, {'burned_in': []}]})


def test_the_prepared_note_names_no_series(screened):
    log = (screened / 'Reports/pipeline.log').read_text()
    line = next(text for text in log.splitlines() if 'PREPARED 7802' in text or ('7802' in text and 'DICOMs' in text))
    assert '4 series marked as screenshots, secondary captures or scanned documents' in line
    assert 'TOF' not in line and 'MRV' not in line


# ---- select ---------------------------------------------------------------------------------------------------------

def test_select_warns_on_every_marked_volume_and_keeps_it_out_of_the_bids_root(screened):
    root = screened / 'BIDS'
    expected = {'7801': {'90'}, '7802': {'90', '91', '92', '93'}, '7803': {'90'}, '7804': {'90', '91'}, '7805': set()}
    for code, numbers in expected.items():
        found = volumes(root, code)
        assert {n for n, v in found.items() if 'burned_in_text' in v['warnings']} == numbers
        for number in numbers:
            v = found[number]
            # What select decided is unchanged: the picture named like a map was selected or kept as one.
            if v['fate'] in ('selected', 'selected_derived', 'kept'):
                assert (v['export_status'], v['export_reason'], v['selected_path']) == ('omitted', 'burned_in_text', '')
            else:
                assert v['selected_path'] == ''
    # The leak this closes: each of these was published as a map of that name until 0.32.0.
    assert {(code, n): volumes(root, code)[n]['fate'] for code, n in (
        ('7801', '90'), ('7802', '90'), ('7802', '91'), ('7802', '92'), ('7802', '93'), ('7803', '90'))} == {
        ('7801', '90'): 'selected_derived', ('7802', '90'): 'selected_derived', ('7802', '91'): 'selected_derived',
        ('7802', '92'): 'kept', ('7802', '93'): 'kept', ('7803', '90'): 'selected_derived'}
    # No picture is in the root: every image there is a 10-slice scan.
    images = [p for p in root.rglob('*.nii.gz')]
    assert images and {slices(p) for p in images} == {10}
    # The real map of 7805 is where it was.
    assert (root / f'sub-7805/ses-{DAY}/dwi/sub-7805_ses-{DAY}_ADC.nii.gz').is_file()
    assert not list(root.glob('sub-780[1-4]/**/*ADC*')) and not list(root.rglob('*angio*'))


def test_the_role_row_of_a_selected_picture_carries_the_warning(screened):
    decided = {(r['subject_id'], r['role']): r for r in rows(screened / 'BIDS/selection.csv')}
    assert 'burned_in_text' in decided[('7801', 'ADC')]['warnings']
    assert 'burned_in_text' in decided[('7802', 'SWI')]['warnings']
    assert 'burned_in_text' not in decided[('7805', 'ADC')]['warnings']
    assert 'burned_in_text' not in decided[('7801', 'T1')]['warnings']


def test_the_bids_manifest_lists_what_was_left_out_and_how_it_was_checked(screened):
    manifest = json.loads((screened / f'BIDS/sub-7802/ses-{DAY}' / bids.MANIFEST).read_text())
    assert (manifest['exporter_revision'], manifest['burned_in_check']) == (6, 'annotation_tag')
    left = {item['source'].split('/')[3]: item['burned_in'] for item in manifest['omitted']
            if item['reason'] == 'burned_in_text'}
    assert left == {'ADC': ['secondary_capture', 'screen_save'], 'SWI': ['secondary_capture', 'screen_save'],
                    'MRA': ['secondary_capture'], 'MRV': ['secondary_capture']}
    assert [f['path'] for f in manifest['files'] if 'status' in f] == [f'anat/sub-7802_ses-{DAY}_T1w.nii.gz']
    assert json.loads((screened / 'BIDS' / bids.MARKER).read_text())['exporter_revision'] == 6


def test_select_says_how_many_scans_are_marked(screened):
    log = (screened / 'Reports/pipeline.log').read_text()
    assert ('Burned-in text: 8 converted scan(s) in 4 visit(s) are marked as screenshots, secondary captures or '
            'scanned documents (warning burned_in_text in selection_volumes.csv); the BIDS plans leave out the 8 that '
            'a selection would bring') in log
    assert 'prepared before 0.32.0' not in log


def test_the_default_layout_keeps_its_folders_and_warns(screened, tmp_path, monkeypatch):
    """select without --bids decides and copies as before: the warning is on the rows, so the picture can be found."""
    monkeypatch.setenv('FAKE_CONVERTER_DIMS', '1')
    out = tmp_path / 'Selected'
    assert select(screened, tmp_path, '--publish', '--output-root', out) == 0
    v = volumes(out, '7801')['90']
    assert (v['fate'], 'burned_in_text' in v['warnings']) == ('selected_derived', True)
    assert v['selected_path'].startswith('ADC/') and (out / 'Subjects/7801' / DAY / v['selected_path']).is_file()


# ---- export ---------------------------------------------------------------------------------------------------------

def test_export_shares_no_marked_scan_and_lists_them_in_its_private_report(screened, tmp_path, capsys):
    capsys.readouterr()
    assert run_export(tmp_path, screened / 'BIDS') == 0
    console = capsys.readouterr().out
    assert ('Not exported: 8 scans that may hold burned-in text (screenshots, secondary captures or scanned '
            'documents); select left them out of the BIDS root') in console
    assert 'prepared before 0.32.0' not in console
    out = tmp_path / 'out'
    images = sorted(p.relative_to(out).as_posix() for p in out.rglob('*.nii.gz'))
    assert {slices(out / p) for p in images} == {10}
    assert [p for p in images if 'ADC' in p] == ['sub-7805/ses-01/dwi/sub-7805_ses-01_ADC.nii.gz']
    report = reports(tmp_path)[0]
    listed = report_rows(report / 'burned_in.csv')
    assert len(listed) == 8 and {r['visit'] for r in listed} == {f'sub-{code}/ses-{DAY}' for code in (
        '7801', '7802', '7803', '7804')}
    by_visit = {(r['visit'][4:8], r['source'].split('/')[3]): r['reasons'] for r in listed}
    assert by_visit[('7801', 'ADC')] == 'burned_in_annotation;secondary_capture;screen_save'
    assert by_visit[('7803', 'ADC')] == 'burned_in_annotation'
    assert by_visit[('7804', 'EADC')] == 'secondary_capture;scanned_document'
    assert by_visit[('7804', 'SWI_MINIP')] == 'screen_save'
    assert 'NOT IN THE BIDS ROOT sub-7801' in (report / 'export.log').read_text()
    # The console names no scan, code or date.
    assert '7801' not in console.replace(str(tmp_path), '') and DAY not in console.replace(str(tmp_path), '')


def test_a_dry_run_counts_the_marked_scans(screened, tmp_path, capsys):
    capsys.readouterr()
    assert run_export(tmp_path, screened / 'BIDS', '--dry-run') == 0
    assert 'Not exported: 8 scans that may hold burned-in text' in capsys.readouterr().out
    assert not (tmp_path / 'out').exists() and not (tmp_path / 'Reports').exists()


def rewrite_manifest(visit, change):
    """Change a published visit's manifest as an older select would have written it, with its receipt's digest."""
    import hashlib
    path = visit / bids.MANIFEST
    manifest = json.loads(path.read_text())
    change(manifest)
    raw = (json.dumps(manifest, sort_keys=True, indent=1) + '\n').encode()
    path.write_bytes(raw)
    receipt = json.loads((visit / receipts.RECEIPT).read_text())
    receipt['selection_sha256'] = hashlib.sha256(raw).hexdigest()
    (visit / receipts.RECEIPT).write_text(json.dumps(receipt))
    listing = json.loads((visit / receipts.INVENTORY).read_text())
    for item in listing['files']:
        if item['name'] == bids.MANIFEST:
            item.update(size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
    (visit / receipts.INVENTORY).write_text(json.dumps(listing))


def older_marker(root):
    path = root / bids.MARKER
    path.write_text(json.dumps(dict(json.loads(path.read_text()), exporter_revision=2)))


def older_visit(root):
    rewrite_manifest(root / f'sub-7805/ses-{DAY}', lambda m: (m.update(exporter_revision=2),
                                                               m.pop('burned_in_check')))


def marker_0_33_1(root):
    path = root / bids.MARKER
    path.write_text(json.dumps(dict(json.loads(path.read_text()), exporter_revision=3)))


def visit_0_33_1(root):
    rewrite_manifest(root / f'sub-7805/ses-{DAY}', lambda m: m.update(exporter_revision=3))


def marker_0_33_2(root):
    path = root / bids.MARKER
    path.write_text(json.dumps(dict(json.loads(path.read_text()), exporter_revision=4)))


def visit_0_33_2(root):
    rewrite_manifest(root / f'sub-7805/ses-{DAY}', lambda m: m.update(exporter_revision=4))


def marker_0_33_3(root):
    path = root / bids.MARKER
    path.write_text(json.dumps(dict(json.loads(path.read_text()), exporter_revision=5)))


def visit_0_33_3(root):
    rewrite_manifest(root / f'sub-7805/ses-{DAY}', lambda m: m.update(exporter_revision=5))


def unchecked_visit(root):
    rewrite_manifest(root / f'sub-7805/ses-{DAY}', lambda m: m.pop('burned_in_check'))


@pytest.mark.parametrize('spoil, message', [
    (older_marker, 'was made by a select older than 0.33.4'),
    (older_visit, '1 visit of the BIDS root was published by a select older than 0.33.4'),
    (unchecked_visit, '1 visit of the BIDS root was published by a select older than 0.33.4'),
    # 0.32.0 to 0.33.1 published a capture stored as an MR image.
    (marker_0_33_1, 'was made by a select older than 0.33.4'),
    (visit_0_33_1, '1 visit of the BIDS root was published by a select older than 0.33.4'),
    # 0.33.2 did not say which exported images have a sign of a capture, and 0.33.3 did not look for all of them.
    (marker_0_33_2, 'was made by a select older than 0.33.4'),
    (visit_0_33_2, '1 visit of the BIDS root was published by a select older than 0.33.4'),
    (marker_0_33_3, 'was made by a select older than 0.33.4'),
    (visit_0_33_3, '1 visit of the BIDS root was published by a select older than 0.33.4'),
])
def test_export_refuses_a_root_published_before_the_check(screened, tmp_path, capsys, spoil, message):
    root = tmp_path / 'BIDS'
    shutil.copytree(screened / 'BIDS', root)
    spoil(root)
    for extra in ([], ['--dry-run']):
        capsys.readouterr()
        assert run_export(tmp_path, root, *extra) == 2
        err = capsys.readouterr().err
        assert message in err and 'burned-in text' in err
        assert 'select --bids --publish again, without --session' in err
        assert '7805' not in err.replace(str(tmp_path), '')
    assert not (tmp_path / 'out').exists() and not (tmp_path / 'Reports').exists()


def test_the_check_marker_refuses_earlier_revisions():
    assert source.SCREENED_REVISION == bids.EXPORTER_REVISION == 6


# ---- captures stored as MR images (0.33.2) ---------------------------------------------------------------------------

def mr_images(tmp, study, frame, number, description, fields, slices=1):
    """A series of 10 x 10 MR images with a position: one slice, as a workstation can file a picture of a map, or a
    scanner's map. A colour image has three bytes a pixel."""
    values = dict(StudyDate=DAY, Manufacturer='GE MEDICAL SYSTEMS', FrameOfReferenceUID=frame, SeriesTime='103000',
                  AcquisitionTime='103000', **fields)
    return mr_series(tmp, slices=slices, study=study, description=description, series_number=number, rows=10,
                     columns=10, pixel_count=150 if values.get('SamplesPerPixel') == 3 else None, fields=values)[1]


CAPTURES = {90: ('ADC', dict(ConversionType='WSD', ImageType=['DERIVED', 'SECONDARY', 'OTHER'])),
            91: ('SWI', dict(COLOUR, ImageType=['DERIVED', 'SECONDARY', 'OTHER'])),
            92: ('TOF MRA', dict(ImageType=['DERIVED', 'SECONDARY', 'CAPTURE'])),
            93: ('eADC', dict(ImageType=['DERIVED', 'SECONDARY', 'SCREEN'])),
            94: ('TOF MRA MIP', dict(SecondaryCaptureDeviceManufacturer='ACME',
                                     ImageType=['DERIVED', 'SECONDARY', 'OTHER'])),
            95: ('MRV', dict(ConversionType='WSD', ScanningSequence='RM', RepetitionTime=0, EchoTime=0,
                             ImageType=['DERIVED', 'SECONDARY', 'OTHER']))}
MARKED = {str(number) for number in CAPTURES}
# The scanner's own maps, projections and reformats, as real headers have them: SECONDARY, one slice, or in colour.
SCANNER_MAPS = {20: ('SWI', dict(SWI, ImageType=['ORIGINAL', 'PRIMARY', 'M', 'SWI']), 10),
                21: ('SWI MinIP', dict(SWI, ImageType=['DERIVED', 'SECONDARY', 'MNIP']), 10),
                22: ('TOF MRA MIP', dict(SWI, ImageType=['DERIVED', 'SECONDARY', 'MIP']), 1),
                23: ('AX T2 MPR', dict(T2, ImageType=['DERIVED', 'SECONDARY', 'REFORMATTED', 'AVERAGE']), 10),
                24: ('AX FA colour', dict(ADC_MAP, **COLOUR), 10)}


def with_captures(tmp):
    """{study code: objects}. 7851: a DWI and the CAPTURES. 7852: a DWI, its ADC map and
    SCANNER_MAPS."""
    built = {}
    study, frame = generate_uid(), generate_uid()
    built['7851'] = scans(tmp, study, frame, dwi=True) + [
        o for number, (name, fields) in CAPTURES.items() for o in mr_images(tmp, study, frame, number, name, fields)]
    study, frame = generate_uid(), generate_uid()
    built['7852'] = scans(tmp, study, frame, dwi=True, adc=True) + [
        o for number, (name, fields, count) in SCANNER_MAPS.items()
        for o in mr_images(tmp, study, frame, number, name, fields, count)]
    return built


def test_a_capture_stored_as_an_mr_image_reaches_no_export(tmp_path, monkeypatch, capsys):
    """Each was published and exported as a map until 0.33.2. The scanner's own maps are published as before."""
    for name in ('FAKE_CONVERTER_DIMS', 'FAKE_CONVERTER_SCANNER'):
        monkeypatch.setenv(name, '1')
    built = with_captures(tmp_path)
    project = new_project(tmp_path, built)
    convert_sessions(project, tmp_path, fake_converter_script(tmp_path / 'fake_converter.py'),
                     {f'{code}_{DAY}.zip': objects for code, objects in built.items()})
    assert marks(project, '7851') == {'3': [], '9': [], '90': ['workstation_capture'],
                                      '91': ['workstation_capture'], '92': ['screen_save'], '93': ['screen_save'],
                                      '94': ['workstation_capture'], '95': ['workstation_capture']}
    assert set(map(tuple, marks(project, '7852').values())) == {()}
    assert json.loads(inventory_path(project, '7851').read_text())['burned_in_revision'] == burned_in.REVISION
    assert select(project, tmp_path, '--bids', '--publish') in (0, 2)
    found = volumes(project / 'BIDS', '7851')
    assert {n for n, v in found.items() if 'burned_in_text' in v['warnings']} == MARKED
    assert all(found[n]['selected_path'] == '' for n in MARKED)
    maps = volumes(project / 'BIDS', '7852')
    assert all('burned_in_text' not in v['warnings'] for v in maps.values())
    # A reformat of a T2 and a colour FA map have no place in a root, whatever their marks (no_bids_mapping).
    assert {n: v['selected_path'].split(f'ses-{DAY}_')[-1] for n, v in maps.items() if int(n) >= 10} == {
        '10': 'ADC.nii.gz', '20': 'acq-swiUnlinked_swi.nii.gz', '21': 'acq-swiUnlinked_minIP.nii.gz',
        '22': 'rec-mip_angio.nii.gz', '23': '', '24': ''}
    capsys.readouterr()
    assert run_export(tmp_path, project / 'BIDS') == 0
    assert 'Not exported: 6 scans that may hold burned-in text' in capsys.readouterr().out
    listed = report_rows(reports(tmp_path)[0] / 'burned_in.csv')
    assert sorted(r['reasons'] for r in listed) == ['screen_save'] * 2 + ['workstation_capture'] * 4
    pictures = {v['source'] for n, v in found.items() if n in MARKED}
    exported = {r['source'] for r in report_rows(reports(tmp_path)[0] / 'files.csv')}
    sources = {f['source'] for path in (project / 'BIDS').glob(f'sub-*/ses-*/{bids.MANIFEST}')
               for f in json.loads(path.read_text())['files']}
    assert not pictures & sources and any('ADC' in name for name in exported)
    # select's cache keeps the signs of every series that has any, the unmarked colour map's too.
    kept = {}
    for code in built:
        numbers = {row['series_key']: row['series_number']
                   for row in json.loads(inventory_path(project, code).read_text())['series']}
        kept |= {numbers[key]: signs
                 for key, signs in json.loads(cache_path(project, code).read_text())['capture_signs'].items()}
    assert kept == {'24': ['display_pixels'], '90': ['conversion', 'no_scan_settings'],
                    '91': ['display_pixels', 'no_scan_settings'], '92': ['no_scan_settings'],
                    '93': ['no_scan_settings'], '94': ['capture_device', 'no_scan_settings'],
                    '95': ['conversion', 'no_scan_settings']}


def test_a_project_of_0_33_1_has_its_headers_read_once_more(tmp_path, monkeypatch):
    """0.32.0 to 0.33.1 prepared a capture stored as an MR image without a mark, and cached that. The first select
    reads the headers again, marks it and takes it out of the root; the next one reads none."""
    import pydicom
    for name in ('FAKE_CONVERTER_DIMS', 'FAKE_CONVERTER_SCANNER'):
        monkeypatch.setenv(name, '1')
    study, frame = generate_uid(), generate_uid()
    project = new_project(tmp_path, ['7853'])
    convert_sessions(project, tmp_path, fake_converter_script(tmp_path / 'fake_converter.py'), {
        f'7853_{DAY}.zip': scans(tmp_path, study, frame) + mr_images(tmp_path, study, frame, 90, 'ADC',
                                                                     dict(ConversionType='WSD'))})
    path = inventory_path(project, '7853')
    inventory = json.loads(path.read_text())
    assert [row.update(burned_in=[]) for row in inventory['series'] if row['burned_in']] == [None]
    del inventory['burned_in_revision']
    path.write_text(json.dumps(inventory))
    with monkeypatch.context() as mp:
        mp.setattr(selection_metadata, 'CACHE_VERSION', 3)
        mp.setattr(burned_in, 'dataset_reasons', lambda ds: set())
        assert select(project, tmp_path, '--bids', '--publish') == 0
    picture_file = project / f'BIDS/sub-7853/ses-{DAY}/dwi/sub-7853_ses-{DAY}_acq-unlinked_ADC.nii.gz'
    assert picture_file.is_file()
    assert select(project, tmp_path, '--bids', '--publish') == 0
    assert not picture_file.exists() and 'burned_in_text' in volumes(project / 'BIDS', '7853')['90']['warnings']
    monkeypatch.setattr(pydicom, 'dcmread', lambda *a, **k: pytest.fail('read a DICOM header again'))
    assert select(project, tmp_path, '--bids', '--publish') == 0
    assert not picture_file.exists()


# ---- sessions prepared before 0.32.0 --------------------------------------------------------------------------------

def as_prepared_before(project, code):
    """Rewrites a session's inventory as 0.29.5 wrote it: no marks. In place, so the extraction stays valid."""
    path = inventory_path(project, code)
    inventory = json.loads(path.read_text())
    del inventory['burned_in_revision']
    for row in inventory['series']:
        del row['burned_in']
    with path.open('r+') as f:
        f.truncate(0)
        f.write(json.dumps(inventory))


def cache_path(project, code):
    return project / 'Reports/.selection_cache' / code / f'{DAY}.json'


def as_cached_before(project, code):
    """Rewrites a session's header cache entry as 0.29.6 wrote it: no marks, and no reasons from the headers."""
    path = cache_path(project, code)
    entry = json.loads(path.read_text())
    del entry['burned_in'], entry['header_marks'], entry['capture_signs']
    for v in entry['volumes']:
        del v['burned_in'], v['burned_in_tag_read']
    path.write_text(json.dumps(entry))
    return entry


@pytest.fixture
def older(tmp_path, monkeypatch):
    """A project prepared, converted and selected before 0.32.0, so its headers are in select's cache: 7811 with a
    secondary capture named ADC, a GE screen save stored as an MR image, and an MR image object whose only mark is
    BurnedInAnnotation."""
    for name in ('FAKE_CONVERTER_DIMS', 'FAKE_CONVERTER_SCANNER'):
        monkeypatch.setenv(name, '1')
    study, frame = generate_uid(), generate_uid()
    objects = (scans(tmp_path, study, frame) + picture(tmp_path, study, 90, 'ADC', image_type=None)
               + picture(tmp_path, study, 91, 'SWI', sop_class=MRImageStorage)
               + picture(tmp_path, study, 92, 'TOF MRA', sop_class=MRImageStorage,
                         image_type=('DERIVED', 'PRIMARY', 'MIP'), BurnedInAnnotation='YES'))
    project = new_project(tmp_path, ['7811'])
    converter = fake_converter_script(tmp_path / 'fake_converter.py')
    convert_sessions(project, tmp_path, converter, {f'7811_{DAY}.zip': objects})
    as_prepared_before(project, '7811')
    assert select(project, tmp_path, '--output-root', tmp_path / 'before') == 0
    as_cached_before(project, '7811')
    return project


def test_a_session_prepared_before_is_marked_by_class_and_image_type(older, tmp_path, capsys):
    """A cache entry that holds no header_marks (0.33.2 reads every older version's headers again, so only a damaged
    one is like this) is not read again: the secondary capture and the screen save are found, the object that only the
    tag marks is not, and select and export say so."""
    assert select(older, tmp_path, '--bids', '--publish') == 0
    found = volumes(older / 'BIDS', '7811')
    assert {n: 'burned_in_text' in v['warnings'] for n, v in found.items()} == {'3': False, '90': True, '91': True,
                                                                                '92': False}
    manifest = json.loads((older / f'BIDS/sub-7811/ses-{DAY}' / bids.MANIFEST).read_text())
    assert manifest['burned_in_check'] == 'object_class'
    assert {item['source'].split('/')[3]: item.get('burned_in') for item in manifest['omitted']} == {
        'ADC': ['secondary_capture'], 'SWI': ['screen_save']}
    assert ('Burned-in text: 1 visit(s) hold a session prepared before 0.32.0, whose BurnedInAnnotation tag was not '
            'read') in (older / 'Reports/pipeline.log').read_text()
    capsys.readouterr()
    assert run_export(tmp_path, older / 'BIDS', '--dry-run') == 0
    console = capsys.readouterr().out
    assert 'Not exported: 2 scans that may hold burned-in text' in console
    assert ('Burned-in text: 1 visit holds a session prepared before 0.32.0, whose BurnedInAnnotation tag was not '
            'read') in console and 'prepare --force-reextract reads the tag' in console


def test_selects_header_pass_reads_the_tag_of_a_session_prepared_before(older, tmp_path, capsys):
    """When select reads a session's headers (no cache entry, or one of an older cache version, as after 0.29.6), it
    reads BurnedInAnnotation with them and keeps each series' marks in the entry: the session needs no new prepare."""
    cache_path(older, '7811').unlink()
    assert select(older, tmp_path, '--bids', '--publish') == 0
    found = volumes(older / 'BIDS', '7811')
    assert {n: 'burned_in_text' in v['warnings'] for n, v in found.items()} == {'3': False, '90': True, '91': True,
                                                                                '92': True}
    manifest = json.loads((older / f'BIDS/sub-7811/ses-{DAY}' / bids.MANIFEST).read_text())
    assert manifest['burned_in_check'] == 'annotation_tag'
    assert {item['source'].split('/')[3]: item.get('burned_in') for item in manifest['omitted']} == {
        'ADC': ['secondary_capture'], 'SWI': ['screen_save'], 'MRA': ['burned_in_annotation']}
    assert 'prepared before 0.32.0' not in (older / 'Reports/pipeline.log').read_text()
    entry = json.loads(cache_path(older, '7811').read_text())
    assert sorted(entry['header_marks'].values()) == [[], ['burned_in_annotation'], ['screen_save'],
                                                      ['secondary_capture']]
    assert 'burned_in' not in json.loads(inventory_path(older, '7811').read_text())['series'][0]
    # The marks stay with the entry: the next run reads no header and finds the same.
    import pydicom
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(pydicom, 'dcmread', lambda *a, **k: pytest.fail('read a DICOM header again'))
        assert select(older, tmp_path, '--bids', '--publish') == 0
    assert all('burned_in_text' in volumes(older / 'BIDS', '7811')[n]['warnings'] for n in ('90', '91', '92'))
    capsys.readouterr()
    assert run_export(tmp_path, older / 'BIDS', '--dry-run') == 0
    console = capsys.readouterr().out
    assert 'Not exported: 3 scans that may hold burned-in text' in console and 'prepared before' not in console


def test_preparing_again_reads_the_tag(older, tmp_path, capsys):
    """prepare --force-reextract writes the marks; select takes them from the new inventory without converting again,
    and the picture that only the tag marks leaves the BIDS root."""
    assert select(older, tmp_path, '--bids', '--publish') == 0
    angio = older / f'BIDS/sub-7811/ses-{DAY}/anat/sub-7811_ses-{DAY}_rec-mip_angio.nii.gz'
    assert angio.is_file()
    before = state(older)['sessions'][f'7811/{DAY}']['conversion']['receipt_id']
    assert call(older, 'prepare', '--force-reextract') == 0
    assert marks(older, '7811')['92'] == ['burned_in_annotation']
    assert select(older, tmp_path, '--bids', '--publish') == 0
    assert state(older)['sessions'][f'7811/{DAY}']['conversion']['receipt_id'] == before
    found = volumes(older / 'BIDS', '7811')
    assert all('burned_in_text' in found[n]['warnings'] for n in ('90', '91', '92'))
    assert not angio.exists()
    manifest = json.loads((older / f'BIDS/sub-7811/ses-{DAY}' / bids.MANIFEST).read_text())
    assert manifest['burned_in_check'] == 'annotation_tag'
    capsys.readouterr()
    assert run_export(tmp_path, older / 'BIDS', '--dry-run') == 0
    console = capsys.readouterr().out
    assert 'Not exported: 3 scans that may hold burned-in text' in console and 'prepared before' not in console


def test_a_cached_session_gets_its_marks_without_a_header_read(screened, tmp_path, monkeypatch):
    """A header cache entry written before 0.32.0 has no marks. select adds them from the inventory and keeps the
    header facts: no DICOM header and no NIfTI is read again."""
    monkeypatch.setenv('FAKE_CONVERTER_DIMS', '1')
    # The module's project is used as it is and its cache entry is put back: the BIDS root goes to a folder of its own.
    cache = cache_path(screened, '7802')
    original = cache.read_bytes()
    try:
        entry = as_cached_before(screened, '7802')

        def no_read(*args, **kwargs):
            raise AssertionError('a cached session was read again')
        monkeypatch.setattr(selection_metadata, 'read_series', no_read)
        monkeypatch.setattr(selection_metadata, 'read_volumes', no_read)
        out = tmp_path / 'BIDS'
        assert select(screened, tmp_path, '--bids', '--publish', '--output-root', out, '--session',
                      f'7802/{DAY}') == 0
        assert {n for n, v in volumes(out, '7802').items() if 'burned_in_text' in v['warnings']} == {
            '90', '91', '92', '93'}
        again = json.loads(cache.read_text())
        assert again['burned_in']['revision'] == selection_metadata.BURNED_IN
        assert all('burned_in' in v and v['burned_in_tag_read'] for v in again['volumes'])
        assert again['series'] == entry['series']
    finally:
        cache.write_bytes(original)


def test_nothing_of_a_picture_is_in_a_published_root(screened):
    """Every file of the BIDS root comes from a scan: no file there has a marked volume as its source."""
    root = screened / 'BIDS'
    marked = {v['source'] for v in rows(root / 'selection_volumes.csv') if 'burned_in_text' in v['warnings']}
    assert len(marked) == 8
    for path in root.glob(f'sub-*/ses-*/{bids.MANIFEST}'):
        manifest = json.loads(path.read_text())
        assert not marked & {f['source'] for f in manifest['files']}
        assert not marked & {f['source'][:-5] + '.nii.gz' for f in manifest['files'] if f['source'].endswith('.json')}
    assert all('ses-' in p for p in tree(root) if p.endswith('.nii.gz'))


# ---- exports already made (tools/realdata/burned_in_check.py) -------------------------------------------------------

def realdata_tool(name):
    import importlib.util
    path = Path(__file__).resolve().parents[1] / 'tools' / 'realdata' / f'{name}.py'
    spec = importlib.util.spec_from_file_location(f'realdata_{name}', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@contextlib.contextmanager
def unmarked():
    """The releases before 0.32.0 marked nothing: no reason from a header, an inventory or a converted volume."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(burned_in, 'object_reasons', lambda *args, **kwargs: set())
        mp.setattr(burned_in, 'inventory_marks',
                   lambda inventory, header_marks=None: ({row['series_key']: [] for row in inventory['series']}, True))
        mp.setattr(burned_in, 'volume_reasons', lambda *args, **kwargs: [])
        yield mp


def published_at(project, code, when):
    """Gives a visit of the BIDS root another time of publication: its receipt's run."""
    edit_json(project / f'BIDS/sub-{code}/ses-{DAY}' / receipts.RECEIPT, lambda r: r.update(run_id=f'{when}_000000_0'))


LONG_AGO, SINCE = '20200101', '29990101'  # before every export here, and after (the root was published again since)


@pytest.fixture
def shared_before(tmp_path, monkeypatch):
    """A project as 0.29.6 left it after an export: nothing was marked, so the pictures of 7821 named ADC (a secondary
    capture) and TOF MRA (an MR image object that only BurnedInAnnotation marks) were published and exported with its
    T1. Returns (project, the folder that holds Reports/export and the export)."""
    for name in ('FAKE_CONVERTER_DIMS', 'FAKE_CONVERTER_SCANNER'):
        monkeypatch.setenv(name, '1')
    study, frame = generate_uid(), generate_uid()
    objects = (scans(tmp_path, study, frame) + picture(tmp_path, study, 90, 'ADC', image_type=('DERIVED', 'SECONDARY'))
               + picture(tmp_path, study, 92, 'TOF MRA', sop_class=MRImageStorage, size=20,
                         image_type=('DERIVED', 'PRIMARY', 'MIP'), BurnedInAnnotation='YES'))
    project = new_project(tmp_path, ['7821'])
    with unmarked():
        convert_sessions(project, tmp_path, fake_converter_script(tmp_path / 'fake_converter.py'),
                         {f'7821_{DAY}.zip': objects})
        assert select(project, tmp_path, '--bids', '--publish') == 0
        assert run_export(tmp_path, project / 'BIDS') == 0
    as_prepared_before(project, '7821')
    published_at(project, '7821', SINCE)
    exported = sorted(p.name for p in (tmp_path / 'out').rglob('*.nii.gz'))
    assert exported == ['sub-7821_ses-01_T1w.nii.gz', 'sub-7821_ses-01_acq-unlinked_ADC.nii.gz',
                        'sub-7821_ses-01_rec-mip_angio.nii.gz']
    return project, tmp_path


def as_reported_before_0_29_1(report):
    """Rewrites a report's files.csv as 0.18.0 to 0.29.0 wrote it: without each file's source_sha256."""
    path = report / 'files.csv'
    lines = path.read_text(encoding='utf-8').splitlines()
    assert lines[0] == 'source,export,kind,defaced,sha256,source_sha256'
    path.write_text('\n'.join(line.rsplit(',', 1)[0] for line in lines) + '\n', encoding='utf-8')


@pytest.mark.parametrize('hashes', [True, False], ids=['0.29.6', '0.29.0'])
def test_the_check_of_past_exports_finds_the_pictures_that_were_shared(shared_before, tmp_path, capsys, hashes):
    """The read-only script matches each exported file to the converted file it was made from, by the hash the export
    report recorded or, for a report of 0.18.0 to 0.29.0, by the exported file's own hash, and lists those that came
    from a marked series. Without --read-headers a session prepared before 0.33.2 is checked by what prepare recorded,
    and its other files count as not checked; with it, by every header fact. Nothing in the project changes."""
    from test_selection import digest
    project, home = shared_before
    tool, private = realdata_tool('burned_in_check'), tmp_path / 'private'
    report = reports(home)[0]
    if not hashes:
        as_reported_before_0_29_1(report)
    before = {name: digest(project / name) for name in ('DicomExtracted', 'Niftis', 'Reports', 'BIDS')}
    capsys.readouterr()
    assert tool.main(['--project-root', str(project), '--private', str(private), '--report', str(report)]) == 3
    out = capsys.readouterr().out
    assert 'Prepared before 0.33.2 (prepare did not read every header fact): 1' in out
    assert '--read-headers reads their DICOM headers' in out
    assert 'Converted volumes: 3; marked as a screenshot, secondary capture or scanned document: 1' in out
    assert f'{report.name} (ok): 3 image files, 1 from a marked volume, 2 not checked' in out
    assert 'Exported files that came from a marked volume: 1' in out
    assert '2: not every DICOM header of its session was read; run again with --read-headers' in out
    assert 'RESULT: FOUND' in out and 'the check is NOT COMPLETE' in out
    assert '7821' not in out.replace(str(tmp_path), '').replace(str(home), '') and 'ADC' not in out
    how = 'source_hash' if hashes else 'copy_hash'
    assert [(r['report'], r['export'], r['defaced'], r['subject_id'], r['session'], r['reasons'], r['matched_by'])
            for r in report_rows(private / 'burned_in_exported.csv')] == [
        (report.name, 'sub-7821/ses-01/dwi/sub-7821_ses-01_acq-unlinked_ADC.nii.gz', 'false', '7821', DAY,
         'secondary_capture', how)]
    # The picture that only BurnedInAnnotation marks is one of the two files this run can't vouch for.
    assert {r['export'].rsplit('_', 1)[1] for r in report_rows(private / 'burned_in_unchecked.csv')} == {
        'T1w.nii.gz', 'angio.nii.gz'}
    assert [(r['file'].split('/')[0], r['tag_read']) for r in report_rows(private / 'burned_in_marked.csv')] == [
        ('ADC', 'false')]

    assert tool.main(['--project-root', str(project), '--private', str(private), '--report', str(report),
                      '--read-headers']) == 3
    out = capsys.readouterr().out
    assert 'headers read now for 1 of them; 0 files could not be read' in out
    assert 'Exported files that came from a marked volume: 2' in out
    assert 'could NOT BE CHECKED: 0' in out and 'NOT COMPLETE' not in out
    assert report_rows(private / 'burned_in_unchecked.csv') == []
    assert 'burned_in_annotation: 1' in out and 'secondary_capture: 1' in out
    assert {(r['export'].rsplit('_', 1)[1], r['reasons']) for r in report_rows(private / 'burned_in_exported.csv')} == {
        ('ADC.nii.gz', 'secondary_capture'), ('angio.nii.gz', 'burned_in_annotation')}
    assert {r['tag_read'] for r in report_rows(private / 'burned_in_marked.csv')} == {'true'}
    assert {name: digest(project / name) for name in before} == before


def test_the_check_of_past_exports_finds_nothing_in_a_clean_project(screened, tmp_path, capsys):
    """After 0.32.0 an export holds no marked scan: the script lists the marked volumes and no exported file, and
    refuses to write into the project."""
    tool, home = realdata_tool('burned_in_check'), tmp_path / 'home'
    assert run_export(home, screened / 'BIDS') == 0
    capsys.readouterr()
    arguments = ['--project-root', str(screened), '--report', str(reports(home)[0])]
    assert tool.main([*arguments, '--private', str(tmp_path / 'private')]) == 0
    out = capsys.readouterr().out
    assert 'Converted volumes: 16; marked as a screenshot, secondary capture or scanned document: 8' in out
    assert 'Prepared before 0.33.2 (prepare did not read every header fact): 0' in out
    assert 'Exported files that came from a marked volume: 0' in out
    assert 'could NOT BE CHECKED: 0' in out and 'RESULT: CLEAR' in out
    assert report_rows(tmp_path / 'private/burned_in_exported.csv') == []
    assert len(report_rows(tmp_path / 'private/burned_in_marked.csv')) == 8
    with pytest.raises(SystemExit, match='inside the project'):
        tool.main([*arguments, '--private', str(screened / 'Reports/check')])
    assert not (screened / 'Reports/check').exists()


def test_the_check_reads_an_export_that_0_29_0_made(tmp_path, monkeypatch, capsys):
    """The case the check missed until 0.33.2: 0.29.0 itself prepares, converts, publishes and exports a secondary
    capture named ADC. Its report has no source hashes; the check finds the picture and clears the other scan, before
    and after the new release has published the root again."""
    import subprocess
    import sys
    for name in ('FAKE_CONVERTER_DIMS', 'FAKE_CONVERTER_SCANNER'):
        monkeypatch.setenv(name, '1')
    env = old_release(tmp_path, RELEASE_0_29_0, '0.29.0')
    study, frame = generate_uid(), generate_uid()
    project = new_project(tmp_path, ['7861', '7862'])
    archive_objects(project, f'7861_{DAY}.zip', scans(tmp_path, study, frame) + picture(tmp_path, study, 90, 'ADC'))
    archive_objects(project, f'7862_{DAY}.zip', scans(tmp_path, generate_uid(), generate_uid()))
    converter = fake_converter_script(tmp_path / 'fake_converter.py')
    profile = tmp_path / 'profile.json'
    profile.write_text(json.dumps(TEST_PROFILE))
    for command in (['prepare'], ['convert', '--dcm2niix-bin', converter],
                    ['select', '--bids', '--publish', '--profile', profile],
                    ['export', '--mode', 'dua', '--bids-root', project / 'BIDS', '--output', tmp_path / 'out',
                     '--name', 'Test export']):
        result = subprocess.run([sys.executable, '-m', 'mri_dicom_pipeline', command[0], '--project-root', project,
                                 *command[1:]], env=env, cwd=tmp_path, capture_output=True, text=True, timeout=600)
        assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    report = next((project / 'Reports/export').iterdir())
    assert (report / 'files.csv').read_text().splitlines()[0] == 'source,export,kind,defaced,sha256'
    tool, private = realdata_tool('burned_in_check'), tmp_path / 'private'
    for code in ('7861', '7862'):
        published_at(project, code, LONG_AGO)
    for how in ('bids_root', 'copy_hash'):
        if how == 'copy_hash':
            assert select(project, tmp_path, '--bids', '--publish') == 0
            published_at(project, '7861', SINCE)
        capsys.readouterr()
        assert tool.main(['--project-root', str(project), '--private', str(private), '--read-headers']) == 3
        out = capsys.readouterr().out
        assert f'{report.name} (ok): 3 image files, 1 from a marked volume, 0 not checked' in out
        assert [(r['subject_id'], r['matched_by'], r['reasons'])
                for r in report_rows(private / 'burned_in_exported.csv')] == [
            ('7861', how, 'secondary_capture;screen_save')]


def test_the_hash_of_an_exported_copy_is_worked_out_as_export_writes_it(tmp_path):
    """copy_sha256 gives write_clean's hash without writing: header text and an extension are dropped, and so is
    anything after the voxels. An image that can't be read has none."""
    from mri_dicom_pipeline import nifti
    tool = realdata_tool('burned_in_check')
    header = bytearray(348)
    struct.pack_into('<i', header, 0, 348)
    struct.pack_into('<8h', header, 40, 3, 40, 30, 20, 1, 1, 1, 1)
    struct.pack_into('<2h', header, 70, 4, 16)
    struct.pack_into('<8f', header, 76, 1, 1, 1, 1, 1, 1, 1, 1)
    struct.pack_into('<f', header, 108, 368.0)
    header[148:148 + 21] = b'TE=2.4;Time=101500.00'
    header[344:348] = b'n+1\0'
    voxels = struct.pack('<24000h', *(i * 37 % 4000 for i in range(24000)))
    image = tmp_path / 'image.nii.gz'
    image.write_bytes(gzip.compress(bytes(header) + b'\1\0\0\0' + struct.pack('<2i', 16, 6) + b'comment\0' + voxels
                                    + b'after'))
    copy = nifti.write_clean(image, tmp_path / 'copy.nii.gz')
    assert tool.copy_sha256(image) == copy['sha256']
    broken = tmp_path / 'broken.nii.gz'
    broken.write_bytes(image.read_bytes()[:2000])
    assert tool.copy_sha256(broken) is None and tool.copy_sha256(tmp_path / 'missing.nii.gz') is None


def edit_json(path, change):
    data = json.loads(path.read_text())
    change(data)
    with path.open('r+') as f:
        f.truncate(0)
        f.write(json.dumps(data))


def lose_the_match(project, report):
    """No exported image has the hash of a converted one any more, as after a conversion with other settings."""
    path = report / 'files.csv'
    lines = path.read_text(encoding='utf-8').splitlines()
    path.write_text('\n'.join([lines[0]] + [line.rsplit(',', 1)[0] + ',' + '0' * 64 for line in lines[1:]]) + '\n',
                    encoding='utf-8')


def session_gone(project, report):
    lose_the_match(project, report)
    edit_json(project / 'Reports/.state/index.json', lambda index: index['sessions'].pop(f'7871/{DAY}'))


def session_unconverted(project, report):
    lose_the_match(project, report)
    edit_json(project / 'Reports/.state/index.json',
              lambda index: index['sessions'][f'7871/{DAY}']['conversion'].update(status='failed'))


def inventory_broken(project, report):
    lose_the_match(project, report)
    inventory_path(project, '7871').write_text('{')


def headers_unread(project, report):
    as_prepared_before(project, '7871')


@pytest.fixture
def one_scan(tmp_path, monkeypatch):
    """7871: a T1, exported by a report without source hashes. Its visit was published again since, unless a test says
    otherwise (published_at). (project, report, run): run checks it and returns
    (exit code, console, burned_in_unchecked.csv's reasons)."""
    for name in ('FAKE_CONVERTER_DIMS', 'FAKE_CONVERTER_SCANNER'):
        monkeypatch.setenv(name, '1')
    project = new_project(tmp_path, ['7871'])
    convert_sessions(project, tmp_path, fake_converter_script(tmp_path / 'fake_converter.py'),
                     {f'7871_{DAY}.zip': scans(tmp_path, generate_uid(), generate_uid())})
    assert select(project, tmp_path, '--bids', '--publish') == 0
    assert run_export(project, project / 'BIDS', output=tmp_path / 'out') == 0
    report = reports(project)[0]
    as_reported_before_0_29_1(report)
    published_at(project, '7871', SINCE)
    tool, private = realdata_tool('burned_in_check'), tmp_path / 'private'

    def run(capsys, *extra):
        capsys.readouterr()
        code = tool.main(['--project-root', str(project), '--private', str(private), *map(str, extra)])
        return code, capsys.readouterr().out, [r['why'] for r in report_rows(private / 'burned_in_unchecked.csv')]
    return project, report, run


def test_the_check_clears_an_export_only_when_every_file_was_checked(one_scan, capsys):
    """Checked means traced to its own converted file: by its hash, or by the BIDS root it was exported from as long as
    the visit is still that one. A visit without a marked scan clears nothing by itself."""
    project, report, run = one_scan
    code, out, why = run(capsys)
    assert (code, why) == (0, []) and 'RESULT: CLEAR. Every exported image was checked' in out
    lose_the_match(project, report)
    code, out, why = run(capsys)
    assert (code, why) == (4, ['not_traced']) and 'nothing says which converted file it was made from' in out
    published_at(project, '7871', LONG_AGO)
    assert run(capsys)[::2] == (0, [])
    # The run's own second is no "before", and a manifest that is not the receipt's proves nothing.
    published = json.loads((report / 'options.json').read_text())['run_id']
    edit_json(project / f'BIDS/sub-7871/ses-{DAY}' / receipts.RECEIPT, lambda r: r.update(run_id=published))
    assert run(capsys)[::2] == (4, ['not_traced'])
    published_at(project, '7871', LONG_AGO)
    edit_json(project / f'BIDS/sub-7871/ses-{DAY}' / bids.MANIFEST, lambda m: m.update(selector_version='x'))
    assert run(capsys)[::2] == (4, ['not_traced'])


@pytest.mark.parametrize('hashes', [True, False], ids=['0.29.6', '0.29.0'])
def test_an_export_from_an_outdated_root_is_never_cleared(tmp_path, monkeypatch, capsys, hashes):
    """7891 was published with a secondary capture. Its folder and ZIP were then deleted by hand and the exam uploaded
    and converted again without the picture, and the export was made from the root as it was. The project no longer
    holds the picture, so the check can't find it; it must say that it could not trace the file."""
    for name in ('FAKE_CONVERTER_DIMS', 'FAKE_CONVERTER_SCANNER'):
        monkeypatch.setenv(name, '1')
    study, frame = generate_uid(), generate_uid()
    exam = scans(tmp_path, study, frame)
    project = new_project(tmp_path, ['7891'])
    converter = fake_converter_script(tmp_path / 'fake_converter.py')
    with unmarked():
        convert_sessions(project, tmp_path, converter, {
            f'7891_{DAY}.zip': exam + picture(tmp_path, study, 90, 'ADC')})
        assert select(project, tmp_path, '--bids', '--publish') == 0
        for path in project.rglob(f'7891_{DAY}.zip'):
            path.unlink()
        shutil.rmtree(project / 'DicomExtracted/Subjects/7891')
        archive_objects(project, f'7891_{DAY}.zip', exam)
        assert call(project, 'prepare') == 0
        assert call(project, 'convert', '--dcm2niix-bin', str(converter), '--force-reconvert') == 0
        published_at(project, '7891', LONG_AGO)
        assert run_export(project, project / 'BIDS', output=tmp_path / 'out') == 0
    assert len(list((project / 'Niftis').rglob('*.nii.gz'))) == 1
    assert len(list((tmp_path / 'out').rglob('*.nii.gz'))) == 2
    if not hashes:
        as_reported_before_0_29_1(reports(project)[0])
    tool, private = realdata_tool('burned_in_check'), tmp_path / 'private'
    capsys.readouterr()
    assert tool.main(['--project-root', str(project), '--private', str(private), '--read-headers']) == 4
    out = capsys.readouterr().out
    assert '2 image files, 0 from a marked volume, 1 not checked' in out and 'CLEAR.' not in out
    assert [(r['export'].rsplit('_', 1)[1], r['why']) for r in report_rows(private / 'burned_in_unchecked.csv')] == [
        ('ADC.nii.gz', 'not_traced')]


def empty_list(report):
    (report / 'files.csv').write_text('')


def list_without_rows(report):
    path = report / 'files.csv'
    path.write_text(path.read_text().splitlines()[0] + '\n')


def image_row_lost(report):
    path = report / 'files.csv'
    path.write_text('\n'.join(x for x in path.read_text().splitlines() if '.nii.gz' not in x) + '\n')


def line_cut_short(report):
    path = report / 'files.csv'
    path.write_text(path.read_text()[:-20])


def options_lost(report):
    (report / 'options.json').unlink()


def count_lost(report):
    edit_json(report / 'options.json', lambda o: o.pop('counts'))


def exported_nothing(report):
    list_without_rows(report)
    edit_json(report / 'options.json', lambda o: o['counts'].update(files=0))


@pytest.mark.parametrize('spoil, words', [
    (empty_list, 'it is empty or no list of files'), (list_without_rows, 'it lists 0 files, and 2 were exported'),
    (image_row_lost, 'it lists 1 files, and 2 were exported'), (line_cut_short, 'a line is cut short or damaged'),
    (options_lost, 'options.json does not say how many files were exported'),
    (count_lost, 'options.json does not say how many files were exported'), (exported_nothing, 'it lists no image')])
def test_a_report_whose_list_is_not_whole_never_ends_with_0(one_scan, capsys, spoil, words):
    project, report, run = one_scan
    spoil(report)
    code, out, _ = run(capsys)
    assert code == 4 and f'its list of files (files.csv) is NOT WHOLE: {words}; the rest was NOT CHECKED' in out
    assert 'RESULT: NOT COMPLETE' in out and 'a report above has no whole list of its files' in out


@pytest.mark.parametrize('outcome', ['error', 'aborted', 'terminated', 'interrupted', 'leak_found',
                                     'nothing_released'])
def test_a_run_that_made_no_export_does_not_keep_the_check_from_ending_with_0(one_scan, capsys, outcome):
    """A stopped or failed run, with no list of files or with one that names none."""
    project, report, run = one_scan
    other = report.with_name('20260101_000000')
    other.mkdir()
    (other / 'options.json').write_text(json.dumps({'outcome': outcome}))
    code, out, _ = run(capsys)
    assert code == 0 and other.name not in out
    (other / 'files.csv').write_text((report / 'files.csv').read_text().splitlines()[0] + '\n')
    assert run(capsys)[0] == 0


@pytest.mark.parametrize('spoil, why, words', [
    (session_gone, 'not_traced;visit_not_in_project', 'its visit is not in the project now'),
    (session_unconverted, 'not_traced;session_not_converted', 'a session of its visit is not converted now'),
    (inventory_broken, 'not_traced;inventory_unreadable', "the inventory of a session of its visit can't be read"),
    (headers_unread, 'headers_not_read', 'run again with --read-headers')])
def test_the_check_says_what_it_could_not_check_and_never_ends_with_0(one_scan, capsys, spoil, why, words):
    project, report, run = one_scan
    spoil(project, report)
    code, out, found = run(capsys)
    assert (code, found) == (4, [why])
    assert 'could NOT BE CHECKED: 1' in out and words in out
    assert 'RESULT: NOT COMPLETE. Nothing was found, but this is no all-clear' in out and 'CLEAR.' not in out
    if spoil is headers_unread:
        assert run(capsys, '--read-headers')[::2] == (0, [])


def test_the_check_of_no_report_or_a_report_without_a_list_never_ends_with_0(one_scan, tmp_path, capsys):
    project, report, run = one_scan
    (tmp_path / 'notes').mkdir()
    for folder in ('notes', 'missing'):  # a clean export beside a folder that is no report
        code, out, _ = run(capsys, '--report', tmp_path / folder)
        assert code == 4 and f'{folder}: no list of files (files.csv), so its export was NOT CHECKED' in out
    assert 'a report above has no whole list of its files' in out
    (report / 'files.csv').write_text('name\nx\n')
    code, out, _ = run(capsys)
    assert code == 4 and 'is NOT WHOLE: it is empty or no list of files' in out
    shutil.rmtree(report.parent)
    code, out, _ = run(capsys)
    assert code == 4 and 'no export report was found, so nothing was checked' in out


def test_a_file_that_may_be_a_picture_is_listed_with_the_marked_scans_of_its_visit(shared_before, tmp_path, capsys):
    """A report without source hashes, of a project converted again since: nothing tells which of the visit's three
    images each file was, so none is cleared and the list names the marked ones to compare it with."""
    project, home = shared_before
    report = reports(home)[0]
    as_reported_before_0_29_1(report)
    lose_the_match(project, report)
    tool, private = realdata_tool('burned_in_check'), tmp_path / 'private'
    capsys.readouterr()
    assert tool.main(['--project-root', str(project), '--private', str(private), '--report', str(report),
                      '--read-headers']) == 4
    out = capsys.readouterr().out
    assert '3: its visit holds a marked scan, which it may have been made from; look at these first' in out
    listed = report_rows(private / 'burned_in_unchecked.csv')
    assert len(listed) == 3 and {r['why'] for r in listed} == {'not_traced;visit_has_marked_scan'}
    assert all([name.split('/')[0] for name in r['marked_in_visit'].split(';')] == ['ADC', 'MRA'] for r in listed)
    assert '7821' not in out.replace(str(tmp_path), '').replace(str(home), '') and DAY not in out.replace(
        str(tmp_path), '').replace(report.name, '')


def test_the_check_finds_a_capture_that_0_33_1_exported(tmp_path, monkeypatch, capsys):
    """0.32.0 to 0.33.1 left a capture stored as an MR image unmarked. Their inventories say so by naming no revision:
    without --read-headers its files are not checked, and with it the capture is found."""
    for name in ('FAKE_CONVERTER_DIMS', 'FAKE_CONVERTER_SCANNER'):
        monkeypatch.setenv(name, '1')
    study, frame = generate_uid(), generate_uid()
    project = new_project(tmp_path, ['7881'])
    with monkeypatch.context() as mp:
        mp.setattr(burned_in, 'dataset_reasons', lambda ds: set())
        convert_sessions(project, tmp_path, fake_converter_script(tmp_path / 'fake_converter.py'), {
            f'7881_{DAY}.zip': scans(tmp_path, study, frame) + mr_images(tmp_path, study, frame, 90, 'ADC',
                                                                         dict(ConversionType='WSD'))})
        assert select(project, tmp_path, '--bids', '--publish') == 0
        assert run_export(project, project / 'BIDS', output=tmp_path / 'out') == 0
    edit_json(inventory_path(project, '7881'), lambda inventory: inventory.pop('burned_in_revision'))
    tool, private = realdata_tool('burned_in_check'), tmp_path / 'private'
    arguments = ['--project-root', str(project), '--private', str(private)]
    assert tool.main(arguments) == 4
    capsys.readouterr()
    assert tool.main([*arguments, '--read-headers']) == 3
    assert 'workstation_capture: 1' in capsys.readouterr().out
    assert [r['reasons'] for r in report_rows(private / 'burned_in_exported.csv')] == ['workstation_capture']

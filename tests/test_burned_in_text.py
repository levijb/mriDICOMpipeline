"""Scans that may hold burned-in text (0.32.0): screenshots, secondary captures and scanned documents.

prepare marks a series from its headers (burned_in.py), select warns on every marked volume and leaves it out of a
BIDS root, and export refuses a root that was published before that check. The pictures here are synthetic image
objects with made-up header values, described like maps ("ADC", "SWI", "TOF MRA") as real screen saves can be; no
pixel is read anywhere, and every code and date is made up.
"""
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
from support import archive_objects, call, dicom_bytes, fake_converter_script, state
from test_bids_export import DWI_READOUT
from test_export import report_rows, reports, run_export
from test_selection import DWI, T1, convert_sessions, rows, select, series, tree

SECONDARY_CAPTURE = '1.2.840.10008.5.1.4.1.1.7'
DAY = '20260725'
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
def test_a_series_is_marked_from_four_header_facts(facts, reasons):
    assert burned_in.ordered(burned_in.object_reasons(**facts)) == reasons


def test_an_older_inventory_is_marked_by_its_object_classes():
    """An inventory written before 0.32.0 lists each series' classes and no marks: a secondary capture is found, and
    the inventory says that the tag was not read."""
    old = {'series': [{'series_key': 'a', 'sop_classes': [MRImageStorage]},
                      {'series_key': 'b', 'sop_classes': [SECONDARY_CAPTURE]}]}
    assert burned_in.inventory_marks(old) == ({'a': [], 'b': ['secondary_capture']}, False)
    new = {'series': [{'series_key': 'a', 'sop_classes': [MRImageStorage], 'burned_in': ['burned_in_annotation']},
                      {'series_key': 'b', 'sop_classes': [SECONDARY_CAPTURE], 'burned_in': []}]}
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
    assert (manifest['exporter_revision'], manifest['burned_in_check']) == (3, 'annotation_tag')
    left = {item['source'].split('/')[3]: item['burned_in'] for item in manifest['omitted']
            if item['reason'] == 'burned_in_text'}
    assert left == {'ADC': ['secondary_capture', 'screen_save'], 'SWI': ['secondary_capture', 'screen_save'],
                    'MRA': ['secondary_capture'], 'MRV': ['secondary_capture']}
    assert [f['path'] for f in manifest['files'] if 'status' in f] == [f'anat/sub-7802_ses-{DAY}_T1w.nii.gz']
    assert json.loads((screened / 'BIDS' / bids.MARKER).read_text())['exporter_revision'] == 3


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


def unchecked_visit(root):
    rewrite_manifest(root / f'sub-7805/ses-{DAY}', lambda m: m.pop('burned_in_check'))


@pytest.mark.parametrize('spoil, message', [
    (older_marker, 'was made by a select older than 0.32.0'),
    (older_visit, '1 visit of the BIDS root was published by a select older than 0.32.0'),
    (unchecked_visit, '1 visit of the BIDS root was published by a select older than 0.32.0'),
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


def test_the_check_marker_refuses_revision_2():
    assert source.SCREENED_REVISION == bids.EXPORTER_REVISION == 3


# ---- sessions prepared before 0.32.0 --------------------------------------------------------------------------------

def as_prepared_before(project, code):
    """Rewrites a session's inventory as 0.29.5 wrote it: no marks. In place, so the extraction stays valid."""
    path = inventory_path(project, code)
    inventory = json.loads(path.read_text())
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
    del entry['burned_in'], entry['header_marks']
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
    """Its headers were read before 0.32.0 and are in the cache, so they are not read again: the secondary capture and
    the screen save are found, the object that only the tag marks is not, and select and export say so."""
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


# ---- exports made before 0.32.0 (tools/realdata/burned_in_check.py) -------------------------------------------------

def realdata_tool(name):
    import importlib.util
    path = Path(__file__).resolve().parents[1] / 'tools' / 'realdata' / f'{name}.py'
    spec = importlib.util.spec_from_file_location(f'realdata_{name}', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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
    with pytest.MonkeyPatch.context() as mp:
        # The releases before 0.32.0 marked nothing: no reason from a header, an inventory or a converted volume.
        mp.setattr(burned_in, 'object_reasons', lambda *args, **kwargs: set())
        mp.setattr(burned_in, 'inventory_marks',
                   lambda inventory, header_marks=None: ({row['series_key']: [] for row in inventory['series']}, True))
        mp.setattr(burned_in, 'volume_reasons', lambda *args, **kwargs: [])
        convert_sessions(project, tmp_path, fake_converter_script(tmp_path / 'fake_converter.py'),
                         {f'7821_{DAY}.zip': objects})
        assert select(project, tmp_path, '--bids', '--publish') == 0
        assert run_export(tmp_path, project / 'BIDS') == 0
    as_prepared_before(project, '7821')
    exported = sorted(p.name for p in (tmp_path / 'out').rglob('*.nii.gz'))
    assert exported == ['sub-7821_ses-01_T1w.nii.gz', 'sub-7821_ses-01_acq-unlinked_ADC.nii.gz',
                        'sub-7821_ses-01_rec-mip_angio.nii.gz']
    return project, tmp_path


def test_the_check_of_past_exports_finds_the_pictures_that_were_shared(shared_before, tmp_path, capsys):
    """The read-only script matches each exported file to the converted file it was made from, by the hash the export
    report recorded, and lists those that came from a marked series. Without --read-headers a session prepared before
    0.32.0 is checked by its object classes; with it, by BurnedInAnnotation too. Nothing in the project changes."""
    from test_selection import digest
    project, home = shared_before
    tool, private = realdata_tool('burned_in_check'), tmp_path / 'private'
    report = reports(home)[0]
    before = {name: digest(project / name) for name in ('DicomExtracted', 'Niftis', 'Reports', 'BIDS')}
    capsys.readouterr()
    assert tool.main(['--project-root', str(project), '--private', str(private), '--report', str(report)]) == 3
    out = capsys.readouterr().out
    assert 'Prepared before 0.32.0 (BurnedInAnnotation not read by prepare): 1' in out
    assert '--read-headers reads the tag from their DICOM headers' in out
    assert 'Converted volumes: 3; marked as a screenshot, secondary capture or scanned document: 1' in out
    assert f'{report.name}: 3 image files, 1 from a marked volume, 0 not matched to a converted file' in out
    assert 'Exported files that came from a marked volume: 1' in out
    assert '7821' not in out.replace(str(tmp_path), '').replace(str(home), '') and 'ADC' not in out
    assert [(r['report'], r['export'], r['defaced'], r['subject_id'], r['session'], r['reasons'])
            for r in report_rows(private / 'burned_in_exported.csv')] == [
        (report.name, 'sub-7821/ses-01/dwi/sub-7821_ses-01_acq-unlinked_ADC.nii.gz', 'false', '7821', DAY,
         'secondary_capture')]
    assert [(r['file'].split('/')[0], r['tag_read']) for r in report_rows(private / 'burned_in_marked.csv')] == [
        ('ADC', 'false')]

    assert tool.main(['--project-root', str(project), '--private', str(private), '--report', str(report),
                      '--read-headers']) == 3
    out = capsys.readouterr().out
    assert 'headers read now for 1 of them; 0 files could not be read' in out
    assert 'Exported files that came from a marked volume: 2' in out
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
    assert 'Prepared before 0.32.0 (BurnedInAnnotation not read by prepare): 0' in out
    assert 'Exported files that came from a marked volume: 0' in out
    assert report_rows(tmp_path / 'private/burned_in_exported.csv') == []
    assert len(report_rows(tmp_path / 'private/burned_in_marked.csv')) == 8
    with pytest.raises(SystemExit, match='inside the project'):
        tool.main([*arguments, '--private', str(screened / 'Reports/check')])
    assert not (screened / 'Reports/check').exists()


# ---- the real converter ---------------------------------------------------------------------------------------------

def test_real_dcm2niix_converts_a_picture_and_no_bids_root_holds_it(tmp_path, real_dcm2niix):
    """dcm2niix converts a secondary capture and a one-image screen save like any series, so the pictures reach
    Niftis/ under the name their description gives them. select marks both and a BIDS root holds neither."""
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

"""export's defacing (0.18.0) on a synthetic BIDS root, with stand-ins for FSL: no test needs FSL or pydeface.

The stand-ins replace deface.tools (and deface.missing, which would refuse without FSL) through pytest's monkeypatch,
as the module's docstring says; nothing else can select them. ZeroBlock's face mask removes a fixed block in world
millimetres, the front-lower part of the head (y >= 40 mm, z < 0 mm), so every grid gets the same block and a rigid
registration is the identity. The failing stand-ins aim one failure at a file whose name holds a chosen text.

The fake converter writes RAS geometry (FAKE_CONVERTER_GEOMETRY): 20 mm voxels, the FLAIR 22 mm and the DWI and its
reverse b0 24 mm, so a visit has three grid groups; and voxel values x + 10 y + 100 z + 1000 v (FAKE_CONVERTER_PATTERN),
so the head is the top nine tenths of each volume and the block removes about 13% of it. Every code, date and value is
made up.
"""
import csv
from datetime import date
import gzip
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading

import pytest

np = pytest.importorskip('numpy')
nib = pytest.importorskip('nibabel')

from pydicom.uid import generate_uid  # noqa: E402

from mri_dicom_pipeline import export, nifti, runner  # noqa: E402
from mri_dicom_pipeline.export import deface, fsl, qc  # noqa: E402
from support import fake_converter_script  # noqa: E402
from test_bids_export import DWI_READOUT, REVERSE_B0  # noqa: E402
from test_export import full_visit, susceptibility_visit  # noqa: E402
from test_selection import convert_sessions, select, series, tree  # noqa: E402

VISITS = {'7701': ['20150310', '20160415'], '7702': ['20160415', '20180101']}
BIRTHS = ('1925-06-01', '1980-01-15')
DEMOGRAPHICS = 'subject_id,sex,birth_date\n7701,F,1925-06-01\n7702,male,1980-01-15\n'
MEASURE = 'subject_id,date,score\n7701,2015-03-01,45\n7702,2016-04-15,52\n7702,2018-02-01,53\n'
FRONT_MM, LOW_MM = 40.0, 0.0


def dwi_visit(tmp, day):
    """DWI with its gradients and a reverse b0: no structural scan."""
    study, frame = generate_uid(), generate_uid()
    objects = []
    for number, time, fields in ((9, '102000', DWI_READOUT), (10, '102500', REVERSE_B0)):
        objects += series(tmp, study, frame, number, 'AX DWI', time, dict(fields, StudyDate=day))
    return objects


@pytest.fixture(scope='module')
def published(tmp_path_factory):
    """7701: a full visit and a susceptibility visit; 7702: a full visit and a DWI-only visit."""
    tmp = tmp_path_factory.mktemp('deface_source')
    project = tmp / 'project'
    project.mkdir()
    (project / 'sessions.csv').write_text('subject_id,scan_date\n' + ''.join(
        f'{code},{day}\n' for code, days in VISITS.items() for day in days))
    builders = {('7701', '20150310'): full_visit, ('7701', '20160415'): susceptibility_visit,
                ('7702', '20160415'): full_visit, ('7702', '20180101'): dwi_visit}
    with pytest.MonkeyPatch.context() as mp:
        for name in ('FAKE_CONVERTER_DIMS', 'FAKE_CONVERTER_HEADER_TEXT', 'FAKE_CONVERTER_SCANNER',
                     'FAKE_CONVERTER_PATTERN'):
            mp.setenv(name, '1')
        mp.setenv('FAKE_CONVERTER_GEOMETRY', '20,5:22,9:24,10:24')
        converter = fake_converter_script(tmp / 'fake_converter.py')
        convert_sessions(project, tmp, converter, {f'{code}_{day}.zip': build(tmp, day)
                                                   for (code, day), build in builders.items()})
        assert select(project, tmp, '--bids', '--publish', '--bids-contrast-agent', 'gadolinium') == 0
    return project / 'BIDS'


@pytest.fixture
def root(published, tmp_path):
    copy = tmp_path / 'BIDS'
    shutil.copytree(published, copy)
    return copy


# ---- the stand-ins ---------------------------------------------------------------------------------------------------

def block_mask(image, out, front=FRONT_MM, low=LOW_MM, everything=False, nothing=False, back=False):
    """A face mask in image's grid: 0 where y >= front and z < low (world millimetres), else 1."""
    img = nib.load(str(image))
    shape = img.shape[:3]
    ijk = np.indices(shape).reshape(3, -1)
    world = img.affine[:3, :3] @ ijk + img.affine[:3, 3:4]
    face = (world[1] <= -front) if back else (world[1] >= front)
    removed = face & (world[2] < low)
    if everything:
        removed = world[2] < 60  # about 60% of the head and more
    if nothing:
        removed[:] = False
    keep = (~removed).reshape(shape).astype(np.uint8)
    nib.save(nib.Nifti1Image(keep, img.affine), str(out))
    return Path(out)


class ZeroBlock:
    """deface's tools: the block mask for every image; a rigid registration is the identity."""
    calls = None

    def __init__(self, fail=None):
        self.fail = fail or {}  # {(method, text in the image's name): what to do}
        self.calls = []

    def _what(self, method, image):
        return next((what for (m, text), what in self.fail.items() if m == method and text in Path(image).name), None)

    def template_mask(self, image, work):
        what = self._what('template', image)
        self.calls.append(('template', Path(image).name))
        if what == 'tool':
            raise deface.Failed('deface_tool_failed')
        mask = block_mask(image, Path(work) / 'template_mask.nii.gz', nothing=what == 'nothing',
                          everything=what == 'everything', back=what == 'back')
        matrix = Path(work) / 'template.mat'
        matrix.write_text('1 0 0 0\n0 1 0 0\n0 0 1 0\n0 0 0 1\n')
        return {'mask': mask, 'matrix': matrix}

    def rigid_mask(self, reference, registered, image, work):
        what = self._what('rigid', image)
        self.calls.append(('rigid', Path(image).name))
        if what == 'tool':
            raise deface.Failed('deface_tool_failed')
        mask = block_mask(image, Path(work) / 'rigid_mask.nii.gz', everything=what == 'everything')
        world = np.eye(4)
        if what == 'moved':
            world[1, 3] = 30.0
        return mask, world

    def versions(self):
        return {'pydeface': '2.1.0', 'template_sha256': 'a' * 64, 'facemask_sha256': 'b' * 64, 'fsl': '6.0.7.18',
                'flirt': 'FLIRT version 6.0'}


@pytest.fixture
def standin(monkeypatch):
    """Defacing with ZeroBlock: returns a function that installs one, optionally failing."""
    monkeypatch.setattr(deface, 'missing', lambda: None)

    def install(fail=None):
        tools = ZeroBlock(fail)
        monkeypatch.setattr(deface, 'tools', lambda stop, work: tools)
        return tools
    return install


def run_export(tmp_path, root, *extra, mode='dua', output=None):
    """An export, and when it ends awaiting its QC approval (0.25.0; test_export_release.py), the approval: the tests
    here look at the release."""
    code = runner.main('export', ['--project-root', str(tmp_path), '--mode', mode, '--bids-root', str(root),
                                  '--output', str(output or tmp_path / 'out'), '--name', 'Test export',
                                  *map(str, extra)])
    for record in (tmp_path / 'Reports' / 'export').glob('*/release.json'):
        waits = json.loads(record.read_text())
        if code == 0 and waits['state'] == 'awaiting_qc':
            approve_all(tmp_path, waits['run_id'], record.parent)
    return code


def approve_all(tmp_path, run_id, report, *where):
    """Every contact sheet and flagged page of a waiting run approved (0.27.0, test_export_qc_sheets.py), then the
    release. where: --report-root, as the export had it; else --project-root tmp_path."""
    where = list(map(str, where)) or ['--project-root', str(tmp_path)]
    review = json.loads((report / 'qc' / 'review.json').read_text())
    for entry in review['sheets'] + review['pages']:
        kind, item = entry['item'].split(' ', 1)
        assert runner.main('export', [*where, '--approve', run_id, f'--{kind}', item,
                                      '--approved-by', 'A. Tester']) == 0
    assert runner.main('export', [*where, '--approve', run_id, '--approved-by', 'A. Tester']) == 0


def reports(tmp_path):
    return sorted((tmp_path / 'Reports' / 'export').iterdir())


def report_rows(path):
    with Path(path).open(newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f))


def table(path):
    lines = Path(path).read_text(encoding='utf-8').splitlines()
    return [dict(zip(lines[0].split('\t'), line.split('\t'))) for line in lines[1:]]


def voxels(path):
    """Every volume of a gzipped NIfTI file as stored, (x, y, z, volume)."""
    img = nib.load(str(path))
    data = np.asanyarray(img.dataobj.get_unscaled())
    return data.reshape(data.shape[:3] + (-1,))


def removed_by_block(path):
    img = nib.load(str(path))
    ijk = np.indices(img.shape[:3]).reshape(3, -1)
    world = img.affine[:3, :3] @ ijk + img.affine[:3, 3:4]
    return ((world[1] >= FRONT_MM) & (world[2] < LOW_MM)).reshape(img.shape[:3])




def source_of(tmp_path):
    """{export path: source path relative to the root} of the data files, from the private files.csv."""
    return {r['export']: r['source'] for r in report_rows(reports(tmp_path)[0] / 'files.csv') if r['kind'] == 'data'}


def assert_no_identifiers(text):
    for code in VISITS:
        assert code not in text
    for days in VISITS.values():
        for day in days:
            assert day not in text and date(int(day[:4]), int(day[4:6]), int(day[6:])).isoformat() not in text
    for birth in BIRTHS:
        assert birth not in text


# ---- defacing end to end ---------------------------------------------------------------------------------------------

def test_every_scan_is_defaced_under_the_mask_and_unchanged_elsewhere(root, tmp_path, capsys, standin):
    tools = standin()
    capsys.readouterr()
    assert run_export(tmp_path, root, '--deface') == 0
    console = capsys.readouterr().out
    out, report = tmp_path / 'out', reports(tmp_path)[0]
    assert 'Defaced: 19 scans (T1w 5, dwi 3, epi 3, FLAIR 2, T2starw 2, QSM 1, angio 1, minIP 1, swi 1)' in console
    assert 'Left out: 1 scan (projection_not_defaceable 1)' in console
    assert 'Defacing time per scan: median' in console and 'QC sheet: 4 pages' in console
    # Every exported image: a stored 0 under the block, every other voxel unchanged, in every volume.
    sources = source_of(tmp_path)
    assert len(sources) == 19
    for export_path, source in sources.items():
        before, after = voxels(root / source), voxels(out / export_path)
        block = removed_by_block(root / source)
        assert after.dtype == before.dtype and after.shape == before.shape
        assert block.any() and not after[block].any() and before[block].any()
        assert np.array_equal(after[~block], before[~block])
        assert nifti.same_geometry(nifti.image_signature(root / source), nifti.image_signature(out / export_path))
    assert voxels(out / 'sub-7701/ses-01/dwi/sub-7701_ses-01_dwi.nii.gz').shape[3] == 7
    # The groups and the methods: the T1 is the reference; the other grids are registered rigidly from it, and the
    # DWI-only visit registers the template to its b0.
    rows = {r['export']: r for r in report_rows(report / 'defacing.csv')}
    method = {name.split('/')[-1]: r['method'] for name, r in rows.items()}
    assert method['sub-7701_ses-01_T1w.nii.gz'] == 'template'
    assert method['sub-7701_ses-01_ce-gadolinium_T1w.nii.gz'] == 'reference'
    assert method['sub-7701_ses-01_FLAIR.nii.gz'] == method['sub-7701_ses-01_dwi.nii.gz'] == 'rigid'
    assert method['sub-7701_ses-01_acq-dwi_dir-j_epi.nii.gz'] == 'rigid'
    assert method['sub-7701_ses-02_acq-swi_part-phase_T2starw.nii.gz'] == 'reference'
    assert method['sub-7702_ses-02_dwi.nii.gz'] == 'template_per_scan'
    assert {r['outcome'] for r in rows.values()} == {'defaced'} and {r['first_try'] for r in rows.values()} == {''}
    assert set(rows) == set(sources) and {r['image'] for r in rows.values()} <= set(sources)
    assert rows['sub-7701/ses-01/anat/sub-7701_ses-01_ce-gadolinium_T1w.nii.gz']['image'] == (
        'sub-7701/ses-01/anat/sub-7701_ses-01_T1w.nii.gz')
    assert all(0 < float(r['removed_percent']) < 35 for r in rows.values())
    assert {r['displacement_mm'] for r in rows.values() if r['method'] == 'rigid'} == {'0'}
    assert sorted(call for call in tools.calls if call[0] == 'template') == [
        ('template', 'sub-7701_ses-20150310_T1w.nii.gz'), ('template', 'sub-7701_ses-20160415_T1w.nii.gz'),
        ('template', 'sub-7702_ses-02_dwi_volume0.nii.gz'), ('template', 'sub-7702_ses-20160415_T1w.nii.gz')]
    assert [r['reason'] for r in report_rows(report / 'omitted.csv')] == ['projection_not_defaceable']
    assert not (out / 'sub-7701/ses-02/anat/sub-7701_ses-02_rec-mip_angio.nii.gz').exists()
    assert {r['defaced'] for r in report_rows(report / 'files.csv') if r['kind'] == 'data'} == {'true'}
    # The QC sheet: a PNG per visit, in the private report (0.27.0: beside the contact sheets and the flagged
    # pages, test_export_qc_sheets.py); the work folders are gone.
    pages = sorted(p.name for p in (report / 'qc').glob('*.png'))
    assert pages == ['7701_20150310.png', '7701_20160415.png', '7702_20160415.png', '7702_20180101.png']
    assert all((report / 'qc' / p).read_bytes()[:8] == b'\x89PNG\r\n\x1a\n' for p in pages)
    assert not (report / '.work').exists()
    options = json.loads((report / 'options.json').read_text())
    assert options['defacing']['pydeface'] == '2.1.0' and options['defacing']['checks'] == deface.CHECKS
    assert options['defacing']['checks']['face_mask_pad_mm'] == 80.0
    assert set(options['seconds_by_phase']) == {'plan', 'copy', 'tables', 'leak_check', 'qc_sheets'}
    readme = (out / 'README').read_text()
    assert 'pydeface 2.1.0' in readme and 'except the face, set to 0' in readme and 'not defaced' not in readme
    assert 'Not standard BIDS' in readme


def test_public_mode_writes_no_date_and_caps_ages(root, tmp_path, capsys, standin):
    standin()
    key = tmp_path / 'private' / 'key.csv'
    demographics, measure = tmp_path / 'demographics.csv', tmp_path / 'measure.csv'
    demographics.write_text(DEMOGRAPHICS)
    measure.write_text(MEASURE)
    capsys.readouterr()
    assert run_export(tmp_path, root, '--key', key, '--demographics', demographics, '--sex-column', 'sex',
                      '--birth-date-column', 'birth_date', '--measure', measure, '--measure-column', 'score',
                      '--measure-name', 'SDMT', mode='public') == 0
    console = capsys.readouterr().out
    out = tmp_path / 'out'
    assert 'Export (public): 2 subjects, 4 sessions' in console and 'Defaced: 19 scans' in console
    assert '1 subject is 90 or older at a visit or a test, so every age of theirs is written as 90' in console
    assert_no_identifiers(console.replace(str(tmp_path), ''))
    files = tree(out)
    assert sorted({f.split('/')[0] for f in files if f.startswith('sub-')}) == ['sub-001', 'sub-002']
    for f in files:
        assert_no_identifiers(f)
        if not f.endswith('.nii.gz'):
            assert_no_identifiers((out / f).read_text(encoding='utf-8'))
    labels = dict(line.split(',') for line in key.read_text().splitlines()[1:])
    old = table(out / f'{labels["7701"]}/{labels["7701"]}_sessions.tsv')
    assert [(s['session_id'], s['days_since_first_visit'], s['age']) for s in old] == [
        ('ses-01', '0', '90'), ('ses-02', '402', '90')]
    assert 'visit_date' not in old[0]
    young = table(out / f'{labels["7702"]}/{labels["7702"]}_sessions.tsv')
    assert [s['age'] for s in young] == ['36.2', '37.9']
    assert set(table(out / 'measures/SDMT.tsv')[0]) == {'participant_id', 'value', 'days_since_first_visit'}


@pytest.mark.parametrize('fail, lost', [
    ({('template', '_T1w'): 'nothing'}, {'mask_removes_nothing': 7}),
    ({('template', '_T1w'): 'back'}, {'mask_not_at_face': 7}),
    # A failed rigid registration falls back to the grid's own template registration; these fail that too.
    ({('rigid', '_FLAIR'): 'tool', ('template', '_FLAIR'): 'tool'}, {'deface_tool_failed': 2}),
    ({('rigid', '_FLAIR'): 'everything', ('template', '_FLAIR'): 'everything'}, {'mask_removes_too_much': 2}),
    ({('rigid', '_dwi'): 'moved', ('template', '_dwi'): 'back'}, {'mask_not_at_face': 6}),
    ({('template', '_dwi'): 'tool'}, {'deface_tool_failed': 2}),
])
def test_a_scan_whose_defacing_fails_is_left_out_and_counted(root, tmp_path, capsys, standin, fail, lost):
    standin(fail)
    capsys.readouterr()
    assert run_export(tmp_path, root, '--deface') == 0
    console = capsys.readouterr().out
    report, out = reports(tmp_path)[0], tmp_path / 'out'
    omitted = [r for r in report_rows(report / 'omitted.csv') if r['reason'] != 'projection_not_defaceable']
    assert {reason: sum(r['reason'] == reason for r in omitted) for reason in lost} == lost
    assert len(omitted) == sum(lost.values())
    total = 1 + sum(lost.values())
    assert f'Left out: {total} scans (' in console and all(f'{reason} {n}' in console for reason, n in lost.items())
    assert not any((out / r['export']).exists() for r in omitted)
    assert len(source_of(tmp_path)) == 19 - sum(lost.values())
    rows = report_rows(report / 'defacing.csv')
    assert {r['outcome'] for r in rows} == {'defaced', *lost}
    # Each scan left out while defacing is one row of defacing.csv and one of omitted.csv, under the same name.
    assert {r['export'] for r in omitted} == {r['export'] for r in rows if r['outcome'] != 'defaced'}


def test_a_failed_rigid_registration_falls_back_to_the_grids_own_template(root, tmp_path, capsys, standin):
    """A rigid registration that moves too far, or whose flirt fails, gets a second chance: the template registered to
    the grid's own image. defacing.csv keeps the first try; the console counts the scans defaced that way."""
    tools = standin({('rigid', '_dwi'): 'moved', ('rigid', '_FLAIR'): 'tool'})
    capsys.readouterr()
    assert run_export(tmp_path, root, '--deface') == 0
    console = capsys.readouterr().out
    report = reports(tmp_path)[0]
    assert ('Defaced: 19 scans (T1w 5, dwi 3, epi 3, FLAIR 2, T2starw 2, QSM 1, angio 1, minIP 1, swi 1; 6 by their '
            'own template registration after a rigid one failed)') in console
    assert 'Left out: 1 scan (projection_not_defaceable 1)' in console
    rows = {r['export']: r for r in report_rows(report / 'defacing.csv')}
    dwi = rows['sub-7701/ses-01/dwi/sub-7701_ses-01_dwi.nii.gz']
    assert (dwi['method'], dwi['outcome'], dwi['displacement_mm']) == ('template_per_scan', 'defaced', '30')
    assert dwi['first_try'] == 'rigid: registration_implausible (30.0 mm)'
    epi = rows['sub-7701/ses-01/fmap/sub-7701_ses-01_acq-dwi_dir-j_epi.nii.gz']
    assert (epi['method'], epi['first_try'], epi['image']) == (
        'template_per_scan', 'rigid: registration_implausible (30.0 mm)',
        'sub-7701/ses-01/dwi/sub-7701_ses-01_dwi.nii.gz')
    flair = rows['sub-7702/ses-01/anat/sub-7702_ses-01_FLAIR.nii.gz']
    assert (flair['method'], flair['first_try'], flair['displacement_mm']) == (
        'template_per_scan', 'rigid: deface_tool_failed', '')
    assert sum(bool(r['first_try']) for r in rows.values()) == 6
    assert all(r['outcome'] == 'defaced' for r in rows.values())
    # The fallback registered the template to each failed grid's own image: the two FLAIRs and the two DWI b0s (and
    # the DWI-only visit's b0, which has no reference).
    fallbacks = [name for method, name in tools.calls if method == 'template' and ('FLAIR' in name or 'dwi' in name)]
    assert sorted(fallbacks) == ['sub-7701_ses-01_dwi_volume0.nii.gz', 'sub-7701_ses-20150310_FLAIR.nii.gz',
                                 'sub-7702_ses-01_dwi_volume0.nii.gz', 'sub-7702_ses-02_dwi_volume0.nii.gz',
                                 'sub-7702_ses-20160415_FLAIR.nii.gz']
    # defacing.csv names each scan as files.csv does.
    files = {r['export'] for r in report_rows(report / 'files.csv') if r['kind'] == 'data'}
    assert set(rows) == files


def test_a_failed_t1_hands_the_reference_to_the_flair(root, tmp_path, standin):
    """The T1 group's template registration removes nothing: in a full visit the FLAIR becomes the reference and the
    T1 group is registered rigidly from it, with its first try recorded; the susceptibility visit, whose only
    structural scan is the T1, loses every scan and keeps its session row."""
    standin({('template', '_T1w'): 'nothing'})
    assert run_export(tmp_path, root, '--deface') == 0
    rows = {r['export'].split('/')[-1]: r for r in report_rows(reports(tmp_path)[0] / 'defacing.csv')}
    assert rows['sub-7701_ses-01_FLAIR.nii.gz']['method'] == 'template'
    assert rows['sub-7701_ses-01_FLAIR.nii.gz']['first_try'] == ''
    assert rows['sub-7701_ses-01_T1w.nii.gz']['method'] == 'rigid'
    assert rows['sub-7701_ses-01_T1w.nii.gz']['outcome'] == 'defaced'
    assert rows['sub-7701_ses-01_T1w.nii.gz']['first_try'] == 'template: mask_removes_nothing'
    assert rows['sub-7701_ses-02_T1w.nii.gz']['outcome'] == 'mask_removes_nothing'
    assert rows['sub-7701_ses-02_T1w.nii.gz']['first_try'] == ''  # its only try: no reference in that visit
    out = tmp_path / 'out'
    assert [s['session_id'] for s in table(out / 'sub-7701/sub-7701_sessions.tsv')] == ['ses-01', 'ses-02']
    assert not (out / 'sub-7701/ses-02').exists()


def test_dry_run_with_defacing_counts_and_writes_nothing(root, tmp_path, capsys, standin):
    tools = standin()
    capsys.readouterr()
    assert run_export(tmp_path, root, '--deface', '--dry-run') == 0
    console = capsys.readouterr().out
    assert 'Defacing: 19 scans to deface, in 8 grid groups' in console
    assert 'Left out: 1 scan (projection_not_defaceable 1)' in console
    assert tools.calls == [] and not (tmp_path / 'out').exists() and not (tmp_path / 'Reports').exists()


def test_without_matplotlib_the_qc_sheet_is_skipped(root, tmp_path, capsys, standin, monkeypatch):
    """The build waits all the same; since 0.27.0 its release needs the contact sheets first (export --qc-sheets,
    test_export_release.py), so it is not approved here."""
    standin()
    monkeypatch.setitem(sys.modules, 'matplotlib', None)
    capsys.readouterr()
    assert runner.main('export', ['--project-root', str(tmp_path), '--mode', 'dua', '--deface', '--bids-root',
                                  str(root), '--output', str(tmp_path / 'out'), '--name', 'Test export']) == 0
    assert qc.SKIPPED in capsys.readouterr().out
    assert not (reports(tmp_path)[0] / 'qc').exists() and (tmp_path / '.awaiting_qc_out' / 'README').exists()


def test_a_stop_while_defacing_removes_everything_unfinished(root, tmp_path, capsys, standin, monkeypatch):
    class Stopping(runner.StopSignal):
        def __init__(self):
            super().__init__()
            self(2, None)
    standin()
    monkeypatch.setattr(runner, 'StopSignal', Stopping)
    assert run_export(tmp_path, root, '--deface') == 130
    report = reports(tmp_path)[0]
    assert not (tmp_path / 'out').exists() and not (report / '.work').exists()
    assert json.loads((report / 'options.json').read_text())['outcome'] == 'interrupted'


def test_the_readme_names_the_non_standard_files_only_when_it_holds_one(root, tmp_path):
    listing = tmp_path / 'ids.csv'
    listing.write_text('subject_id\n7702\n')  # a full visit and a DWI-only visit: no SWI, minIP or QSM
    assert run_export(tmp_path, root, '--subjects', listing) == 0
    readme = (tmp_path / 'out' / 'README').read_text()
    assert 'Not standard BIDS' not in readme and 'not defaced' in readme


# ---- the refusals ----------------------------------------------------------------------------------------------------

def test_defacing_refuses_without_its_tools(root, tmp_path, capsys, monkeypatch):
    assert run_export(tmp_path, root, '--deface') == 2
    assert '--deface: defacing needs ' in capsys.readouterr().err
    assert run_export(tmp_path, root, '--deface', '--dry-run') == 2  # a dry run checks the tools too
    assert '--deface: defacing needs ' in capsys.readouterr().err
    assert run_export(tmp_path, root, '--key', tmp_path / 'key.csv', mode='public') == 2
    assert '--mode public: defacing needs ' in capsys.readouterr().err
    assert not (tmp_path / 'out').exists() and not (tmp_path / 'Reports').exists()
    assert not (tmp_path / 'key.csv').exists()
    monkeypatch.setattr(deface.sys, 'platform', 'win32')
    assert deface.missing() == 'defacing needs Linux or macOS (FSL has no Windows build)'
    monkeypatch.setattr(deface.sys, 'platform', 'linux')
    monkeypatch.setattr(deface.shutil, 'which', lambda name: None)
    monkeypatch.delenv('FSLDIR', raising=False)
    monkeypatch.setattr(fsl, 'pydeface_data', lambda: None)
    load = "load FSL (the module's name depends on the cluster: module avail lists it)"
    assert deface.missing() == ('defacing needs pydeface (or its template or face mask), flirt on PATH and FSLDIR: '
                                f'install mri-dicom-pipeline[deface] and {load}')
    monkeypatch.setattr(deface, '_importable', lambda name: False)
    assert deface.missing() == ('defacing needs numpy and nibabel, pydeface (or its template or face mask), flirt '
                                f'on PATH and FSLDIR: install mri-dicom-pipeline[deface] and {load}')
    monkeypatch.setattr(fsl, 'pydeface_data', lambda: (Path('t.nii.gz'), Path('m.nii.gz')))
    monkeypatch.setenv('FSLDIR', '/opt/fsl')
    assert deface.missing() == ('defacing needs numpy and nibabel and flirt on PATH: install '
                                f'mri-dicom-pipeline[deface] and {load}')
    monkeypatch.undo()
    monkeypatch.setattr(deface.sys, 'platform', 'linux')
    monkeypatch.setattr(deface.shutil, 'which', lambda name: '/opt/fsl/bin/flirt')
    monkeypatch.setattr(fsl, 'pydeface_data', lambda: None)
    monkeypatch.setenv('FSLDIR', '/opt/fsl')
    assert deface.missing() == ('defacing needs pydeface (or its template or face mask): install '
                                'mri-dicom-pipeline[deface]')
    monkeypatch.setattr(fsl, 'pydeface_data', lambda: (Path('t.nii.gz'), Path('m.nii.gz')))
    monkeypatch.delenv('FSLDIR')
    assert deface.missing() == f'defacing needs FSLDIR: {load}'
    monkeypatch.setenv('FSLDIR', '/opt/fsl')
    assert deface.missing() is None


def test_pydeface_data_is_found_without_importing_pydeface(tmp_path, monkeypatch):
    package = tmp_path / 'site' / 'pydeface'
    (package / 'data').mkdir(parents=True)
    (package / '__init__.py').write_text('raise RuntimeError("pydeface was imported")\n')
    monkeypatch.syspath_prepend(str(tmp_path / 'site'))
    assert fsl.pydeface_data() is None  # no data files
    for name in (fsl.TEMPLATE, fsl.FACEMASK):
        (package / 'data' / name).write_bytes(b'x')
    assert fsl.pydeface_data() == (package / 'data' / fsl.TEMPLATE, package / 'data' / fsl.FACEMASK)
    assert 'pydeface' not in sys.modules


# ---- the plan's rules ------------------------------------------------------------------------------------------------

def planned_files(*names, intended=None):
    files = [{'export': name, 'data': {'role': 'SWI' if 'T2starw' in name else 'DWI'},
              'sidecar': {'IntendedFor': [f'bids::sub-001/ses-01/{t}' for t in (intended or {}).get(name, [])]}}
             for name in names]
    return {'folder': 'sub-001/ses-01/', 'files': files, 'visit': {}}


def test_the_rest_of_a_set_and_a_field_map_go_with_a_scan_left_out():
    planned = planned_files('anat/sub-001_ses-01_acq-swi_part-mag_T2starw.nii.gz',
                            'anat/sub-001_ses-01_acq-swi_part-phase_T2starw.nii.gz',
                            'anat/sub-001_ses-01_acq-swi_swi.nii.gz', 'dwi/sub-001_ses-01_dwi.nii.gz',
                            'fmap/sub-001_ses-01_acq-dwi_dir-j_epi.nii.gz',
                            intended={'fmap/sub-001_ses-01_acq-dwi_dir-j_epi.nii.gz':
                                      ['dwi/sub-001_ses-01_dwi.nii.gz']})
    left = {'anat/sub-001_ses-01_acq-swi_part-phase_T2starw.nii.gz': 'mask_grid_mismatch',
            'dwi/sub-001_ses-01_dwi.nii.gz': 'registration_implausible'}
    deface.cascade(planned, left)
    assert left == {'anat/sub-001_ses-01_acq-swi_part-phase_T2starw.nii.gz': 'mask_grid_mismatch',
                    'anat/sub-001_ses-01_acq-swi_part-mag_T2starw.nii.gz': 'set_member_left_out',
                    'dwi/sub-001_ses-01_dwi.nii.gz': 'registration_implausible',
                    'fmap/sub-001_ses-01_acq-dwi_dir-j_epi.nii.gz': 'target_not_exported'}


def test_registration_images_never_a_phase_image():
    def f(name, role=''):
        return {'export': name, 'data': {'role': role}}
    assert deface.rank(f('anat/x_acq-swi_part-phase_T2starw.nii.gz', 'SWI_PHASE')) is None
    ranks = [deface.rank(f(n, r)) for n, r in (
        ('anat/x_FLAIR.nii.gz', 'FLAIR'), ('anat/x_T1w.nii.gz', 'T1'),
        ('anat/x_acq-swi_part-mag_T2starw.nii.gz', 'SWI'), ('dwi/x_dwi.nii.gz', 'DWI'), ('dwi/x_ADC.nii.gz', 'ADC'),
        ('anat/x_acq-qsm_QSM.nii.gz', 'QSM'))]
    assert ranks == [(0, 3), (0, 0), (1, 0), (2, 0), (3, 0), (3, 0)]


def test_a_group_of_phase_images_only_and_an_unsupported_type_are_left_out(tmp_path):
    folder = tmp_path / 'visit'
    affine = np.diag([20.0, 20.0, 20.0, 1.0])
    images = {'anat/a_acq-swi_part-phase_T2starw.nii.gz': (np.int16, affine),
              'anat/a_acq-swi_part-mag_T2starw.nii.gz': (np.int16, np.diag([10.0, 10.0, 10.0, 1.0])),
              'anat/a_T1w.nii.gz': (np.complex64, affine)}
    files = []
    for name, (kind, matrix) in images.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        nib.save(nib.Nifti1Image(np.ones((4, 4, 4), dtype=kind), matrix), str(folder / name))
        files.append({'export': name, 'data': {'path': name, 'role': ''}, 'sidecar': {}})
    groups, left = deface.plan({'visit': {'folder': folder}, 'folder': 'sub-001/ses-01/', 'files': files})
    assert left == {'anat/a_acq-swi_part-phase_T2starw.nii.gz': 'no_registrable_image',
                    'anat/a_acq-swi_part-mag_T2starw.nii.gz': 'set_member_left_out',
                    'anat/a_T1w.nii.gz': 'unsupported_datatype'}
    assert groups == []


def test_check_copy_finds_a_voxel_changed_outside_the_mask(tmp_path):
    affine = np.diag([20.0, 20.0, 20.0, 1.0])
    data = np.arange(1, 4 * 4 * 3 * 2 + 1, dtype=np.int16).reshape((4, 4, 3, 2))
    source, copy = tmp_path / 'a.nii.gz', tmp_path / 'b.nii.gz'
    nib.save(nib.Nifti1Image(data, affine), str(source))
    keep = np.ones((4, 4, 3), dtype=bool)
    keep[3, 3, :] = False
    with gzip.open(source, 'rb') as f:
        header = nifti.read_header(f)
    nifti.write_clean(source, copy, volume=deface.masker(keep.ravel(order='F'), header['endian'], 4))
    deface.check_copy(source, copy, keep.ravel(order='F'))
    assert not np.asanyarray(nib.load(str(copy)).dataobj)[3, 3].any()
    changed = data.copy()
    changed[3, 3] = 0
    changed[0, 0, 0, 1] = 7
    nib.save(nib.Nifti1Image(changed, affine), str(copy))
    with pytest.raises(ValueError, match='outside the face mask'):
        deface.check_copy(source, copy, keep.ravel(order='F'))


# ---- FSL's side, without FSL -----------------------------------------------------------------------------------------

def test_the_flirt_command_lines():
    assert fsl.template_command('flirt', 'T', 'I', 'M') == ['flirt', '-in', 'T', '-ref', 'I', '-omat', 'M', '-cost',
                                                            'mutualinfo']
    assert fsl.rigid_command('flirt', 'R', 'I', 'M') == [
        'flirt', '-in', 'R', '-ref', 'I', '-omat', 'M', '-dof', '6', '-usesqform', '-nosearch', '-cost', 'mutualinfo']
    assert fsl.rigid_command('flirt', 'R', 'I', 'M', 'corratio')[-3:] == ['-nosearch', '-cost', 'corratio']  # 2c's
    assert fsl.rigid_command('flirt', 'R', 'I', 'M', 'mutualinfo', search=True) == [
        'flirt', '-in', 'R', '-ref', 'I', '-omat', 'M', '-dof', '6', '-usesqform', '-searchrx', '-20', '20',
        '-searchry', '-20', '20', '-searchrz', '-20', '20', '-cost', 'mutualinfo']
    assert fsl.resample_command('flirt', 'F', 'I', 'M', 'O') == [
        'flirt', '-in', 'F', '-ref', 'I', '-applyxfm', '-init', 'M', '-interp', 'nearestneighbour', '-out', 'O']


@pytest.mark.parametrize('flip_moving, flip_fixed', [(False, False), (True, False), (False, True), (True, True)])
def test_a_flirt_matrix_that_keeps_the_headers_is_the_identity_in_world_space(tmp_path, flip_moving, flip_fixed):
    """The matrix flirt starts from with -usesqform maps each image's FSL coordinates through the headers: as a world
    transform it is the identity, whichever way each image is stored (FSL flips x of a neurological image)."""
    def image(name, flip, zooms, shape, offset):
        affine = np.diag([*zooms, 1.0])
        affine[:3, 3] = offset
        if flip:
            affine[0, 0] *= -1
        path = tmp_path / name
        nib.save(nib.Nifti1Image(np.zeros(shape, dtype=np.int16), affine), str(path))
        return path
    moving = image('moving.nii.gz', flip_moving, (1.0, 1.0, 1.2), (8, 9, 10), (-4.0, -5.0, -6.0))
    fixed = image('fixed.nii.gz', flip_fixed, (2.0, 2.5, 3.0), (6, 5, 4), (7.0, -3.0, 1.0))
    s_moving, a_moving = fsl.scaled(nib.load(str(moving)))
    s_fixed, a_fixed = fsl.scaled(nib.load(str(fixed)))
    start = s_fixed @ np.linalg.inv(a_fixed) @ a_moving @ np.linalg.inv(s_moving)
    assert np.allclose(fsl.world_transform(start, moving, fixed), np.eye(4))
    shifted = np.eye(4)
    shifted[1, 3] = 30.0
    moved = s_fixed @ np.linalg.inv(a_fixed) @ shifted @ a_moving @ np.linalg.inv(s_moving)
    assert np.allclose(fsl.world_transform(moved, moving, fixed), shifted)
    corners = np.array([[0, 10, 0, 10], [0, 0, 10, 10], [0, 0, 0, 0], [1, 1, 1, 1]], dtype=float)
    assert deface.displacement(shifted, corners) == pytest.approx(30.0)


# ---- registration on copies of about 1 mm ----------------------------------------------------------------------------

def fine_image(path, data, zooms, origin, slope=None):
    """A NIfTI file with a diagonal affine, x stored right to left (as scanners write it), sform and qform code 1."""
    affine = np.diag([-zooms[0], zooms[1], zooms[2], 1.0])
    affine[:3, 3] = origin
    img = nib.Nifti1Image(data, affine)
    img.set_sform(affine, code=1)
    img.set_qform(affine, code=1)
    if slope is not None:
        img.header.set_slope_inter(*slope)
    nib.save(img, str(path))
    return Path(path)


def test_block_factors_bring_a_fine_axis_to_about_1_mm():
    assert fsl.block_factors((0.23, 0.31, 0.45)) == (4, 3, 2)
    assert fsl.block_factors((0.5, 0.74, 0.75)) == (2, 1, 1)
    assert fsl.block_factors((0.94, 1.0, 4.0)) == (1, 1, 1)


def test_a_block_averaged_copy_holds_block_means_at_block_centres(tmp_path):
    """0.23 x 0.45 x 1.2 mm voxels become blocks of 4 x 2 x 1: each copy voxel is its block's mean, with the scaling
    applied, and sits at its block's centre in world millimetres; the voxels left over at an axis's end are dropped."""
    rng = np.random.default_rng(7)
    data = rng.integers(0, 1000, size=(13, 10, 7)).astype(np.int16)
    native = fine_image(tmp_path / 'fine.nii.gz', data, (0.23, 0.45, 1.2), (30.0, -20.0, 5.0), slope=(2.0, 3.0))
    copy = fsl.block_average(native, tmp_path / 'fine_coarse.nii.gz')
    assert copy == tmp_path / 'fine_coarse.nii.gz'
    small, big = nib.load(str(copy)), nib.load(str(native))
    assert small.shape == (3, 5, 7) and small.get_data_dtype() == np.float32
    assert np.allclose(small.header.get_zooms(), (0.92, 0.9, 1.2))
    assert (int(small.header['sform_code']), int(small.header['qform_code'])) == (1, 1)
    assert np.allclose(small.get_qform(), small.affine) and np.allclose(small.get_sform(), small.affine)
    values, scaled = small.get_fdata(), big.get_fdata()
    for i, j, k in np.ndindex(small.shape):
        block = [(a, b, k) for a in range(4 * i, 4 * i + 4) for b in range(2 * j, 2 * j + 2)]
        assert values[i, j, k] == pytest.approx(np.mean([scaled[v] for v in block]), rel=1e-6)
        centre = np.mean([big.affine @ [*v, 1] for v in block], axis=0)
        assert np.allclose(small.affine @ [i, j, k, 1], centre)


def test_an_image_no_finer_than_075_mm_is_not_copied_and_its_matrices_stay(tmp_path):
    native = fine_image(tmp_path / 'a.nii.gz', np.ones((6, 6, 6), dtype=np.int16), (0.9, 0.9, 4.0), (1.0, 2.0, 3.0))
    other = fine_image(tmp_path / 'b.nii.gz', np.ones((5, 5, 5), dtype=np.int16), (1.0, 1.0, 1.0), (0.0, 0.0, 0.0))
    assert fsl.block_average(native, tmp_path / 'a_coarse.nii.gz') == native
    assert not (tmp_path / 'a_coarse.nii.gz').exists()
    matrix = np.array([[1.0, 0.02, 0, 3.5], [-0.02, 1.0, 0, -1.25], [0, 0, 1.0, 7.0], [0, 0, 0, 1]])
    assert fsl.native_matrix(matrix, native, other, native, other) is matrix


def test_a_world_transform_and_back_is_the_same_flirt_matrix(tmp_path):
    moving = fine_image(tmp_path / 'm.nii.gz', np.zeros((8, 9, 10), dtype=np.int16), (0.5, 0.5, 1.2), (4, -5, 6))
    fixed = fine_image(tmp_path / 'f.nii.gz', np.zeros((6, 5, 4), dtype=np.int16), (2.0, 2.5, 3.0), (7, -3, 1))
    angle = np.radians(4.0)
    matrix = np.array([[np.cos(angle), -np.sin(angle), 0, 3.5], [np.sin(angle), np.cos(angle), 0, -1.25],
                       [0, 0, 1, 7.0], [0, 0, 0, 1]])
    assert np.allclose(fsl.flirt_matrix(fsl.world_transform(matrix, moving, fixed), moving, fixed), matrix)


def test_a_matrix_found_on_copies_is_the_native_one_for_a_pure_translation(tmp_path):
    """For images stored right to left with diagonal affines, FSL's scaled millimetres are -(x - origin), y - origin
    and z - origin, so a world translation t is the flirt matrix that moves by S (origin_moving + t - origin_fixed),
    S = diag(-1, 1, 1), whatever the voxel sizes. Found on the copies (their own origins), it must come back to the
    native images' matrix."""
    t = np.array([3.0, -2.0, 5.0])

    def expected(moving, fixed):
        out = np.eye(4)
        out[:3, 3] = np.array([-1.0, 1.0, 1.0]) * (nib.load(str(moving)).affine[:3, 3] + t
                                                    - nib.load(str(fixed)).affine[:3, 3])
        return out
    moving = fine_image(tmp_path / 'm.nii.gz', np.ones((24, 20, 9), dtype=np.int16), (0.23, 0.45, 3.0),
                        (30.0, -20.0, 5.0))
    fixed = fine_image(tmp_path / 'f.nii.gz', np.ones((20, 20, 9), dtype=np.int16), (0.5, 0.31, 1.0), (1.0, 2.0, -4.0))
    moving_copy = fsl.block_average(moving, tmp_path / 'm_coarse.nii.gz')
    fixed_copy = fsl.block_average(fixed, tmp_path / 'f_coarse.nii.gz')
    assert moving_copy != moving and fixed_copy != fixed
    on_copies = expected(moving_copy, fixed_copy)  # what flirt gives for t on the copies
    assert not np.allclose(on_copies, expected(moving, fixed))  # the copies' origins moved to their blocks' centres
    assert np.allclose(fsl.native_matrix(on_copies, moving_copy, fixed_copy, moving, fixed), expected(moving, fixed))
    world = np.eye(4)
    world[:3, 3] = t
    assert np.allclose(fsl.world_transform(on_copies, moving_copy, fixed_copy), world)


def test_measure_finds_the_centres_and_the_head_box_as_argwhere_does(tmp_path):
    rng = np.random.default_rng(3)
    data = (rng.random((9, 11, 7)) * 100).astype(np.float32)
    data[:2], data[:, -1] = 0, 0
    image = fine_image(tmp_path / 'i.nii.gz', data, (1.0, 1.2, 2.0), (5.0, -6.0, 7.0))
    keep = np.ones(data.shape, dtype=np.uint8)
    keep[4:, 6:, :3] = 0
    nib.save(nib.Nifti1Image(keep, nib.load(str(image)).affine), str(tmp_path / 'k.nii.gz'))
    facts = deface.measure(image, tmp_path / 'k.nii.gz')
    affine = nib.load(str(image)).affine
    head = data >= 0.1 * np.percentile(data, 99)
    removed = head & (keep == 0)
    centre = lambda mask: affine[:3, :3] @ np.argwhere(mask).mean(axis=0) + affine[:3, 3]  # noqa: E731
    low, high = np.argwhere(head).min(axis=0), np.argwhere(head).max(axis=0)
    corners = affine @ np.array([[x, y, z, 1.0] for x in (low[0], high[0]) for y in (low[1], high[1])
                                 for z in (low[2], high[2])]).T
    assert facts['head'] == int(head.sum()) and facts['removed'] == pytest.approx(removed.sum() / head.sum())
    assert facts['front_mm'] == pytest.approx(float((centre(removed) - centre(head))[1]))
    assert np.allclose(facts['corners'], corners)
    assert np.array_equal(facts['keep'], keep > 0)


FAKE_FLIRT = """#!{python}
import os, sys, time
import nibabel as nib, numpy as np
args = sys.argv[1:]
if args == ['-version']:
    print('FLIRT version 6.0')
    sys.exit(0)
if os.environ.get('FAKE_FLIRT_LOG'):
    open(os.environ['FAKE_FLIRT_LOG'], 'a').write(' '.join(args) + '\\n')
time.sleep(float(os.environ.get('FAKE_FLIRT_SLEEP', '0')))
if os.environ.get('FAKE_FLIRT_EXIT'):
    sys.exit(int(os.environ['FAKE_FLIRT_EXIT']))
assert os.environ['FSLOUTPUTTYPE'] == 'NIFTI_GZ'
value = lambda name: args[args.index(name) + 1]


def scaled(img):  # FSL's scaled millimetres: voxel sizes, x flipped for an image stored neurologically
    zooms = [abs(float(z)) for z in img.header.get_zooms()[:3]]
    out = np.diag(zooms + [1.0])
    if np.linalg.det(img.affine[:3, :3]) > 0:
        flip = np.eye(4)
        flip[0, 0], flip[0, 3] = -1.0, (img.shape[0] - 1) * zooms[0]
        out = flip @ out
    return out


if '-omat' in args:
    matrix = np.eye(4)
    if '-usesqform' in args:  # a registration that keeps what the headers say
        moving, fixed = nib.load(value('-in')), nib.load(value('-ref'))
        matrix = scaled(fixed) @ np.linalg.inv(fixed.affine) @ moving.affine @ np.linalg.inv(scaled(moving))
    open(value('-omat'), 'w').write(''.join(' '.join(repr(float(x)) for x in row) + '\\n' for row in matrix))
if '-applyxfm' in args:
    ref = nib.load(value('-ref'))
    keep = np.ones(ref.shape[:3], dtype=np.uint8)
    keep[:, -2:, :2] = 0
    nib.save(nib.Nifti1Image(keep, ref.affine), value('-out'))
"""


@pytest.fixture
def fake_flirt(tmp_path, monkeypatch):
    """FAKE_FLIRT on PATH, FSLDIR with a version file, and pydeface's two files (small NIfTI images): what export's
    defacing needs, without FSL. POSIX only. Returns the log file the fake flirt writes each call's arguments to."""
    if os.name == 'nt':
        pytest.skip('a fake flirt on PATH needs POSIX (FSL has no Windows build)')
    bin_ = tmp_path / 'bin'
    bin_.mkdir()
    (bin_ / 'flirt').write_text(FAKE_FLIRT.format(python=sys.executable))
    (bin_ / 'flirt').chmod(0o755)
    monkeypatch.setenv('PATH', f'{bin_}{os.pathsep}{os.environ["PATH"]}')
    monkeypatch.setenv('FSLDIR', str(tmp_path / 'fsl'))
    (tmp_path / 'fsl' / 'etc').mkdir(parents=True)
    (tmp_path / 'fsl' / 'etc' / 'fslversion').write_text('6.0.7.18:0123abcd\n')
    data = tmp_path / 'pydeface'
    data.mkdir()
    for name in (fsl.TEMPLATE, fsl.FACEMASK):
        fine_image(data / name, np.ones((10, 12, 10), dtype=np.uint8), (2.0, 2.0, 2.0), (90.0, -126.0, -72.0))
    monkeypatch.setattr(fsl, 'pydeface_data', lambda: (data / fsl.TEMPLATE, data / fsl.FACEMASK))
    log = tmp_path / 'flirt_calls.log'
    monkeypatch.setenv('FAKE_FLIRT_LOG', str(log))
    return log


def test_fsl_tools_run_flirt_with_a_stop_a_time_limit_and_its_failures(tmp_path, monkeypatch, fake_flirt):
    image = tmp_path / 'image.nii.gz'
    nib.save(nib.Nifti1Image(np.ones((6, 6, 6), dtype=np.int16), np.diag([20.0, 20.0, 20.0, 1.0])), str(image))
    stop = export._Stop(threading.Event())
    run_work = tmp_path / 'run_work'
    tools = fsl.FslTools(stop, run_work)
    # The edge-padded face mask, written once into the run's work folder: 40 voxels of 2 mm on every side, so P moves
    # 80 mm back along each axis.
    assert tools.padded == run_work / fsl.PADDED and nib.load(str(tools.padded)).shape == (90, 92, 90)
    pad = np.eye(4)
    pad[:3, 3] = -80.0
    assert np.allclose(tools.padded_to_mask, pad)
    work = tmp_path / 'work'
    work.mkdir()
    registered = tools.template_mask(image, work)
    assert not np.asanyarray(nib.load(str(registered['mask'])).dataobj)[:, -2:, :2].any()
    assert registered['copy'] == image  # 20 mm voxels: no copy
    mask, world = tools.rigid_mask(image, registered, image, work)
    assert Path(mask).is_file() and np.allclose(world, np.eye(4))
    calls = [line.split() for line in fake_flirt.read_text().splitlines()]
    assert [c[c.index('-ref') + 1] for c in calls] == [str(image)] * 4
    assert '-nosearch' in calls[2] and calls[2][calls[2].index('-cost') + 1] == 'mutualinfo'
    # Each resampling reads the padded copy, through the template's matrix times P (and the rigid one before them).
    assert [calls[k][calls[k].index('-in') + 1] for k in (1, 3)] == [str(tools.padded)] * 2
    assert calls[1][calls[1].index('-init') + 1] == str(work / 'template_mask.mat')
    template = fsl.read_matrix(registered['matrix'])
    assert np.allclose(fsl.read_matrix(work / 'template_mask.mat'), template @ pad, atol=1e-6)
    assert np.allclose(fsl.read_matrix(work / 'rigid_mask.mat'), template @ pad, atol=1e-6)  # the rigid move: none
    # A 0.5 mm image: flirt registers its copy (blocks of 2), and the mask is resampled into the native grid through
    # the matrix carried back: the copy's identity is a shift of half a native voxel, 0.25 mm on each axis (x stored
    # right to left, so FSL's x runs the other way).
    fine = fine_image(tmp_path / 'fine.nii.gz', np.ones((12, 12, 12), dtype=np.int16), (0.5, 0.5, 0.5), (3, -3, 0))
    fine_work = tmp_path / 'fine_work'
    fine_work.mkdir()
    fake_flirt.write_text('')
    registered = tools.template_mask(fine, fine_work)
    assert registered['copy'] == fine_work / 'fine_coarse.nii.gz'
    assert nib.load(str(registered['copy'])).shape == (6, 6, 6)
    shift = np.eye(4)
    shift[:3, 3] = 0.25
    assert np.allclose(fsl.read_matrix(registered['matrix']), shift, atol=1e-6)
    mask, world = tools.rigid_mask(fine, registered, fine, fine_work)
    assert nib.load(str(mask)).shape == (12, 12, 12) and np.allclose(world, np.eye(4), atol=1e-6)
    calls = [line.split() for line in fake_flirt.read_text().splitlines()]
    assert [Path(c[c.index('-ref') + 1]).name for c in calls] == [
        'fine_coarse.nii.gz', 'fine.nii.gz', 'fine_coarse.nii.gz', 'fine.nii.gz']
    assert calls[2][calls[2].index('-in') + 1] == str(registered['copy'])
    assert np.allclose(fsl.read_matrix(fine_work / 'rigid_mask.mat'), shift @ pad, atol=1e-6)
    versions = tools.versions()
    assert (versions['fsl'], versions['flirt']) == ('6.0.7.18', 'FLIRT version 6.0')
    monkeypatch.setenv('FAKE_FLIRT_EXIT', '1')
    with pytest.raises(deface.Failed, match='deface_tool_failed'):
        tools.template_mask(image, work)
    monkeypatch.delenv('FAKE_FLIRT_EXIT')
    monkeypatch.setenv('FAKE_FLIRT_SLEEP', '30')
    monkeypatch.setattr(fsl, 'FLIRT_TIMEOUT', 1)
    tools = fsl.FslTools(stop, run_work)
    with pytest.raises(deface.Failed, match='deface_tool_failed'):
        tools.template_mask(image, work)
    stop.event.set()
    with pytest.raises(deface.Stopped):
        tools.template_mask(image, work)


# ---- the face mask beyond the template's field of view ---------------------------------------------------------------

def fsl_mm(img):
    """FSL's scaled millimetres of a nibabel image, written here apart from fsl.scaled: voxel sizes, and x flipped for
    an image stored neurologically (a positive determinant)."""
    zooms = [abs(float(z)) for z in img.header.get_zooms()[:3]]
    out = np.diag(zooms + [1.0])
    if np.linalg.det(img.affine[:3, :3]) > 0:
        flip = np.eye(4)
        flip[0, 0], flip[0, 3] = -1.0, (img.shape[0] - 1) * zooms[0]
        out = flip @ out
    return out


def flirt_resample(source, ref, matrix, out):
    """flirt -applyxfm -interp nearestneighbour in numpy: each voxel of ref's grid takes the value of source's nearest
    voxel through matrix (source's FSL millimetres to ref's), and 0 outside source's field of view, as flirt fills."""
    src, grid = nib.load(str(source)), nib.load(str(ref))
    data = np.asanyarray(src.dataobj)
    ijk = np.indices(grid.shape[:3]).reshape(3, -1)
    to_source = np.linalg.inv(fsl_mm(src)) @ np.linalg.inv(matrix) @ fsl_mm(grid)
    uvw = np.rint(to_source[:3, :3] @ ijk + to_source[:3, 3:]).astype(int)
    inside = np.all((uvw >= 0) & (uvw < np.array(data.shape[:3])[:, None]), axis=0)
    values = np.zeros(ijk.shape[1], dtype=data.dtype)
    values[inside] = data[tuple(uvw[:, inside])]
    nib.save(nib.Nifti1Image(values.reshape(grid.shape[:3]), grid.affine), str(out))
    return Path(out)


def flirt_in_process(calls):
    """convert.run_converter for FslTools without FSL, on any platform: a registration keeps what the headers say, and
    a resampling is flirt_resample. Each call's arguments are added to calls."""
    def run(command, log, env, stop, timeout):
        args = [str(a) for a in command[1:]]
        calls.append(args)
        value = lambda name: args[args.index(name) + 1]  # noqa: E731
        if '-omat' in args:
            moving, fixed = nib.load(value('-in')), nib.load(value('-ref'))
            fsl.write_matrix(value('-omat'), fsl_mm(fixed) @ np.linalg.inv(fixed.affine) @ moving.affine
                             @ np.linalg.inv(fsl_mm(moving)))
        if '-applyxfm' in args:
            flirt_resample(value('-in'), value('-ref'), fsl.read_matrix(value('-init')), value('-out'))
        return 0, None
    return run


def world_grid(img):
    """Each voxel's world x, y and z in millimetres: (3, *shape)."""
    ijk = np.indices(img.shape[:3]).reshape(3, -1)
    return (img.affine[:3, :3] @ ijk + img.affine[:3, 3:4]).reshape((3,) + img.shape[:3])


def saved(path, data, affine):
    img = nib.Nifti1Image(data, affine)
    img.set_sform(affine, code=1)
    img.set_qform(affine, code=1)
    nib.save(img, str(path))
    return Path(path)


@pytest.mark.parametrize('flip', [False, True])
def test_the_padded_face_mask_keeps_every_voxel_in_place_and_repeats_its_edges(tmp_path, flip):
    """pad 10 mm on 1 x 0.98 x 2.5 mm voxels: 10, 10 and 4 voxels. Stored either way along x (FSL flips x of a
    neurological image), P is the same translation, minus the pad in mm on each axis."""
    rng = np.random.default_rng(5)
    data = rng.integers(0, 2, size=(6, 7, 5)).astype(np.float32)
    affine = np.diag([-1.0 if flip else 1.0, 0.98, 2.5, 1.0])
    affine[:3, 3] = (12.0, -30.0, -20.0)
    mask = saved(tmp_path / 'facemask.nii.gz', data, affine)
    padded, P = fsl.pad_face_mask(mask, tmp_path / 'padded.nii.gz', 10.0)
    img = nib.load(str(padded))
    pad = np.array([10, 10, 4])
    assert padded == tmp_path / 'padded.nii.gz' and img.shape == (26, 27, 13) and img.get_data_dtype() == np.uint8
    assert np.allclose(img.header.get_zooms(), (1.0, 0.98, 2.5))
    assert (int(img.header['sform_code']), int(img.header['qform_code'])) == (1, 1)
    values = np.asanyarray(img.dataobj)
    # Every original voxel keeps its world position and its value.
    ijk = np.indices(data.shape).reshape(3, -1)
    assert np.allclose(img.affine[:3, :3] @ (ijk + pad[:, None]) + img.affine[:3, 3:], affine[:3, :3] @ ijk
                       + affine[:3, 3:])
    assert np.array_equal(values[10:16, 10:17, 4:9], data.astype(np.uint8))
    # Every other voxel holds the value of the nearest edge voxel, on each side of each axis (and in the corners).
    nearest = [np.clip(np.arange(n) - p, 0, m - 1) for n, p, m in zip(values.shape, pad, data.shape)]
    assert np.array_equal(values, data[np.ix_(*nearest)].astype(np.uint8))
    assert (values[:10] == values[10]).all() and (values[-10:] == values[-11]).all()
    assert (values[:, :, :4] == values[:, :, 4:5]).all() and (values[:, :, -4:] == values[:, :, -5:-4]).all()
    # P: the closed form for a diagonal affine, and S_mask A_mask^-1 A_padded S_padded^-1 with this file's own FSL mm.
    closed = np.eye(4)
    closed[:3, 3] = -pad * np.array([1.0, 0.98, 2.5])
    assert np.allclose(P, closed)
    assert np.allclose(P, fsl_mm(nib.load(str(mask))) @ np.linalg.inv(affine) @ img.affine
                       @ np.linalg.inv(fsl_mm(img)))


def test_beyond_the_templates_field_the_mask_continues_from_its_edges(tmp_path, monkeypatch):
    """A template of 2 mm (stored RAS, as pydeface's) whose face band is y > 10 mm and z < 10 mm: it touches the front,
    the front of the bottom and both sides, not the back or the top. The target (4 mm, stored right to left) reaches
    24 mm below the template's field and 14 mm in front of it, and its head goes on down into a neck behind the band.
    With flirt's zero fill, everything outside the field is removed and the front check fails; from the padded copy,
    the rows below take the edge values (the front band removed, the back kept), and the check passes."""
    affine = np.diag([2.0, 2.0, 2.0, 1.0])
    affine[:3, 3] = (-19.0, -29.0, -9.0)  # voxel centres x -19..19, y -29..29, z -9..39 mm
    shape = (20, 30, 25)
    x, y, z = world_grid(nib.Nifti1Image(np.zeros(shape, dtype=np.uint8), affine))
    data = tmp_path / 'pydeface'
    data.mkdir()
    saved(data / fsl.TEMPLATE, np.full(shape, 100, dtype=np.int16), affine)
    saved(data / fsl.FACEMASK, (~((y > 10) & (z < 10))).astype(np.uint8), affine)
    monkeypatch.setattr(fsl, 'pydeface_data', lambda: (data / fsl.TEMPLATE, data / fsl.FACEMASK))
    calls = []
    monkeypatch.setattr(fsl.convert, 'run_converter', flirt_in_process(calls))
    target_affine = np.diag([-4.0, 4.0, 4.0, 1.0])
    target_affine[:3, 3] = (17.0, -29.0, -33.0)  # centres x 17..-19, y -29..43, z -33..39 mm
    grid = nib.Nifti1Image(np.zeros((10, 19, 19), dtype=np.int16), target_affine)
    X, Y, Z = world_grid(grid)
    head = ((Z >= -9) & (Y <= 29)) | ((Z >= -9) & (Z <= 15) & (Y <= 33)) | ((Z < -9) & (Y >= -25) & (Y <= -5))
    target = saved(tmp_path / 'target.nii.gz', np.where(head, 100, 0).astype(np.int16), target_affine)
    tools = fsl.FslTools(export._Stop(threading.Event()), tmp_path / 'run_work')
    work = tmp_path / 'work'
    work.mkdir()
    registered = tools.template_mask(target, work)
    template = fsl.read_matrix(registered['matrix'])
    assert np.allclose(fsl.read_matrix(work / 'template_mask.mat'), template @ tools.padded_to_mask, atol=1e-6)
    assert calls[1][calls[1].index('-in') + 1] == str(tools.padded)
    keep = np.asanyarray(nib.load(str(registered['mask'])).dataobj) > 0
    below, in_front = Z < -10, Y > 30  # outside the template's field (its voxels reach 1 mm past their centres)
    assert below.any() and in_front.any()
    assert np.array_equal(keep[below], (Y <= 10)[below])  # the front band removed, the back of the neck kept
    assert np.array_equal(keep[in_front], (Z >= 10)[in_front])  # the band goes on forward, the forehead kept
    inside = ~below & ~in_front
    assert np.array_equal(keep[inside], ~((Y > 10) & (Z < 10))[inside])
    # What 2c did: the face mask itself through the template's matrix, zero filled outside its field.
    zero = flirt_resample(data / fsl.FACEMASK, target, template, tmp_path / 'zero_filled.nii.gz')
    zero_keep = np.asanyarray(nib.load(str(zero)).dataobj) > 0
    assert not zero_keep[below].any() and not zero_keep[in_front].any()
    assert np.array_equal(zero_keep[inside], keep[inside])
    before, after = deface.measure(target, zero), deface.measure(target, registered['mask'])
    assert before['front_mm'] < deface.FACE_FRONT_MM and deface.template_reason(before) == 'mask_not_at_face'
    assert after['front_mm'] >= deface.FACE_FRONT_MM and deface.template_reason(after) is None
    assert after['removed'] < before['removed']
    # The rigid step carries the mask the same way into another grid (2 mm, stored RAS, with no move).
    other_affine = np.diag([2.0, 2.0, 2.0, 1.0])
    other_affine[:3, 3] = (-17.0, -27.0, -31.0)
    other = saved(tmp_path / 'other.nii.gz', np.ones((18, 36, 36), dtype=np.int16), other_affine)
    mask = tools.carried_mask(np.eye(4), target, registered, other, work)
    assert np.allclose(fsl.read_matrix(work / 'rigid_mask.mat'),
                       fsl.flirt_matrix(np.eye(4), target, other) @ template @ tools.padded_to_mask, atol=1e-6)
    ox, oy, oz = world_grid(nib.load(str(other)))
    carried = np.asanyarray(nib.load(str(mask)).dataobj) > 0
    assert np.array_equal(carried, ~((oy > 10) & (oz < 10)))


def test_a_long_qc_title_wraps_and_its_row_grows(tmp_path):
    """A fallback row's title carries its first try: it goes on to a second line, broken between its parts, and the
    row grows by a line. No line drawn is longer than its size allows."""
    affine = np.diag([2.0, 2.0, 2.0, 1.0])
    source = saved(tmp_path / 'source.nii.gz', np.arange(8 * 8 * 8, dtype=np.int16).reshape((8, 8, 8)), affine)
    keep = np.ones(8 * 8 * 8, dtype=bool)
    keep[:64] = False
    long = {'name': 'sub-001_ses-01_acq-swi_part-mag_T2starw.nii.gz', 'method': 'template_per_scan',
            'removed': 0.123, 'displacement': 597.0, 'first_try': 'rigid: registration_implausible (597.0 mm)',
            'no_face': True, 'source': source, 'volume': 0, 'keep': keep}
    short = dict(long, name='sub-001_ses-01_T1w.nii.gz', method='template', first_try='', no_face=False)
    left = [('sub-001_ses-01_acq-swi_part-phase_T2starw.nii.gz', 'set_member_left_out')]
    pages = {}
    for name, row in (('long', long), ('short', short)):
        drawn = qc.page(tmp_path / f'{name}.png', 'sub-7701  ses-20150310', [row], left)
        assert drawn and all(len(text) <= qc.fits(size) for text, size in drawn)
        titles = [text for text, size in drawn if size == qc.TITLE_PT]
        assert qc.SEPARATOR.join(titles) == qc.SEPARATOR.join(qc.title_parts(row))  # nothing cut
        pages[name] = (titles, (tmp_path / f'{name}.png').read_bytes())
    titles, png = pages['long']
    assert len(titles) == 2 and len(pages['short'][0]) == 1
    assert titles[1] == 'first try rigid: registration_implausible (597.0 mm)  ·  no face in view'
    height = int.from_bytes(png[20:24], 'big')  # the PNG's IHDR: width, then height
    assert abs(height - int.from_bytes(pages['short'][1][20:24], 'big') - round(100 * qc.LINE_IN)) <= 1
    # A part longer than a line is broken inside it; parts that fit stay whole.
    assert [len(line) for line in qc.wrap(['x' * 250], qc.TITLE_PT)] == [105, 105, 40]
    assert qc.wrap(['a', 'b'], qc.TITLE_PT) == ['a  ·  b']


# ---- the pilot tools (tools/realdata) --------------------------------------------------------------------------------

def realdata_tool(name):
    path = Path(__file__).resolve().parents[1] / 'tools' / 'realdata' / f'{name}.py'
    spec = importlib.util.spec_from_file_location(f'realdata_{name}', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_rows(path, rows):
    with Path(path).open('w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def test_the_pilot_summary_counts_each_scan_once_and_describes_the_grids(tmp_path, capsys):
    """A report as 2c writes it: defacing.csv and omitted.csv name scans alike, so a scan left out while defacing is
    counted once; with --export and --bids-root the grids' sizes come from the headers."""
    report, out, root = tmp_path / 'report', tmp_path / 'out', tmp_path / 'BIDS'
    report.mkdir()
    visit, source_visit = 'sub-001/ses-01/', 'sub-7701/ses-20150310/'
    names = {'T1w': 'anat/sub-001_ses-01_T1w.nii.gz', 'ce': 'anat/sub-001_ses-01_ce-gadolinium_T1w.nii.gz',
             'FLAIR': 'anat/sub-001_ses-01_FLAIR.nii.gz', 'dwi': 'dwi/sub-001_ses-01_dwi.nii.gz',
             'epi': 'fmap/sub-001_ses-01_acq-dwi_dir-j_epi.nii.gz', 'T2w': 'anat/sub-001_ses-01_T2w.nii.gz'}

    def row(key, group, method, image, seconds, outcome='defaced', moved='', first=''):
        return {'export': visit + names[key], 'suffix': names[key][:-7].rsplit('_', 1)[1], 'group': group,
                'method': method, 'image': visit + names[image], 'head_voxels': 1000, 'removed_percent': 8.5,
                'displacement_mm': moved, 'no_face_in_view': 'false', 'seconds': seconds, 'outcome': outcome,
                'first_try': first}
    implausible = 'rigid: registration_implausible (41.3 mm)'
    write_rows(report / 'defacing.csv', [
        row('T1w', 0, 'template', 'T1w', 300), row('ce', 0, 'reference', 'T1w', 2),
        row('FLAIR', 1, 'rigid', 'FLAIR', 120, moved=3.2),
        row('dwi', 2, 'template_per_scan', 'dwi', 500, moved=41.3, first=implausible),
        row('epi', 2, 'template_per_scan', 'dwi', 3, moved=41.3, first=implausible),
        row('T2w', 3, 'template_per_scan', 'T2w', 1800, outcome='mask_not_at_face', first='rigid: deface_tool_failed')])
    write_rows(report / 'omitted.csv', [
        {'source': source_visit + 'anat/sub-7701_ses-20150310_rec-mip_angio.nii.gz',
         'export': visit + 'anat/sub-001_ses-01_rec-mip_angio.nii.gz', 'reason': 'projection_not_defaceable'},
        {'source': source_visit + 'anat/sub-7701_ses-20150310_T2w.nii.gz', 'export': visit + names['T2w'],
         'reason': 'mask_not_at_face'}])
    (report / 'options.json').write_text(json.dumps({
        'outcome': 'ok', 'options': {'mode': 'dua', 'defacing': True, 'workers': 8}, 'seconds': 2900.5,
        'counts': {'subjects': 1, 'sessions': 1, 'files': 15, 'defaced': 5, 'omitted': 2},
        'seconds_by_phase': {'plan': 1.5, 'copy': 2800.0, 'tables': 0.5, 'leak_check': 98.5}}))
    for key, shape, zooms in (('T1w', (12, 16, 20), (1.0, 0.5, 0.5)), ('FLAIR', (16, 16, 5), (0.45, 0.45, 4.0)),
                              ('dwi', (8, 8, 5, 3), (2.0, 2.0, 4.0))):
        (out / visit / names[key]).parent.mkdir(parents=True, exist_ok=True)
        fine_image(out / visit / names[key], np.zeros(shape, dtype=np.int16), zooms, (0, 0, 0))
    (root / source_visit / 'anat').mkdir(parents=True)
    fine_image(root / source_visit / 'anat/sub-7701_ses-20150310_T2w.nii.gz', np.zeros((20, 20, 6), dtype=np.int16),
               (0.57, 0.57, 5.0), (0, 0, 0))
    summary = realdata_tool('export_pilot_summary')
    assert summary.main([str(report), '--export', str(out), '--bids-root', str(root)]) == 0
    printed = capsys.readouterr().out
    lines = [' '.join(line.split()) for line in printed.splitlines()]
    assert 'Counts: subjects 1, sessions 1, files 15, defaced 5, omitted 2' in lines
    # Each scan once: the T2w is left out by its fallback's reason, and the TOF projection before defacing.
    assert 'T2w 0 0 1' in lines and 'angio 0 1 0' in lines
    assert 'rigid: deface_tool_failed 0 1' in lines and 'rigid: registration_implausible 2 0' in lines
    assert 'T1w, template 1 1 0 300 300 0.00 1' in lines
    assert 'FLAIR, rigid 1 1 0 120 120 0.00 4' in lines
    assert 'dwi, rigid, then template 1 1 0 500 500 0.00 4' in lines
    assert 'T2w, rigid, then template 1 0 1 1800 1800 0.00 5' in lines
    assert 'over 3 mm 0 1 0 0 1' in lines and 'up to 1.5 mm 0 0 0 0 0' in lines
    slowest = lines[lines.index('The 4 slowest grids') + 1:]
    assert slowest[0] == 'T2w, rigid, then template: 20 x 20 x 6, 0.57 x 0.57 x 5 mm: 1800 s, mask_not_at_face'
    assert slowest[3] == 'FLAIR, rigid: 16 x 16 x 5, 0.45 x 0.45 x 4 mm: 120 s, defaced, moved 3.2 mm'
    assert '7701' not in printed and 'sub-' not in printed and '2015' not in printed
    # A report from Step 2b named the scans of defacing.csv without the visit's folder: read alike.
    rows = report_rows(report / 'defacing.csv')
    write_rows(report / 'defacing.csv', [dict(r, export=r['export'][len(visit):], image=r['image'][len(visit):])
                                         for r in rows])
    assert summary.main([str(report), '--export', str(out), '--bids-root', str(root)]) == 0
    assert capsys.readouterr().out == printed


def test_compare_registration_runs_every_variant_and_removes_its_work_folder(root, tmp_path, capsys, monkeypatch,
                                                                             fake_flirt):
    compare = realdata_tool('compare_registration')
    work = tmp_path / 'compare_work'
    assert compare.main(['--bids-root', str(root), '--work', str(root / 'work')]) == 2
    assert compare.main(['--bids-root', str(root), '--work', str(tmp_path)]) == 2  # not empty
    assert 'inside the BIDS root' in capsys.readouterr().err and not (root / 'work').exists()
    assert compare.main(['--bids-root', str(root), '--work', str(work), '--workers', '2']) == 0
    printed = capsys.readouterr().out
    lines = [' '.join(line.split()) for line in printed.splitlines()]
    assert lines[0] == ('Visits: 3 compared, 1 without a reference (skipped); 4 grids compared, 0 not measured (no '
                        'signal or unreadable)')
    # The fake flirt keeps the headers and draws one mask: every variant moves nothing and matches (d).
    for name in 'abc':
        table = lines[lines.index(next(line for line in lines if line.startswith(f'({name}) '))) + 1:][:4]
        assert sum(int(line.split()[-6]) for line in table[1:]) == 4  # the 0-2 column
    assert '(a) 4 0 0 0' in lines and '(c) 4 0 0 0' in lines
    assert '(a) and (b) disagree by more than 5 mm: 0 of 4 grids where both registered' in lines
    assert not work.exists()
    assert_no_identifiers(printed)
    assert 'sub-' not in printed and str(tmp_path) not in printed

    class Stopping(compare.Stop):  # a SIGTERM before the first visit is compared
        def __init__(self):
            super().__init__()
            self(signal.SIGTERM, None)
    monkeypatch.setattr(compare, 'Stop', Stopping)
    assert compare.main(['--bids-root', str(root), '--work', str(work)]) == 143
    assert capsys.readouterr().out.startswith('Stopped after 0 of 4 visits; the counts below cover those.')
    assert not work.exists()


# ---- the BIDS validator (CI job bids) ------------------------------------------------------------------------------

@pytest.mark.bids_tools
def test_a_public_export_passes_the_bids_validator(root, tmp_path, standin):
    exe = os.environ.get('MRI_PIPELINE_BIDS_VALIDATOR') or shutil.which('bids-validator-deno')
    if not exe:
        pytest.skip('bids-validator-deno is not installed (set MRI_PIPELINE_BIDS_VALIDATOR)')
    standin({('template', '_dwi'): 'tool'})  # a visit that loses every scan keeps its session row
    demographics, measure = tmp_path / 'demographics.csv', tmp_path / 'measure.csv'
    demographics.write_text(DEMOGRAPHICS)
    measure.write_text(MEASURE)
    assert run_export(tmp_path, root, '--key', tmp_path / 'key.csv', '--demographics', demographics, '--sex-column',
                      'sex', '--birth-date-column', 'birth_date', '--measure', measure, '--measure-column', 'score',
                      '--measure-name', 'SDMT', mode='public') == 0
    result = subprocess.run([exe, str(tmp_path / 'out'), '--format', 'json'], capture_output=True, text=True,
                            timeout=600)
    errors = [i for i in json.loads(result.stdout)['issues']['issues'] if i.get('severity') == 'error']
    assert not errors, json.dumps(errors, indent=1)[:5000]

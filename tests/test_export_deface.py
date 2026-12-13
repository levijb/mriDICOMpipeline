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
import json
import os
from pathlib import Path
import shutil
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
        monkeypatch.setattr(deface, 'tools', lambda stop: tools)
        return tools
    return install


def run_export(tmp_path, root, *extra, mode='dua', output=None):
    return runner.main('export', ['--project-root', str(tmp_path), '--mode', mode, '--bids-root', str(root),
                                  '--output', str(output or tmp_path / 'out'), '--name', 'Test export',
                                  *map(str, extra)])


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
    assert {r['outcome'] for r in rows.values()} == {'defaced'}
    assert all(0 < float(r['removed_percent']) < 35 for r in rows.values())
    assert {r['displacement_mm'] for r in rows.values() if r['method'] == 'rigid'} == {'0'}
    assert sorted(call for call in tools.calls if call[0] == 'template') == [
        ('template', 'sub-7701_ses-20150310_T1w.nii.gz'), ('template', 'sub-7701_ses-20160415_T1w.nii.gz'),
        ('template', 'sub-7702_ses-02_dwi_volume0.nii.gz'), ('template', 'sub-7702_ses-20160415_T1w.nii.gz')]
    assert [r['reason'] for r in report_rows(report / 'omitted.csv')] == ['projection_not_defaceable']
    assert not (out / 'sub-7701/ses-02/anat/sub-7701_ses-02_rec-mip_angio.nii.gz').exists()
    assert {r['defaced'] for r in report_rows(report / 'files.csv') if r['kind'] == 'data'} == {'true'}
    # The QC sheet: a PNG per visit, in the private report; the work folders are gone.
    pages = sorted(p.name for p in (report / 'qc').iterdir())
    assert pages == ['7701_20150310.png', '7701_20160415.png', '7702_20160415.png', '7702_20180101.png']
    assert all((report / 'qc' / p).read_bytes()[:8] == b'\x89PNG\r\n\x1a\n' for p in pages)
    assert not (report / '.work').exists()
    options = json.loads((report / 'options.json').read_text())
    assert options['defacing']['pydeface'] == '2.1.0' and options['defacing']['checks'] == deface.CHECKS
    assert set(options['seconds_by_phase']) == {'plan', 'copy', 'tables', 'leak_check'}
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
    assert '1 subject is 90 or older at a visit, so every age of theirs is written as 90' in console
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
    ({('rigid', '_FLAIR'): 'tool'}, {'deface_tool_failed': 2}),
    ({('rigid', '_FLAIR'): 'everything'}, {'mask_removes_too_much': 2}),
    ({('rigid', '_dwi'): 'moved'}, {'registration_implausible': 4}),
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
    assert {r['outcome'] for r in report_rows(report / 'defacing.csv')} == {'defaced', *lost}


def test_a_failed_t1_hands_the_reference_to_the_flair(root, tmp_path, standin):
    """The T1 group's template registration removes nothing: in a full visit the FLAIR becomes the reference and the
    T1 group is registered rigidly from it; the susceptibility visit, whose only structural scan is the T1, loses
    every scan and keeps its session row."""
    standin({('template', '_T1w'): 'nothing'})
    assert run_export(tmp_path, root, '--deface') == 0
    rows = {r['export'].split('/')[-1]: r for r in report_rows(reports(tmp_path)[0] / 'defacing.csv')}
    assert rows['sub-7701_ses-01_FLAIR.nii.gz']['method'] == 'template'
    assert rows['sub-7701_ses-01_T1w.nii.gz']['method'] == 'rigid'
    assert rows['sub-7701_ses-01_T1w.nii.gz']['outcome'] == 'defaced'
    assert rows['sub-7701_ses-02_T1w.nii.gz']['outcome'] == 'mask_removes_nothing'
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
    standin()
    monkeypatch.setitem(sys.modules, 'matplotlib', None)
    capsys.readouterr()
    assert run_export(tmp_path, root, '--deface') == 0
    assert qc.SKIPPED in capsys.readouterr().out
    assert not (reports(tmp_path)[0] / 'qc').exists() and (tmp_path / 'out' / 'README').exists()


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
    assert deface.missing() == ('defacing needs pydeface (or its template or face mask), flirt on PATH, FSLDIR: '
                                'install mri-dicom-pipeline[deface] and load FSL (for example module load fsl)')
    monkeypatch.setattr(deface.shutil, 'which', lambda name: '/opt/fsl/bin/flirt')
    monkeypatch.setenv('FSLDIR', '/opt/fsl')
    monkeypatch.setattr(fsl, 'pydeface_data', lambda: (Path('t.nii.gz'), Path('m.nii.gz')))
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
        'flirt', '-in', 'R', '-ref', 'I', '-omat', 'M', '-dof', '6', '-cost', 'mutualinfo', '-usesqform',
        '-searchrx', '-20', '20', '-searchry', '-20', '20', '-searchrz', '-20', '20']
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


FAKE_FLIRT = """#!{python}
import os, sys, time
import nibabel as nib, numpy as np
args = sys.argv[1:]
if args == ['-version']:
    print('FLIRT version 6.0')
    sys.exit(0)
time.sleep(float(os.environ.get('FAKE_FLIRT_SLEEP', '0')))
if os.environ.get('FAKE_FLIRT_EXIT'):
    sys.exit(int(os.environ['FAKE_FLIRT_EXIT']))
assert os.environ['FSLOUTPUTTYPE'] == 'NIFTI_GZ'
value = lambda name: args[args.index(name) + 1]
if '-omat' in args:
    open(value('-omat'), 'w').write('1 0 0 0\\n0 1 0 0\\n0 0 1 0\\n0 0 0 1\\n')
if '-applyxfm' in args:
    ref = nib.load(value('-ref'))
    keep = np.ones(ref.shape[:3], dtype=np.uint8)
    keep[:, -2:, :2] = 0
    nib.save(nib.Nifti1Image(keep, ref.affine), value('-out'))
"""


@pytest.mark.skipif(os.name == 'nt', reason='a fake flirt on PATH needs POSIX (FSL has no Windows build)')
def test_fsl_tools_run_flirt_with_a_stop_a_time_limit_and_its_failures(tmp_path, monkeypatch):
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
        (data / name).write_bytes(name.encode())
    monkeypatch.setattr(fsl, 'pydeface_data', lambda: (data / fsl.TEMPLATE, data / fsl.FACEMASK))
    image = tmp_path / 'image.nii.gz'
    nib.save(nib.Nifti1Image(np.ones((6, 6, 6), dtype=np.int16), np.diag([20.0, 20.0, 20.0, 1.0])), str(image))
    stop = export._Stop(threading.Event())
    tools = fsl.FslTools(stop)
    work = tmp_path / 'work'
    work.mkdir()
    registered = tools.template_mask(image, work)
    assert not np.asanyarray(nib.load(str(registered['mask'])).dataobj)[:, -2:, :2].any()
    mask, world = tools.rigid_mask(image, registered, image, work)
    assert Path(mask).is_file() and np.allclose(world, np.eye(4))
    versions = tools.versions()
    assert (versions['fsl'], versions['flirt']) == ('6.0.7.18', 'FLIRT version 6.0')
    monkeypatch.setenv('FAKE_FLIRT_EXIT', '1')
    with pytest.raises(deface.Failed, match='deface_tool_failed'):
        tools.template_mask(image, work)
    monkeypatch.delenv('FAKE_FLIRT_EXIT')
    monkeypatch.setenv('FAKE_FLIRT_SLEEP', '30')
    monkeypatch.setattr(fsl, 'FLIRT_TIMEOUT', 1)
    tools = fsl.FslTools(stop)
    with pytest.raises(deface.Failed, match='deface_tool_failed'):
        tools.template_mask(image, work)
    stop.event.set()
    with pytest.raises(deface.Stopped):
        tools.template_mask(image, work)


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

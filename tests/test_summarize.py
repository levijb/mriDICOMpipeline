"""The summarize command (0.10.0): a description of every converted visit, on a project where select never ran.

The study is built through prepare and convert with the fake converter, from test_selection's series helpers. Its
visit dates lie in 2015-2018, so none can collide with the run time a summary prints.
"""
import csv
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

from pydicom.uid import generate_uid
import pytest

from mri_dicom_pipeline import __version__, plots, runner
from mri_dicom_pipeline.selection import metadata as selection_metadata
from support import archive_objects, call, child_env

from test_selection import DWI, FLAIR, T1, select, series


@pytest.fixture(autouse=True)
def realistic_converter(monkeypatch):
    monkeypatch.setenv('FAKE_CONVERTER_DIMS', '1')


# ---- the study ----------------------------------------------------------------------------------------------------

LOCALIZER = {'ImageType': ['ORIGINAL', 'PRIMARY', 'LOCALIZER']}
T1_REFORMAT = dict(T1, ImageType=['DERIVED', 'SECONDARY', 'REFORMATTED', 'AVERAGE'])
FLAIR_2D = {'MRAcquisitionType': '2D', 'ScanningSequence': ['SE', 'IR'], 'RepetitionTime': 9000.0,
            'EchoTime': 120.0, 'InversionTime': 2500.0, 'FlipAngle': 90.0, 'SliceThickness': 4.0}
T1_SE = {'MRAcquisitionType': '2D', 'ScanningSequence': ['SE'], 'RepetitionTime': 500.0, 'EchoTime': 10.0,
         'FlipAngle': 90.0, 'SliceThickness': 4.0}
COARSE = {'PixelSpacing': [1.5, 1.5], 'SliceThickness': 1.5}
GE_15 = {'MagneticFieldStrength': 1.5}
SIEMENS_15 = {'Manufacturer': 'SIEMENS', 'ManufacturerModelName': 'Avanto', 'MagneticFieldStrength': 1.5}
THICK = [i * 4.0 for i in range(10)]
SESSIONS = (('S001', '20150310'), ('S001', '20160415'), ('S001', '20180520'), ('S002', '20170101'),
            ('S003', '20170601'))


def exam(tmp_path, day, scans):
    """One study on one date: scans are (number, description, time, fields, positions)."""
    study, frame = generate_uid(), generate_uid()
    objects = []
    for number, description, time, fields, positions in scans:
        objects += series(tmp_path, study, frame, number, description, time, dict(fields, StudyDate=day),
                          slices=3 if fields is LOCALIZER else 10, positions=positions)
    return objects


def build_study(project, tmp_path, converter):
    """S001: a 3D T1 (and its reformat) with a 3D FLAIR; a visit of two sessions on one day, a 3D T1 in the
    morning and a 2D FLAIR and a post-contrast 3D T1 in the afternoon; a 2D T1 SE alone, on a 1.5 T GE scanner.
    S002: a coarse 3D T1 (1.5 mm) and a DWI on a 1.5 T SIEMENS scanner. S003: prepared, never converted. Then one
    ZIP in each of HELD_FOR_REVIEW, CORRUPTED_FILE and DUPLICATES, placed directly."""
    (project / 'sessions.csv').write_text('subject_id,scan_date\n' + ''.join(
        f'{s},{d[4:6]}/{d[6:]}/{d[:4]}\n' for s, d in SESSIONS))
    zips = {
        'S001_20150310.zip': exam(tmp_path, '20150310', [
            (2, '3-pl Localizer', '100000', LOCALIZER, None), (3, 'SAG 3D T1 BRAVO', '100500', T1, None),
            (300, 'AX T1 REFORMAT', '100500', T1_REFORMAT, None), (5, 'SAG 3D FLAIR', '101000', FLAIR, None)]),
        'S001_20160415.zip': exam(tmp_path, '20160415', [
            (2, '3-pl Localizer', '090000', LOCALIZER, None), (3, 'SAG 3D T1 BRAVO', '090500', T1, None)]),
        'S001_20160415_2.zip': exam(tmp_path, '20160415', [
            (2, 'SAG 3D T1 BRAVO', '140000', dict(T1, ContrastBolusAgent='GADAVIST'), None),
            (3, 'AX FLAIR', '140500', FLAIR_2D, THICK)]),
        'S001_20180520.zip': exam(tmp_path, '20180520', [(4, 'AX T1 SE', '110000', dict(T1_SE, **GE_15), THICK)]),
        'S002_20170101.zip': exam(tmp_path, '20170101', [
            (3, 'SAG 3D T1', '120000', dict(T1, **COARSE, **SIEMENS_15), None),
            (9, 'AX DWI', '121000', dict(DWI, **SIEMENS_15), None)])}
    for name, objects in zips.items():
        archive_objects(project, name, objects)
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0
    archive_objects(project, 'S003_20170601.zip', exam(tmp_path, '20170601', [
        (3, 'SAG 3D T1 BRAVO', '100500', T1, None)]))
    assert call(project, 'prepare') == 0
    for folder in ('HELD_FOR_REVIEW', 'CORRUPTED_FILE', 'DUPLICATES'):
        path = project / 'DicomUploads' / folder / 'some_folder' / f'{folder.lower()}.ZIP'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'not opened')
    return project


# ---- helpers ------------------------------------------------------------------------------------------------------

def summarize(project, *args):
    return runner.main('summarize', ['--project-root', str(project), *map(str, args)])


def folders(project):
    root = project / 'Reports/summary'
    return sorted(root.iterdir()) if root.is_dir() else []


def only_folder(project):
    found = folders(project)
    assert len(found) == 1, found
    return found[0]


def table(folder, name):
    with (folder / 'tables' / f'{name}.csv').open(newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f))


def digest(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(Path(root).rglob('*')) if p.is_file()}


def masked(text):
    return re.sub(r'summary/\d{8}_\d{6}(_\d+)?/', 'summary/<name>/', text)


def history(project):
    with (project / 'Reports/run_history.csv').open(newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f))


def plots_line(drawn):
    """The Plots line where matplotlib is installed, and the skip line where it is not (the no-plots CI job)."""
    return drawn if plots.available() else plots.SKIPPED


STUDY_PLOTS = ('modalities_by_year', 'combinations', 'scan_quality', 'protocols', 'scanners_by_year',
               'visits_follow_up', 'gaps')

SUMMARY = """\
mri-dicom-pipeline summarize {version}
scope: every converted visit; header facts from the cache for 0 visits, read for 4
modalities: T1 and FLAIR (default; --modalities all for every modality)

Pipeline status, 6 sessions
  prepared        6
  conversion      5 converted, 0 partial, 0 failed, 1 not converted, 0 output modified
  ZIPs waiting    1 held for review, 1 damaged, 1 duplicate to delete
  described       4 visits (5 sessions); 1 not described: 1 waiting for a conversion

Visits, 4 of 2 subjects
  visits each     1: 1, 2: 0, 3: 1, 4: 0, 5+: 0
  first to last   <1 y: 1, 1-2 y: 0, 2-5 y: 1, 5+ y: 0
  by year         2015 1, 2016 1, 2017 1, 2018 1

T1, 4 visits (100%)
  quality         3D <=1.0 mm: 2, 3D <=1.3 mm: 0, 3D coarser: 1, 2D: 1, unknown: 0
  field strength  1.5 T 2, 3 T 2
  manufacturer    GE 3, SIEMENS 1
  protocols       4 acquisitions: T1_3D_IRGRE 75%, T1_2D_SE 25%

FLAIR, 2 visits (50%)
  quality         3D <=1.0 mm: 1, 3D <=1.3 mm: 0, 3D coarser: 0, 2D: 1, unknown: 0
  field strength  3 T 2
  manufacturer    GE 2
  protocols       2 acquisitions: FLAIR_2D 50%, FLAIR_3D 50%

Scanners
  visits          GE 3 T 2, GE 1.5 T 1, SIEMENS 1.5 T 1

{plots}
Wrote Reports/summary/<name>/ in the project.
"""


# ---- the command --------------------------------------------------------------------------------------------------

def test_summarize_a_project_where_select_never_ran(project, tmp_path, converter, monkeypatch, capsys):
    """The study, counted by hand. Sessions: 6 in the state, all prepared; 5 converted, S003's not. Visits: S001's
    three (the two sessions of 2016-04-15 are one visit) and S002's one, so 4 visits of 2 subjects from 5 sessions,
    and S003's visit waits for its conversion. Visits each: S001 3, S002 1. First to last: S001 from 2015-03-10 to
    2018-05-20, 1167 days, so 2-5 y; S002 0 days, <1 y. One visit a year, 2015 to 2018.

    T1, every visit: the 1 mm 3D T1 of 2015 (its reformat is derived, no acquisition) and of the 2016 morning, both
    3D <=1.0 mm and T1_3D_IRGRE on GE 3 T; the 2D T1 SE of 2018 on GE 1.5 T; S002's 1.5 mm 3D T1 (3D coarser,
    T1_3D_IRGRE) on SIEMENS 1.5 T. The post-contrast T1 of the 2016 afternoon is a T1_POST, through identity alone.
    FLAIR: the 3D FLAIR of 2015 (3D <=1.0 mm) and the 2D FLAIR of 2016, both GE 3 T. The visits' scanners: GE 3 T
    twice, GE 1.5 T and SIEMENS 1.5 T once each. The upload folders hold one ZIP each."""
    build_study(project, tmp_path, converter)
    from mri_dicom_pipeline.selection import rules
    monkeypatch.setattr(rules, 'decide_session', lambda *a, **k: pytest.fail('summarize ran the choice of scans'))
    before = {name: digest(project / name) for name in ('Reports/.state', 'Niftis', 'DicomExtracted', 'DicomUploads')}
    rows_before = len(history(project))
    names_before = {p.name for p in (project / 'Reports').iterdir()}
    logs = {name: (project / 'Reports' / name).read_bytes() for name in names_before
            if name.endswith(('.log', '.csv')) and name != 'run_history.csv'}
    capsys.readouterr()
    assert summarize(project) == 0
    out = capsys.readouterr().out
    drawn = plots_line('Plots: 7 written in plots/, with their tables in tables/')
    assert masked(out) == SUMMARY.format(version=__version__, plots=drawn)
    folder = only_folder(project)
    assert masked((folder / 'summary.txt').read_text(encoding='utf-8')) == masked(out)
    assert sorted(p.name for p in (folder / 'tables').iterdir()) == sorted(f'{name}.csv' for name in STUDY_PLOTS)
    assert [(r['modality'], r['year'], r['visits'], r['with_modality'], r['percent'])
            for r in table(folder, 'modalities_by_year')] == [
        ('T1', '2015', '1', '1', '100.0'), ('T1', '2016', '1', '1', '100.0'), ('T1', '2017', '1', '1', '100.0'),
        ('T1', '2018', '1', '1', '100.0'), ('FLAIR', '2015', '1', '1', '100.0'), ('FLAIR', '2016', '1', '1', '100.0'),
        ('FLAIR', '2017', '1', '0', '0.0'), ('FLAIR', '2018', '1', '0', '0.0')]
    assert [tuple(r.values()) for r in table(folder, 'combinations')] == [
        ('T1', '2', ''), ('T1+FLAIR', '2', ''), ('total', '4', '2')]
    assert [(r['modality'], r['bin'], r['visits']) for r in table(folder, 'scan_quality') if r['visits'] != '0'] == [
        ('T1', '3D <=1.0 mm', '2'), ('T1', '3D coarser', '1'), ('T1', '2D', '1'), ('FLAIR', '3D <=1.0 mm', '1'),
        ('FLAIR', '2D', '1')]
    assert [tuple(r.values()) for r in table(folder, 'protocols')] == [
        ('T1', 'T1_3D_IRGRE', '3', '75.0'), ('T1', 'T1_2D_SE', '1', '25.0'), ('FLAIR', 'FLAIR_2D', '1', '50.0'),
        ('FLAIR', 'FLAIR_3D', '1', '50.0')]
    assert [tuple(r.values()) for r in table(folder, 'scanners_by_year') if r['visits'] != '0'] == [
        ('2015', 'GE 3 T', '1'), ('2016', 'GE 3 T', '1'), ('2017', 'SIEMENS 1.5 T', '1'), ('2018', 'GE 1.5 T', '1')]
    assert [(r['panel'], r['bin'], r['subjects']) for r in table(folder, 'visits_follow_up')
            if r['subjects'] != '0'] == [('visits each', '1', '1'), ('visits each', '3', '1'),
                                         ('first to last', '<1 y', '1'), ('first to last', '2-5 y', '1')]
    gaps = table(folder, 'gaps')  # 402 days (13.2 months) and 765 days (25.1 months); bins to 30 months
    assert len(gaps) == 30 and [(r['from_months'], r['gaps']) for r in gaps if r['gaps'] != '0'] == [
        ('13', '1'), ('25', '1')]
    criteria = json.loads((folder / 'criteria.json').read_text())
    assert criteria['resolved'] == {'modalities': ['T1', 'FLAIR'], 'modalities_from': 'default',
                                    'visits_from': None, 'visits_to': None}
    assert criteria['identity'] == {'profile': 'multimodal', 'profile_version': 1, 'min_tensor_directions': 6,
                                    'contrast_unknown': 'presume_pre'}
    assert not (project / 'Selected').exists()
    assert {name: digest(project / name) for name in before} == before
    rows = history(project)
    assert len(rows) == rows_before + 1
    assert {k: rows[-1][k] for k in ('stage', 'outcome', 'completed', 'cached', 'held')} == {
        'stage': 'summarize', 'outcome': 'ok', 'completed': '4', 'cached': '0', 'held': '1'}
    # Its only other writes: the header cache (select never ran, so it is new) and the summary folder.
    assert {p.name for p in (project / 'Reports').iterdir()} - names_before == {'.selection_cache', 'summary'}
    assert {name: (project / 'Reports' / name).read_bytes() for name in logs} == logs


def test_a_later_select_reuses_the_cache(project, tmp_path, converter, monkeypatch, capsys):
    """select accepts the header cache entries summarize wrote as its own: it reads every visit from them and opens
    no DICOM file, and a cold select writes the same bytes."""
    build_study(project, tmp_path, converter)
    assert summarize(project) == 0
    cache = project / 'Reports/.selection_cache'
    written = digest(cache)
    assert len(written) == 5  # one entry per converted session
    import pydicom
    monkeypatch.setattr(pydicom, 'dcmread', lambda *a, **k: pytest.fail('select read a DICOM header'))
    monkeypatch.setattr(selection_metadata, 'read_series', lambda *a, **k: pytest.fail('select read the headers'))
    monkeypatch.setattr(selection_metadata, 'read_volumes', lambda *a, **k: pytest.fail('select read the NIfTIs'))
    capsys.readouterr()
    assert select(project, tmp_path) == 0
    assert 'evaluated=4 cached=4 ' in capsys.readouterr().out.split(' END ', 1)[1]
    assert digest(cache) == written
    monkeypatch.undo()
    monkeypatch.setenv('FAKE_CONVERTER_DIMS', '1')
    shutil.rmtree(cache)
    assert select(project, tmp_path) == 0
    assert digest(cache) == written


def png_chunks(path):
    data = path.read_bytes()
    assert data[:8] == b'\x89PNG\r\n\x1a\n'
    chunks, pos = [], 8
    while pos < len(data):
        length = int.from_bytes(data[pos:pos + 4], 'big')
        chunks.append((data[pos + 4:pos + 8], data[pos + 8:pos + 8 + length]))
        pos += 12 + length
    return chunks


def text_artists(monkeypatch):
    """Wraps the PNG and PDF writers: before each save, the text and font of every text artist of the figure."""
    from matplotlib.text import Text
    from mri_dicom_pipeline.plots import style
    found = []
    png, pdf = style.save_png, style.save_pdf

    def collect(fig, name):
        fig.canvas.draw()
        found.append((name, [(t.get_text(), t.get_fontname()) for t in fig.findobj(Text) if t.get_text()]))

    def save_png(fig, path):
        collect(fig, Path(path).name)
        png(fig, path)

    def save_pdf(figures, path):
        for k, fig in enumerate(figures):
            collect(fig, f'{Path(path).name} page {k + 1}')
        pdf(figures, path)

    monkeypatch.setattr(style, 'save_png', save_png)
    monkeypatch.setattr(style, 'save_pdf', save_pdf)
    return found


def test_every_plot_is_written_for_a_normal_study(project, tmp_path, converter, monkeypatch, capsys):
    pytest.importorskip('matplotlib')
    build_study(project, tmp_path, converter)
    found = text_artists(monkeypatch)
    assert summarize(project, '--modalities', 'all') == 0
    out = capsys.readouterr().out
    assert 'modalities: every modality present: T1, T1_POST, FLAIR and DWI (--modalities all; LOCALIZER left out ' \
           'unless named)' in out
    assert 'T1_POST, 1 visit (25%)' in out and 'DWI, 1 visit (25%)' in out
    folder = only_folder(project)
    assert sorted(p.name for p in (folder / 'plots').iterdir()) == sorted(f'{name}.png' for name in STUDY_PLOTS)
    assert sorted(p.name for p in (folder / 'tables').iterdir()) == sorted(f'{name}.csv' for name in STUDY_PLOTS)
    for path in (folder / 'plots').iterdir():
        chunks = png_chunks(path)
        assert int.from_bytes(chunks[0][1][:4], 'big') == 1500, path.name
        assert not {kind for kind, _ in chunks} & {b'tEXt', b'zTXt', b'iTXt'}, path.name
    assert sorted(name for name, _ in found) == sorted(f'{name}.png' for name in STUDY_PLOTS)
    fonts = {font for _, texts in found for _, font in texts}
    assert fonts == {'DejaVu Sans'}
    assert [r['modality'] for r in table(folder, 'scan_quality')][::5] == ['T1', 'T1_POST', 'FLAIR', 'DWI']


def test_empty_data_skips_every_plot(tmp_path, converter, capsys):
    """Nothing converted: no plot, each named with its reason, and every table has its header only. Then one
    converted visit: only the gaps are skipped."""
    pytest.importorskip('matplotlib')
    project = tmp_path / 'one'
    project.mkdir()
    (project / 'sessions.csv').write_text('subject_id,scan_date\nS001,03/10/2015\n')
    archive_objects(project, 'S001_20150310.zip', exam(tmp_path, '20150310', [
        (3, 'SAG 3D T1 BRAVO', '100500', T1, None)]))
    assert call(project, 'prepare') == 0
    capsys.readouterr()
    assert summarize(project) == 0
    out = capsys.readouterr().out
    assert 'Plots: none drawn, their tables are in tables/; skipped: modalities by year (no visit); modality ' \
           'combinations (no visit); scan quality (no visit has a listed modality); protocols (no acquisition of a ' \
           'listed modality); scanners by year (no visit); visits and follow-up (no subject); gaps (no subject has ' \
           'two visits)' in out
    assert 'Visits, 0 of 0 subjects' in out and 'T1, 0 visits' in out
    folder = only_folder(project)
    assert not (folder / 'plots').exists()
    for name in STUDY_PLOTS:
        assert (folder / 'tables' / f'{name}.csv').read_text(encoding='utf-8').count('\n') == 1, name
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0
    capsys.readouterr()
    assert summarize(project) == 0
    assert 'Plots: 6 written in plots/, with their tables in tables/; skipped: gaps (no subject has two visits)' in \
        capsys.readouterr().out
    folder = folders(project)[-1]
    assert sorted(p.stem for p in (folder / 'plots').iterdir()) == sorted(n for n in STUDY_PLOTS if n != 'gaps')


def test_without_matplotlib_the_text_and_tables_are_written(project, tmp_path, converter, monkeypatch, capsys):
    build_study(project, tmp_path, converter)
    monkeypatch.setitem(sys.modules, 'matplotlib', None)  # any import of matplotlib fails
    capsys.readouterr()
    assert summarize(project) == 0
    out = capsys.readouterr().out
    assert 'plots skipped: install mri-dicom-pipeline[plots]\n' in out
    folder = only_folder(project)
    assert 'plots skipped: install mri-dicom-pipeline[plots]\n' in (folder / 'summary.txt').read_text(encoding='utf-8')
    assert sorted(p.stem for p in (folder / 'tables').iterdir()) == sorted(STUDY_PLOTS)
    assert not (folder / 'plots').exists()
    assert json.loads((folder / 'criteria.json').read_text())['plots'] == {'how': 'missing', 'matplotlib': None}


def test_no_plots_draws_nothing(project, tmp_path, converter, monkeypatch, capsys):
    build_study(project, tmp_path, converter)
    monkeypatch.setitem(sys.modules, 'matplotlib', None)
    capsys.readouterr()
    assert summarize(project, '--no-plots') == 0
    out = capsys.readouterr().out
    assert 'Plots: not drawn (--no-plots); their tables are in tables/\n' in out and 'plots skipped' not in out
    folder = only_folder(project)
    assert sorted(p.name for p in folder.iterdir()) == ['criteria.json', 'summary.txt', 'tables']
    assert len(list((folder / 'tables').iterdir())) == len(STUDY_PLOTS)


def test_dry_run_writes_nothing(project, tmp_path, converter, capsys):
    """A cold project: no cache entry, no history row and no summary folder; the text ends with the dry run line."""
    build_study(project, tmp_path, converter)
    before = digest(project)
    capsys.readouterr()
    assert summarize(project, '--dry-run') == 0
    out = capsys.readouterr().out
    assert out.endswith('Plots: not drawn (dry run)\nDry run: nothing was written; run without --dry-run to write '
                        'the folder.\n')
    assert 'described       4 visits (5 sessions)' in out
    assert digest(project) == before


HOLD = '''
import sys
from mri_dicom_pipeline import config, locks
phase = sys.argv[1]
cfg = config.configure(config.config_parser(phase).parse_args(sys.argv[2:]), phase)
with locks.RootLocks(cfg.lock_roots, phase, 'HOLDER-RUN'):
    print('locked', flush=True)
    sys.stdin.read()
'''


@pytest.mark.parametrize('holder', ['convert', 'select'])
def test_summarize_is_refused_while_convert_or_select_holds_the_lock(tmp_path, holder, capsys):
    project = tmp_path / 'project'
    project.mkdir()
    (project / 'sessions.csv').write_text('subject_id,scan_date\nS001,03/10/2015\n')
    archive_objects(project, 'S001_20150310.zip', exam(tmp_path, '20150310', [
        (3, 'SAG 3D T1 BRAVO', '100500', T1, None)]))
    assert call(project, 'prepare') == 0
    child = subprocess.Popen([sys.executable, '-c', HOLD, holder, '--project-root', str(project)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=child_env())
    try:
        assert child.stdout.readline().strip() == 'locked'
        capsys.readouterr()
        assert summarize(project) == 2
        assert 'HOLDER-RUN' in capsys.readouterr().err
        assert not (project / 'Reports/summary').exists()
        assert summarize(project, '--dry-run') == 0  # a dry run takes no lock
    finally:
        child.stdin.close()
        child.wait(timeout=30)
    assert summarize(project) == 0


def test_options(project, tmp_path, converter, monkeypatch, capsys):
    build_study(project, tmp_path, converter)
    read = []
    original = selection_metadata.session_metadata
    monkeypatch.setattr(selection_metadata, 'session_metadata',
                        lambda entry, *a, **k: read.append(entry['label']) or original(entry, *a, **k))
    capsys.readouterr()
    assert summarize(project, '--dry-run', '--visits-from', '2016-01-01', '--visits-to', '20171231') == 0
    out = capsys.readouterr().out
    assert sorted(read) == ['20160415', '20160415_2', '20170101']  # no header read outside the dates
    assert 'scope: every converted visit; visits dated 2016-01-01 to 2017-12-31 only;' in out
    assert '  outside dates   2 visits\n' in out and 'Visits, 2 of 2 subjects' in out
    assert summarize(project, '--dry-run', '--modalities', 'flair,t1') == 0
    assert 'modalities: T1 and FLAIR (--modalities)\n' in capsys.readouterr().out
    assert summarize(project, '--dry-run', '--modalities', 'ALL,localizer') == 0
    out = capsys.readouterr().out
    assert 'modalities: every modality present: T1, T1_POST, FLAIR, DWI and LOCALIZER (--modalities all)\n' in out
    assert 'LOCALIZER, 2 visits (50%)' in out and '2 volumes: LOCALIZER 100%' in out
    for args, message in ((('--modalities', 'T1,T3'), '--modalities: unknown modality T3'),
                          (('--modalities', ','), '--modalities needs at least one modality'),
                          (('--visits-from', '20180101', '--visits-to', '20170101'), '--visits-from is after'),
                          (('--visits-from', '2018-13-01'), '--visits-from must be a date'),
                          (('--summary-root', project / 'Niftis' / 'inside'), 'overlaps'),
                          (('--summary-root', project / 'Reports' / '.state'), 'overlaps')):
        assert summarize(project, *args) == 2, args
        assert message in capsys.readouterr().err
    assert not (project / 'Reports/summary').exists()


def test_paths_outside_the_project_are_never_named(project, tmp_path, converter, capsys, monkeypatch):
    build_study(project, tmp_path, converter)
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    shared = tmp_path / 'shared summaries'
    capsys.readouterr()
    assert runner.main('summarize', ['--project-root', str(project), '--report-root', str(project / 'Reports'),
                                     '--summary-root', str(shared), '--no-plots']) == 0
    out = capsys.readouterr().out
    assert re.search(r'\nWrote \d{8}_\d{6}/ in the --summary-root folder\.\n$', out)
    folder = next(shared.iterdir())
    criteria = json.loads((folder / 'criteria.json').read_text())
    assert criteria['given']['roots_given'] == ['project_root', 'report_root', 'summary_root']
    for text in [out] + [p.read_text(encoding='utf-8') for p in folder.rglob('*') if p.is_file()]:
        for root in (tmp_path, project):
            assert str(root) not in text and root.as_posix() not in text
    assert not list(elsewhere.iterdir())


def test_a_folder_without_pipeline_state_is_refused_and_left_alone(tmp_path, capsys):
    folder = tmp_path / 'not a project'
    folder.mkdir()
    assert summarize(folder) == 2
    assert 'No pipeline state in the report root' in capsys.readouterr().err
    assert not list(folder.iterdir())

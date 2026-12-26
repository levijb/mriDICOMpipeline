"""The summarize command (0.10.0): a description of every converted visit, on a project where select never ran.

The study is built through prepare and convert with the fake converter, from test_selection's series helpers. Its
visit dates lie in 2015-2018, so none can collide with the run time a summary prints.
"""
import csv
import hashlib
import importlib.util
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
from support import archive_objects, call, child_env, fake_converter_script

from test_selection import DWI, FLAIR, SWI, T1, select, series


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
    S002: a 1.5 mm 3D T1 (pixels and slices; 3D <=1.5 mm since 0.14.0) and a DWI on a 1.5 T SIEMENS scanner. S003:
    prepared, never converted. Then one ZIP in each of HELD_FOR_REVIEW, CORRUPTED_FILE and DUPLICATES, placed
    directly."""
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


def new_folder(project, before):
    """The one summary folder a run added to the folders in before."""
    added = set(folders(project)) - before
    assert len(added) == 1, added
    return added.pop()


@pytest.fixture(scope='module')
def shared_study(tmp_path_factory):
    """build_study's project, built once for the tests that only read it. Each finds its summary folder as the
    one it added (new_folder). None counts run history rows, needs a cold header cache or changes the project:
    the tests that do build their own."""
    base = tmp_path_factory.mktemp('shared_study')
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv('FAKE_CONVERTER_DIMS', '1')
        project = base / 'project'
        project.mkdir()
        build_study(project, base, fake_converter_script(base / 'fake_converter.py'))
    return project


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


STUDY_PLOTS = ('modality_combinations', 'scan_quality', 'protocols', 'scanners_by_year', 'sessions_follow_up',
               'sessions_at_least', 'scan_sets', 'gaps')  # 0.26.0: sessions_at_least
# The study's scan sets with a subject (0.13.0: each has a timeline): 3D T1 (S001 and S002), 3D T1 + FLAIR (S001) and
# (0.15.0) 3D T1 + FLAIR + T1_POST (S001's 2016 visit). The other four have none, and the Plots line names their
# timelines as skipped.
SET_TIMELINES = ['timelines_t1.pdf', 'timelines_t1_p1.png', 'timelines_t1_flair.pdf', 'timelines_t1_flair_p1.png',
                 'timelines_t1_flair_t1post.pdf', 'timelines_t1_flair_t1post_p1.png']
# The seven-modality timeline (0.15.0), right after timelines.pdf.
MODALITY_TIMELINE = ['timelines_modalities.pdf', 'timelines_modalities_p1.png']
# 0.16.0: the master data's plots of what holds data back, after the study plots. pipeline_status is always drawn;
# date_gaps is skipped here (no date differs: the study's ZIPs are named by their StudyDates, and the ZIPs placed in
# the upload folders have no issue); the problem timeline, right after the seven-modality timeline, has one lane:
# S003, prepared and not converted, so with no described visit ("other 1").
# 0.28.0: a protocol_names figure per listed modality with a session, after the plots of what holds data back: here
# T1, T1_POST, FLAIR and DWI (the default modalities, or every one present). plots/ holds every protocol name; its
# copy in plots/deidentified/ (and its table) folds the names of fewer than 5 subjects, so it is drawn on its own.
NAME_PLOTS = ('protocol_names_t1', 'protocol_names_t1_post', 'protocol_names_flair', 'protocol_names_dwi')
NAME_FILES = [f'{name}.png' for name in NAME_PLOTS]
MASTER_TABLES = STUDY_PLOTS + ('pipeline_status', 'date_gaps') + NAME_PLOTS
PROBLEM_TIMELINE = ['timelines_problems.pdf', 'timelines_problems_p1.png']
# 0.26.0: the not-processed timeline, right after the problem timeline: sessions.csv lists the five sessions of
# SESSIONS; four are described and S003's waits for its conversion, so it has one lane, S003, with one listed session.
NOT_PROCESSED_TIMELINE = ['timelines_not_processed.pdf', 'timelines_not_processed_p1.png']
SET_SKIPS = '; skipped: 3D T1 + FLAIR + T2, 3D T1 + FLAIR + SWI, 3D T1 + FLAIR + DWI and 3D T1 + FLAIR + QSM ' \
    'timelines (no subject has a session with the set)'
SKIPS = SET_SKIPS.replace('; skipped: ', '; skipped: date gaps (no dates differ); ', 1)
# The study plots' PNGs and, since 0.12.0, the timelines of every subject (a PDF and its first page), since 0.15.0 the
# seven-modality timeline, since 0.16.0 pipeline_status and the problem timeline, and since 0.13.0 the timelines of
# each scan set with a subject. 0.17.0: in plots/, the timelines labelled by subject ID on calendar years, and again in
# plots/deidentified/, the timelines labelled "row N" and every other plot copied byte for byte.
PLOT_FILES = tuple(f'{name}.png' for name in STUDY_PLOTS) + ('pipeline_status.png', 'timelines.pdf', 'timelines_p1.png',
                                                             *MODALITY_TIMELINE, *PROBLEM_TIMELINE,
                                                             *NOT_PROCESSED_TIMELINE, *SET_TIMELINES, *NAME_FILES)
TIMELINE_FILES = ['timelines.pdf', 'timelines_p1.png', *MODALITY_TIMELINE, *PROBLEM_TIMELINE, *NOT_PROCESSED_TIMELINE,
                  *SET_TIMELINES]
# the plots copied into plots/deidentified/ byte for byte (0.28.0: not the protocol names, drawn for it alone)
COPIED = [name for name in PLOT_FILES if name not in TIMELINE_FILES and name not in NAME_FILES]
# 0.17.0: the files in plots/, which holds subject IDs and visit dates, and in plots/deidentified/, the copy to share.
DRAWN = f'Plots: 27 written in plots/ (subject IDs and session dates; timelines: 7 PDFs, 7 pages), 27 in ' \
    f'plots/deidentified/ to share, with their tables in tables/{SKIPS}'
# 0.17.0: the Data line counts the files of data/ and says to share plots/deidentified/;
# 0.12.1 to 0.16.1 named the copy of the subject timelines in data/, or said why it was not drawn.
SHARE = 'share summary.txt, tables/ and plots/deidentified/ only'
# 0.21.0: the master data's shared_sittings.csv makes five; 0.26.0: listed_sessions.csv six; 0.28.0:
# protocol_names.csv and protocol_names.txt eight, and data/ is no longer CSV files only: the line says "files"; 0.30.0:
# the protocol check's protocol_settings.csv and protocol_odd_scans.csv ten; 0.31.0: the image check's
# flagged_scans.csv and image_measures.csv twelve.
DATA_LINE = f'Data: 12 files in data/ (subject IDs and session dates; {SHARE})'
# The figures of the timelines as text_artists names them: plots/'s, labelled by subject ID, and plots/deidentified/'s.
TIMELINE_FIGURES = [name for pdf, png in zip(TIMELINE_FILES[::2], TIMELINE_FILES[1::2])
                    for name in (f'{pdf} page 1', png, f'deidentified/{pdf} page 1', f'deidentified/{png}')]
DATA_ORDER = ['pipeline_uploads.csv', 'sessions.csv', 'scans.csv', 'subjects.csv',
              'shared_sittings.csv', 'listed_sessions.csv', 'flagged_scans.csv', 'image_measures.csv',
              'protocol_names.csv', 'protocol_names.txt', 'protocol_settings.csv',
              'protocol_odd_scans.csv']  # criteria.json's order


def plot_folders(folder):
    """(plots/'s file names, plots/deidentified/'s) of a summary folder (0.17.0), checking that plots/ holds
    deidentified/ and that each plot copied into it is plots/'s byte for byte (0.28.0: but the protocol names, whose
    copy folds the rare names)."""
    top = folder / 'plots'
    shared = top / 'deidentified'
    assert shared.is_dir() and not [p for p in top.iterdir() if p.is_dir() and p != shared]
    names = sorted(p.name for p in top.iterdir() if p.is_file())
    copies = sorted(p.name for p in shared.iterdir())
    for name in set(names) & set(copies):
        if not name.startswith(('timelines', 'measure_timeline', 'protocol_names')):
            assert (top / name).read_bytes() == (shared / name).read_bytes(), name
    return names, copies


def words(texts):
    """Texts with their whitespace joined: a subtitle wraps where its words make it."""
    return [' '.join(t.split()) for t in texts]

# 0.12.0: the six default modalities, the visits per modality, the six scan sets and the new bins (visits 1 to 10+,
# first to last from one visit to 10+ y). 0.15.0: T1_POST among the default modalities, after T1 in MODALITY_ORDER, and
# its scan set, the seventh, last.
SUMMARY = """\
mri-dicom-pipeline summarize {version}
Included: All data; 2 subjects with 4 sessions
counted: every converted session and every acquisition; each session's best scan for quality
scope: every converted session; header facts from the cache for 0 sessions, read for 4
modalities: T1, T1_POST, T2, FLAIR, DWI, SWI and QSM (default; --modalities all for every modality)
criteria: none (--require, --min-sessions, --min-interval, --max-interval or --min-span add the chains, the result and \
the subject list)

Pipeline status, 6 uploads
  prepared        6
  conversion      5 converted, 0 partial, 0 failed, 1 not converted, 0 output modified
  ZIPs waiting    1 held for review, 1 damaged, 1 duplicate to delete
  held, why       none
  shared sittings 0 (one StudyDate and StudyTime under two or more subjects)
  described       4 sessions (5 uploads); 1 not described: 1 waiting for a conversion
  listed          5 sessions in the reference CSV: 4 processed, 1 uploaded not processed, 0 not uploaded

Sessions, 4 of 2 subjects
  sessions each   1: 1, 2: 0, 3: 1, 4: 0, 5: 0, 6: 0, 7: 0, 8: 0, 9: 0, 10+: 0
  first to last   1 session: 1, <1 y: 0, 1-2 y: 0, 2-3 y: 0, 3-4 y: 1, 4-5 y: 0, 5-6 y: 0, 6-7 y: 0, 7-8 y: 0,
                  8-9 y: 0, 9-10 y: 0, 10+ y: 0
  by year         2015 1, 2016 1, 2017 1, 2018 1
  modalities      T1 4, T1_POST 1, FLAIR 2, DWI 1, LOCALIZER 2

T1, 4 sessions (100%)
  quality         3D <=1.0 mm: 2, 3D <=1.3 mm: 0, 3D <=1.5 mm: 1, 3D coarser: 0, 2D: 1, unknown: 0
  field strength  1.5 T 2, 3 T 2
  manufacturer    GE 3, SIEMENS 1
  protocols       4 acquisitions: T1_3D_IRGRE 75%, T1_2D_SE 25%

T1_POST, 1 session (25%)
  quality         3D <=1.0 mm: 1, 3D <=1.3 mm: 0, 3D <=1.5 mm: 0, 3D coarser: 0, 2D: 0, unknown: 0
  field strength  3 T 1
  manufacturer    GE 1
  protocols       1 acquisition: T1_3D_IRGRE 100%

T2, 0 sessions

FLAIR, 2 sessions (50%)
  quality         3D <=1.0 mm: 1, 3D <=1.3 mm: 0, 3D <=1.5 mm: 0, 3D coarser: 0, 2D: 1, unknown: 0
  field strength  3 T 2
  manufacturer    GE 2
  protocols       2 acquisitions: FLAIR_2D 50%, FLAIR_3D 50%

DWI, 1 session (25%)
  quality         3D <=1.0 mm: 0, 3D <=1.3 mm: 0, 3D <=1.5 mm: 0, 3D coarser: 0, 2D: 1, unknown: 0
  field strength  1.5 T 1
  manufacturer    SIEMENS 1
  protocols       1 acquisition: DWI_TENSOR 100%

SWI, 0 sessions

QSM, 0 sessions

3D T1 at one session, 2 of 2 subjects (100%), 3 sessions
  scans           T1 3D
  sessions each   1: 1, 2: 1, 3: 0, 4: 0, 5: 0, 6: 0, 7: 0, 8: 0, 9: 0, 10+: 0
  first to last   1 session: 1, <1 y: 0, 1-2 y: 1, 2-3 y: 0, 3-4 y: 0, 4-5 y: 0, 5-6 y: 0, 6-7 y: 0, 7-8 y: 0,
                  8-9 y: 0, 9-10 y: 0, 10+ y: 0

3D T1 + FLAIR at one session, 1 of 2 subjects (50%), 2 sessions
  scans           T1 3D; FLAIR 2D or 3D
  sessions each   1: 0, 2: 1, 3: 0, 4: 0, 5: 0, 6: 0, 7: 0, 8: 0, 9: 0, 10+: 0
  first to last   1 session: 0, <1 y: 0, 1-2 y: 1, 2-3 y: 0, 3-4 y: 0, 4-5 y: 0, 5-6 y: 0, 6-7 y: 0, 7-8 y: 0,
                  8-9 y: 0, 9-10 y: 0, 10+ y: 0

3D T1 + FLAIR + T2 at one session, 0 of 2 subjects (0%), 0 sessions
  scans           T1 3D; FLAIR and T2 2D or 3D

3D T1 + FLAIR + SWI at one session, 0 of 2 subjects (0%), 0 sessions
  scans           T1 3D; FLAIR and SWI 2D or 3D

3D T1 + FLAIR + DWI at one session, 0 of 2 subjects (0%), 0 sessions
  scans           T1 3D; FLAIR 2D or 3D; DWI

3D T1 + FLAIR + QSM at one session, 0 of 2 subjects (0%), 0 sessions
  scans           T1 3D; FLAIR and QSM 2D or 3D

3D T1 + FLAIR + T1_POST at one session, 1 of 2 subjects (50%), 1 session
  scans           T1 3D; FLAIR and T1_POST 2D or 3D
  sessions each   1: 1, 2: 0, 3: 0, 4: 0, 5: 0, 6: 0, 7: 0, 8: 0, 9: 0, 10+: 0
  first to last   1 session: 1, <1 y: 0, 1-2 y: 0, 2-3 y: 0, 3-4 y: 0, 4-5 y: 0, 5-6 y: 0, 6-7 y: 0, 7-8 y: 0,
                  8-9 y: 0, 9-10 y: 0, 10+ y: 0

Scanners
  sessions        GE 3 T 2, GE 1.5 T 1, SIEMENS 1.5 T 1

Protocol names, distinct per modality (each raw -> cleaned -> final in data/protocol_names.txt)
  T1              3 raw names, 3 cleaned, 3 final
  T1_POST         1 raw name, 1 cleaned, 1 final
  T2              0 raw names, 0 cleaned, 0 final
  FLAIR           2 raw names, 2 cleaned, 2 final
  DWI             1 raw name, 1 cleaned, 1 final
  SWI             0 raw names, 0 cleaned, 0 final
  QSM             0 raw names, 0 cleaned, 0 final

Protocol check, scans with an odd TR, TE, TI or flip angle for their scan type (listed in data/protocol_odd_scans.csv)
  T1              4 acquisitions of 2 types; no odd setting; not compared: 2 types with fewer than 10
  T1_POST         1 acquisition of 1 type; no odd setting; not compared: 1 type with fewer than 10
  T2              none
  FLAIR           2 acquisitions of 2 types; no odd setting; not compared: 2 types with fewer than 10
  DWI             1 acquisition of 1 type; no odd setting; not compared: 1 type with fewer than 10
  SWI             none
  QSM             none

<image check>

{plots}
{data}
Wrote Reports/summary/<name>/ in the project.
"""
# 0.31.0: the Image check block. The study's volumes are 10 x 10 x 10 voxels, too small to measure: each scan checked
# (the acquisitions of T1, T1_POST, FLAIR and DWI) is listed as not measured, and nothing is compared. Without numpy
# (CI's no-plots job) the check does not run, and says so.
IMAGE_CHECK = """\
Image check, 0 scans measured
  flagged         0 scans to look at; a flag is a warning only: nothing is chosen or left out
  compared        0 groups of scan type, 2D or 3D and field strength
  not measured    8 scans: 8 too small
  files           the flagged scans in data/flagged_scans.csv, every scan's numbers in data/image_measures.csv"""
NO_NUMPY = 'Image check: not run (numpy is not installed: install mri-dicom-pipeline[image-check])'
SUMMARY = SUMMARY.replace('<image check>', IMAGE_CHECK if importlib.util.find_spec('numpy') else NO_NUMPY)


# ---- the command --------------------------------------------------------------------------------------------------

def test_summarize_a_project_where_select_never_ran(project, tmp_path, converter, monkeypatch, capsys):
    """The study, counted by hand. Sessions: 6 in the state, all prepared; 5 converted, S003's not. Visits: S001's
    three (the two sessions of 2016-04-15 are one visit) and S002's one, so 4 visits of 2 subjects from 5 sessions,
    and S003's visit waits for its conversion. Visits each: S001 3, S002 1. First to last: S001 from 2015-03-10 to
    2018-05-20, 1167 days, so 2-5 y; S002 0 days, <1 y. One visit a year, 2015 to 2018.

    T1, every visit: the 1 mm 3D T1 of 2015 (its reformat is derived, no acquisition) and of the 2016 morning, both
    3D <=1.0 mm and T1_3D_IRGRE on GE 3 T; the 2D T1 SE of 2018 on GE 1.5 T; S002's 1.5 mm 3D T1 (3D <=1.5 mm,
    3D coarser before 0.14.0; T1_3D_IRGRE) on SIEMENS 1.5 T. The post-contrast T1 of the 2016 afternoon is a
    T1_POST, through identity alone.
    FLAIR: the 3D FLAIR of 2015 (3D <=1.0 mm) and the 2D FLAIR of 2016, both GE 3 T. The visits' scanners: GE 3 T
    twice, GE 1.5 T and SIEMENS 1.5 T once each. The upload folders hold one ZIP each.

    Scan sets: S001's visits of 2015 (3D T1, 3D FLAIR) and 2016 (the morning's 3D T1, the afternoon's 2D FLAIR) have
    3D T1 and FLAIR, 402 days apart, so 1-2 y; its 2018 visit has a 2D T1 only, and S002 has no FLAIR. No SWI.
    0.15.0: T1_POST is a default modality, its block after T1's: the 2016 afternoon's 3D T1_POST (3D <=1.0 mm,
    T1_3D_IRGRE, GE 3 T); and that visit is S001's one visit with 3D T1 + FLAIR + T1_POST."""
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
    drawn = plots_line(DRAWN)
    assert masked(out) == SUMMARY.replace('\\\n', '').format(version=__version__, plots=drawn, data=DATA_LINE)
    folder = only_folder(project)
    assert masked((folder / 'summary.txt').read_text(encoding='utf-8')) == masked(out)
    assert sorted(p.name for p in (folder / 'tables').iterdir()) == sorted(f'{name}.csv' for name in MASTER_TABLES)
    # 0.12.0: the six bars; S001's 2016 visit has a 3D T1 and a 2D FLAIR only; its 2018 visit a 2D T1 only. 0.15.0:
    # the seventh bar, T1 + FLAIR + T1_POST: the 2016 visit, its FLAIR 2D.
    assert [tuple(r.values()) for r in table(folder, 'modality_combinations') if r['sessions'] != '0'] == [
        ('T1', 't1', 'all 3D', '3', '75.0'), ('T1', 't1', 'no 3D T1', '1', '25.0'),
        ('T1 + FLAIR', 't1_flair', 'all 3D', '1', '25.0'),
        ('T1 + FLAIR', 't1_flair', '3D T1, another only 2D', '1', '25.0'),
        ('T1 + FLAIR + T1_POST', 't1_flair_t1post', '3D T1, another only 2D', '1', '25.0')]
    assert len(table(folder, 'modality_combinations')) == 2 + 6 * 3
    assert [(r['modality'], r['bin'], r['sessions']) for r in table(folder, 'scan_quality')
            if r['sessions'] != '0'] == [
        ('T1', '3D <=1.0 mm', '2'), ('T1', '3D <=1.5 mm', '1'), ('T1', '2D', '1'), ('T1_POST', '3D <=1.0 mm', '1'),
        ('FLAIR', '3D <=1.0 mm', '1'), ('FLAIR', '2D', '1'), ('DWI', '2D', '1')]
    assert [tuple(r.values()) for r in table(folder, 'protocols')] == [
        ('T1', 'T1_3D_IRGRE', '3', '75.0'), ('T1', 'T1_2D_SE', '1', '25.0'), ('T1_POST', 'T1_3D_IRGRE', '1', '100.0'),
        ('FLAIR', 'FLAIR_2D', '1', '50.0'),
        ('FLAIR', 'FLAIR_3D', '1', '50.0'), ('DWI', 'DWI_TENSOR', '1', '100.0')]
    assert [tuple(r.values()) for r in table(folder, 'scanners_by_year') if r['sessions'] != '0'] == [
        ('2015', 'GE 3 T', '1'), ('2016', 'GE 3 T', '1'), ('2017', 'SIEMENS 1.5 T', '1'), ('2018', 'GE 1.5 T', '1')]
    assert [(r['panel'], r['bin'], r['subjects']) for r in table(folder, 'sessions_follow_up')
            if r['subjects'] != '0'] == [('sessions each', '1', '1'), ('sessions each', '3', '1'),
                                         ('first to last', '1 session', '1'), ('first to last', '3-4 y', '1')]
    assert [tuple(r.values()) for r in table(folder, 'scan_sets') if r['subjects'] != '0'] == [
        ('3D T1', 'subjects', '', '2'), ('3D T1', 'sessions each', '1', '1'), ('3D T1', 'sessions each', '2', '1'),
        ('3D T1', 'first to last', '1 session', '1'), ('3D T1', 'first to last', '1-2 y', '1'),
        ('3D T1 + FLAIR', 'subjects', '', '1'), ('3D T1 + FLAIR', 'sessions each', '2', '1'),
        ('3D T1 + FLAIR', 'first to last', '1-2 y', '1'),
        ('3D T1 + FLAIR + T1_POST', 'subjects', '', '1'), ('3D T1 + FLAIR + T1_POST', 'sessions each', '1', '1'),
        ('3D T1 + FLAIR + T1_POST', 'first to last', '1 session', '1')]
    assert len(table(folder, 'scan_sets')) == 7 * (1 + 10 + 12)
    gaps = table(folder, 'gaps')  # 402 days (13.2 months) and 765 days (25.1 months); bins to 30 months
    assert len(gaps) == 30 and [(r['from_months'], r['gaps']) for r in gaps if r['gaps'] != '0'] == [
        ('13', '1'), ('25', '1')]
    criteria = json.loads((folder / 'criteria.json').read_text())
    assert criteria['data_set'] == 'master' and criteria['criteria'] is None
    assert criteria['resolved'] == {'modalities': ['T1', 'T1_POST', 'T2', 'FLAIR', 'DWI', 'SWI', 'QSM'],
                                    'modalities_from': 'default', 'visits_from': None, 'visits_to': None,
                                    'data_name': 'All data'}
    assert criteria['identity'] == {'profile': 'multimodal', 'profile_version': 1, 'min_tensor_directions': 6,
                                    'contrast_unknown': 'presume_pre'}
    assert not (project / 'Selected').exists()
    assert {name: digest(project / name) for name in before} == before
    rows = history(project)
    assert len(rows) == rows_before + 1
    assert {k: rows[-1][k] for k in ('stage', 'outcome', 'completed', 'cached', 'held')} == {
        'stage': 'summarize', 'outcome': 'ok', 'completed': '4', 'cached': '0', 'held': '1'}
    # Its only other writes: the header cache (select never ran, so it is new), the summary folder and, with numpy
    # (0.31.0), the image check's cache.
    from mri_dicom_pipeline.summarize import image_check
    assert {p.name for p in (project / 'Reports').iterdir()} - names_before == {'.selection_cache', 'summary'} | (
        {'.image_check_cache'} if image_check.available() else set())
    assert {name: (project / 'Reports' / name).read_bytes() for name in logs} == logs


def test_a_later_select_reuses_the_cache(project, tmp_path, converter, monkeypatch, capsys):
    """select accepts the header cache entries summarize wrote as its own: it reads every visit from them and opens
    no DICOM file, and a cold select writes the same bytes."""
    build_study(project, tmp_path, converter)
    assert summarize(project, '--no-plots') == 0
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


def searchable_bytes(path):
    """A file's bytes, for a search for identifying text. A PNG's IDAT chunks are left out: they hold its compressed
    pixels, where text exists only as drawn pixels (the figures' text is searched before saving, through
    text_artists), and where a short ID can occur by chance in the compressed bytes."""
    if path.suffix.lower() != '.png':
        return path.read_bytes()
    return b''.join(kind + data for kind, data in png_chunks(path) if kind != b'IDAT')


def text_artists(monkeypatch):
    """Wraps the PNG and PDF writers: before each save, the text and font of every text artist of the figure. A
    figure saved into plots/ is named by its file name alone (0.17.0: the timelines labelled by subject ID among them);
    one saved into plots/deidentified/ deidentified/<file> (the timelines labelled "row N"; every other plot there is
    a copy, not saved again). From 0.12.1 to 0.16.1 the timelines with IDs were saved into data/."""
    from matplotlib.text import Text
    from mri_dicom_pipeline.plots import style
    found = []
    png, pdf = style.save_png, style.save_pdf

    def collect(fig, name):
        fig.canvas.draw()
        found.append((name, [(t.get_text(), t.get_fontname()) for t in fig.findobj(Text) if t.get_text()]))

    def named(path):
        return f'{Path(path).parent.name}/{Path(path).name}' if Path(path).parent.name != 'plots' else Path(path).name

    def save_png(fig, path):
        collect(fig, named(path))
        png(fig, path)

    def save_pdf(figures, path):
        for k, fig in enumerate(figures):
            collect(fig, f'{named(path)} page {k + 1}')
        pdf(figures, path)

    monkeypatch.setattr(style, 'save_png', save_png)
    monkeypatch.setattr(style, 'save_pdf', save_pdf)
    return found


def test_every_plot_is_written_for_a_normal_study(shared_study, monkeypatch, capsys):
    pytest.importorskip('matplotlib')
    project = shared_study
    before = set(folders(project))
    found = text_artists(monkeypatch)
    assert summarize(project, '--modalities', 'all') == 0
    out = capsys.readouterr().out
    assert 'modalities: every modality present: T1, T1_POST, FLAIR and DWI (--modalities all; LOCALIZER left out ' \
           'unless named)' in out
    assert 'T1_POST, 1 session (25%)' in out and 'DWI, 1 session (25%)' in out
    folder = new_folder(project, before)
    assert plot_folders(folder) == (sorted(PLOT_FILES), sorted(PLOT_FILES))  # 0.17.0: and plots/deidentified/
    assert sorted(p.name for p in (folder / 'tables').iterdir()) == sorted(f'{name}.csv' for name in MASTER_TABLES)
    for path in (folder / 'plots').rglob('*.png'):
        chunks = png_chunks(path)
        assert int.from_bytes(chunks[0][1][:4], 'big') == 1500, path.name
        assert not {kind for kind, _ in chunks} & {b'tEXt', b'zTXt', b'iTXt'}, path.name
    assert sorted(name for name, _ in found) == sorted([f'{name}.png' for name in STUDY_PLOTS] +
                                                      ['pipeline_status.png'] + TIMELINE_FIGURES + NAME_FILES +
                                                      [f'deidentified/{name}' for name in NAME_FILES])
    assert sorted(p.name for p in (folder / 'data').iterdir()) == sorted(DATA_FILES)
    fonts = {font for _, texts in found for _, font in texts}
    assert fonts == {'DejaVu Sans'}
    assert [r['modality'] for r in table(folder, 'scan_quality')][::6] == ['T1', 'T1_POST', 'FLAIR', 'DWI']  # 6 bins


def test_empty_data_skips_every_plot(tmp_path, converter, capsys):
    """Nothing converted: no study plot, each named with its reason, and every study table has its header only.
    0.16.0: pipeline_status is drawn (S001's session not converted yet), with its fixed rows; date_gaps is skipped (no
    dates differ); the problem timeline is drawn, S001's lane "other 1", in plots/deidentified/ and with its ID in
    plots/ (0.17.0; in data/ until 0.16.1), though timelines.pdf is not. Then one converted visit, a 3D T1 alone:
    only the gaps are skipped (0.12.0: 3D T1 alone is a scan set), the date gaps, the problem timeline (no visit has
    a problem), and the timelines of the six other scan sets (0.13.0), named together; the seven-modality timeline
    (0.15.0) is drawn. 0.26.0: the not-processed timeline is drawn first, S001's listed session uploaded but not
    processed, and skipped once it is processed; sessions_at_least is skipped with sessions_follow_up, then drawn.
    0.28.0: no protocol_names figure while no modality has a session, then T1's."""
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
    assert 'Plots: 5 written in plots/ (subject IDs and session dates; timelines: 2 PDFs, 2 pages), 5 in ' \
           'plots/deidentified/ to share, with their tables in tables/; skipped: ' \
           'modality combinations (no session); scan quality (no session has a listed modality); protocols (no ' \
           'acquisition of a listed modality); scanners by year (no session); sessions and follow-up (no ' \
           'subject); sessions at least (no subject); scan sets (no session has a 3D T1); gaps (no subject has ' \
           'two sessions); date gaps (no dates ' \
           "differ); timelines (no subject in scope); seven-modality timeline (no subject in scope); the scan sets' " \
           'timelines (no subject has a session with the set)\n' in out
    assert 'Sessions, 0 of 0 subjects' in out and 'T1, 0 sessions' in out
    assert '\n' + DATA_LINE + '\n' in out
    folder = only_folder(project)
    assert plot_folders(folder) == (sorted(['pipeline_status.png', *PROBLEM_TIMELINE, *NOT_PROCESSED_TIMELINE]),) * 2
    assert sorted(p.name for p in (folder / 'data').iterdir()) == sorted(DATA_FILES)
    for name in STUDY_PLOTS + ('date_gaps',):
        assert (folder / 'tables' / f'{name}.csv').read_text(encoding='utf-8').count('\n') == 1, name
    assert [(r['cause'], r['count']) for r in table(folder, 'pipeline_status') if r['count'] != '0'] == [
        ('not converted yet', '1')]
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0
    capsys.readouterr()
    assert summarize(project) == 0
    assert 'Plots: 15 written in plots/ (subject IDs and session dates; timelines: 3 PDFs, 3 pages), 15 in ' \
        'plots/deidentified/ to share, with their tables in tables/; skipped: gaps ' \
        '(no subject has two sessions); date gaps (no dates differ); problem timeline (no session has a problem); ' \
        'not-processed timeline (every listed session is processed); ' \
        '3D T1 + FLAIR, 3D T1 + FLAIR + T2, 3D T1 + FLAIR + SWI, 3D T1 + FLAIR + DWI, 3D T1 + FLAIR + QSM and ' \
        '3D T1 + FLAIR + T1_POST timelines (no subject has a session with the set)\n' in capsys.readouterr().out
    folder = folders(project)[-1]
    stems = sorted([n for n in STUDY_PLOTS if n != 'gaps'] + ['pipeline_status', 'timelines', 'timelines_p1',
                                                               'timelines_modalities', 'timelines_modalities_p1',
                                                               'timelines_t1', 'timelines_t1_p1',
                                                               'protocol_names_t1'])
    assert [sorted(name.rsplit('.', 1)[0] for name in names) for names in plot_folders(folder)] == [stems, stems]
    assert sorted(p.name for p in (folder / 'data').iterdir()) == sorted(DATA_FILES)


def test_without_matplotlib_the_text_and_tables_are_written(shared_study, monkeypatch, capsys):
    project = shared_study
    before = set(folders(project))
    monkeypatch.setitem(sys.modules, 'matplotlib', None)  # any import of matplotlib fails
    capsys.readouterr()
    assert summarize(project) == 0
    out = capsys.readouterr().out
    assert 'plots skipped: install mri-dicom-pipeline[plots]\n' in out
    assert DATA_LINE + '\n' in out
    folder = new_folder(project, before)
    assert 'plots skipped: install mri-dicom-pipeline[plots]\n' in (folder / 'summary.txt').read_text(encoding='utf-8')
    assert sorted(p.stem for p in (folder / 'tables').iterdir()) == sorted(MASTER_TABLES)
    assert not (folder / 'plots').exists()
    assert sorted(p.name for p in (folder / 'data').iterdir()) == DATA_FILES
    assert json.loads((folder / 'criteria.json').read_text())['data']['files'] == [f'data/{n}' for n in DATA_ORDER]
    assert json.loads((folder / 'criteria.json').read_text())['plots'] == {'how': 'missing', 'matplotlib': None}


def test_no_plots_draws_nothing(shared_study, monkeypatch, capsys):
    project = shared_study
    before = set(folders(project))
    monkeypatch.setitem(sys.modules, 'matplotlib', None)
    capsys.readouterr()
    assert summarize(project, '--no-plots') == 0
    out = capsys.readouterr().out
    assert 'Plots: not drawn (--no-plots); their tables are in tables/\n' in out and 'plots skipped' not in out
    assert DATA_LINE + '\n' in out
    folder = new_folder(project, before)
    assert sorted(p.name for p in folder.iterdir()) == ['criteria.json', 'data', 'summary.txt', 'tables']
    assert len(list((folder / 'tables').iterdir())) == len(MASTER_TABLES)
    assert sorted(p.name for p in (folder / 'data').iterdir()) == DATA_FILES


def test_dry_run_writes_nothing(project, tmp_path, converter, capsys):
    """A cold project: no cache entry, no history row and no summary folder; the text ends with the dry run line."""
    build_study(project, tmp_path, converter)
    before = digest(project)
    capsys.readouterr()
    assert summarize(project, '--dry-run') == 0
    out = capsys.readouterr().out
    assert out.endswith('Plots: not drawn (dry run)\nData: not written (dry run)\nDry run: nothing was written; run '
                        'without --dry-run to write the folder.\n')
    assert 'described       4 sessions (5 uploads)' in out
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


def test_the_runbook_says_summarize_takes_selects_lock():
    """0.10.1: the runbook says what the test above shows: summarize is refused, it does not wait."""
    runbook = ' '.join((Path(__file__).resolve().parents[1] / 'docs/runbook.md').read_text(encoding='utf-8').split())
    assert "`summarize` takes `select`'s lock, so it is refused while a `prepare`, `convert` or `select` runs" in \
        runbook
    assert "`summarize` waits for `select`'s lock" not in runbook


def test_the_progress_line_says_under_1_min(project, tmp_path, converter, monkeypatch, capsys):
    """0.10.1: under a minute, the progress line on stderr says 'under 1 min elapsed', not '0 min elapsed'."""
    import mri_dicom_pipeline.summarize as command
    assert [command.elapsed_text(s) for s in (0, 59.9, 60, 119.9, 750)] == [
        'under 1 min', 'under 1 min', '1 min', '1 min', '12 min']
    build_study(project, tmp_path, converter)
    monkeypatch.setattr(command, 'PROGRESS_SECONDS', 0)  # a line before every visit
    capsys.readouterr()
    assert summarize(project, '--dry-run') == 0
    err = capsys.readouterr().err
    assert 'Reading headers: 0 of 5 sessions; under 1 min elapsed\n' in err
    assert ' 0 min elapsed' not in err


def test_summary_lines_wrap_between_items_and_small_shares_read_under_1_percent():
    """0.10.1: the by-year, protocols and scanner lines break only at their ', ' separators, so a year keeps its
    count, a family its share and a scanner its visits, and an item longer than a line has a line of its own. A
    scanner without its field strength is one item, 'GE (field unknown) 58'. A nonzero share that rounds to 0 reads
    '<1%', and one short of all that rounds to 100 reads '>99%'."""
    from collections import Counter
    import textwrap
    from mri_dicom_pipeline.describe import ranked_items, scanner_label, wrap_items
    from mri_dicom_pipeline.summarize import study, summary
    assert textwrap.wrap('2019 74, 2020 74', 13) == ['2019 74, 2020', '74']  # what 0.10.0 printed
    assert wrap_items(['2019 74', '2020 74'], 13) == ['2019 74,', '2020 74']
    assert wrap_items(['aaa', 'bbb', 'ccc'], 9) == ['aaa, bbb,', 'ccc']
    assert wrap_items(['a' * 12, 'b', 'c'], 9) == ['a' * 12 + ',', 'b, c']
    assert wrap_items([], 9) == ['']

    def unit(family):
        return {'quality': '3D <=1.0 mm', 'family': family, 'field': 3.0, 'maker': 'GE'}

    rare = 'FLAIR_' + 'X' * 114  # longer than a line
    makers, fields = ('GE', 'SIEMENS', 'PHILIPS', 'CANON', 'FUJIFILM', 'MAKER_SIX', 'MAKER_SEVEN'), (1.5, 3.0, None)
    visits = []
    for k in range(1232):  # 1232 visits over 37 years, 1990 to 2026
        flair = rare if k < 5 else 'FLAIR_ONE_OFF' if k == 5 else f'FLAIR_3D_FAMILY_WITH_A_LONG_NAME_{k % 4}'
        modalities = {'FLAIR': [unit(flair)]}
        if k:
            modalities['T1'] = [unit('T1_2D_SE' if k == 1 else 'T1_3D_IRGRE')]
        visits.append({'subject': f's{k % 300}', 'day': k, 'year': 1990 + k % 37,
                       'scanner': scanner_label(fields[k % 3], makers[k % 7]), 'modalities': modalities})
    counts = study.count(visits, ['T1', 'FLAIR'])
    status = {'sessions': 1232, 'prepared': Counter(ready=1232), 'accepted': 0, 'zips': [],
              'conversion': {'converted': 1232, 'partial': 0, 'failed': 0, 'not converted': 0, 'output modified': 0}}
    text = summary.render({'version': __version__, 'included': 'Included: x', 'scope': 'scope',
                           'modalities': 'modalities', 'status': status,
                           'counts': counts, 'n_visits': 1232, 'sessions_described': 1232,
                           'not_described': Counter(), 'outside': None, 'ending': ['end'],
                           'criteria_line': 'criteria', 'held_why': []})
    lines = text.split('\n')

    def block(head, label):
        """The text of a block line and its continuation lines, below the line head."""
        i = next(k for k in range(lines.index(head), len(lines)) if lines[k].startswith(f'  {label:<16}'))
        found = [lines[i][18:]]
        while lines[i + 1].startswith(' ' * 18):
            i += 1
            found.append(lines[i][18:])
        return found

    years = block('Sessions, 1232 of 300 subjects', 'by year')
    assert len(years) == 4 and ' '.join(years) == ', '.join(f'{y} {counts["by_year"][y]}' for y in range(1990, 2027))
    for found in years:
        assert len(found) <= 100 and re.fullmatch(r'\d{4} \d+(, \d{4} \d+)*,?', found), found
    assert 'T1, 1231 sessions (>99%)' in lines and 'FLAIR, 1232 sessions (100%)' in lines
    assert block('T1, 1231 sessions (>99%)', 'protocols') == ['1231 acquisitions: T1_3D_IRGRE >99%, T1_2D_SE <1%']
    name = 'FLAIR_3D_FAMILY_WITH_A_LONG_NAME_'  # 307, 307, 306 and 306 acquisitions: 25% each
    assert block('FLAIR, 1232 sessions (100%)', 'protocols') == [
        f'1232 acquisitions: {name}2 25%, {name}3 25%,', f'{name}0 25%, {name}1 25%,', f'{rare} <1%,', 'other <1%']
    scanners = block('Scanners', 'sessions')  # 21 scanners, 7 of them without a field strength
    assert len(scanners) == 5 and ' '.join(scanners) == ', '.join(ranked_items(counts['scanners']))
    item = r'[A-Z_]+ (\d(\.\d)? T|\(field unknown\)) \d+'
    for found in scanners:
        assert len(found) <= 100 and re.fullmatch(f'{item}(, {item})*,?', found), found
    assert sum(found.count('(field unknown)') for found in scanners) == 7


def test_options(project, tmp_path, converter, monkeypatch, capsys):
    build_study(project, tmp_path, converter)
    read = []
    original = selection_metadata.session_metadata
    monkeypatch.setattr(selection_metadata, 'session_metadata',
                        lambda entry, *a, **k: read.append(entry['label']) or original(entry, *a, **k))
    capsys.readouterr()
    assert summarize(project, '--dry-run', '--sessions-from', '2016-01-01', '--sessions-to', '20171231') == 0
    out = capsys.readouterr().out
    assert sorted(read) == ['20160415', '20160415_2', '20170101']  # no header read outside the dates
    assert 'scope: every converted session; sessions dated 2016-01-01 to 2017-12-31 only;' in out
    assert '  outside dates   2 sessions\n' in out and 'Sessions, 2 of 2 subjects' in out
    assert summarize(project, '--dry-run', '--modalities', 'flair,t1') == 0
    assert 'modalities: T1 and FLAIR (--modalities)\n' in capsys.readouterr().out
    assert summarize(project, '--dry-run', '--modalities', 'ALL,localizer') == 0
    out = capsys.readouterr().out
    assert 'modalities: every modality present: T1, T1_POST, FLAIR, DWI and LOCALIZER (--modalities all)\n' in out
    assert 'LOCALIZER, 2 sessions (50%)' in out and '2 volumes: LOCALIZER 100%' in out
    for args, message in ((('--modalities', 'T1,T3'), '--modalities: unknown modality T3'),
                          (('--modalities', ','), '--modalities needs at least one modality'),
                          (('--sessions-from', '20180101', '--sessions-to', '20170101'), '--sessions-from is after'),
                          (('--sessions-from', '2018-13-01'), '--sessions-from must be a date'),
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


# ---- step 2 of 0.10.1: the scan sets (the size bins shared with a select folder are in test_derivative.py) -------

def study_project(tmp_path, name, visits):
    """A project of the given visits, prepared and converted: visits are (subject, day, scans), scans as exam's, or a
    list of ready objects."""
    project = tmp_path / name
    project.mkdir()
    (project / 'sessions.csv').write_text('subject_id,scan_date\n' + ''.join(
        f'{s},{d[4:6]}/{d[6:]}/{d[:4]}\n' for s, d, _ in visits))
    return project


SWI_PHASE_ONLY = dict(SWI, ImageType=['ORIGINAL', 'PRIMARY', 'P'])
NO_SIZE = dict(T1, AcquisitionMatrix=None)  # 3D, with no native size
FIRST = "1 session: {a}, <1 y: 0, 1-2 y: 0, 2-3 y: {b}, 3-4 y: 0, 4-5 y: 0, 5-6 y: 0, 6-7 y: 0, 7-8 y: 0,\n" \
        "                  8-9 y: 0, 9-10 y: 0, 10+ y: 0"
EACH = "1: {a}, 2: {b}, 3: 0, 4: 0, 5: 0, 6: 0, 7: 0, 8: 0, 9: 0, 10+: 0"
SETS = f"""\
3D T1 at one session, 3 of 5 subjects (60%), 4 sessions
  scans           T1 3D
  sessions each   {EACH.format(a=2, b=1)}
  first to last   {FIRST.format(a=2, b=1)}

3D T1 + FLAIR at one session, 3 of 5 subjects (60%), 4 sessions
  scans           T1 3D; FLAIR 2D or 3D
  sessions each   {EACH.format(a=2, b=1)}
  first to last   {FIRST.format(a=2, b=1)}

3D T1 + FLAIR + T2 at one session, 0 of 5 subjects (0%), 0 sessions
  scans           T1 3D; FLAIR and T2 2D or 3D

3D T1 + FLAIR + SWI at one session, 1 of 5 subjects (20%), 2 sessions
  scans           T1 3D; FLAIR and SWI 2D or 3D
  sessions each   {EACH.format(a=0, b=1)}
  first to last   {FIRST.format(a=0, b=1)}

3D T1 + FLAIR + DWI at one session, 0 of 5 subjects (0%), 0 sessions
  scans           T1 3D; FLAIR 2D or 3D; DWI

3D T1 + FLAIR + QSM at one session, 0 of 5 subjects (0%), 0 sessions
  scans           T1 3D; FLAIR and QSM 2D or 3D

3D T1 + FLAIR + T1_POST at one session, 0 of 5 subjects (0%), 0 sessions
  scans           T1 3D; FLAIR and T1_POST 2D or 3D

Scanners
"""


def block_line(lines, label):
    """A block line's text with its continuation lines joined: the items between ', ' back in one line."""
    i = next(k for k, line in enumerate(lines) if line.startswith(f'  {label:<16}'))
    found = [lines[i][18:]]
    while i + 1 < len(lines) and lines[i + 1].startswith(' ' * 18):
        i += 1
        found.append(lines[i][18:])
    return ' '.join(found)


def test_scan_sets_need_every_scan_at_one_visit(tmp_path, converter, monkeypatch, capsys):
    """0.10.1, through prepare, convert and identity. --modalities is left out, so only T1 and FLAIR are listed, and
    SWI still counts. Six sets since 0.12.0 (seven since 0.15.0), with the new bins; 3D T1 alone counts the same visits
    here as 3D T1 + FLAIR, and T2, DWI, QSM and T1_POST are in none.
    S001: a 3D T1 and a 2D FLAIR in 2015, an SWI alone in 2016: set A, not B; one visit with the set, though its
    visits span more than a year.
    S002: a 2D T1 SE with a FLAIR and an SWI: neither, T1 must be 3D.
    S003: a post-contrast 3D T1 (a T1_POST) with a FLAIR and an SWI: neither, and not 3D T1 + FLAIR + T1_POST
    (0.15.0), whose T1 must be pre-contrast.
    S004: a 3D T1, a FLAIR and an SWI phase-only series: set A, not B; a phase-only acquisition is no SWI.
    S005: a 3D T1 lacking AcquisitionMatrix (so its size is unknown), a FLAIR and an SWI, in 2015 and 2017 (786 days):
    both sets, 2 visits, 2-3 y."""
    pytest.importorskip('matplotlib')
    found = text_artists(monkeypatch)
    t1, flair, swi = (3, 'SAG 3D T1 BRAVO', '100500', T1, None), (5, 'AX FLAIR', '101000', FLAIR_2D, THICK), \
        (7, 'AX SWI', '102000', SWI, None)
    visits = [('S001', '20150105', [t1, flair]), ('S001', '20160601', [swi]),
              ('S002', '20150105', [(4, 'AX T1 SE', '100000', T1_SE, THICK), flair, swi]),
              ('S003', '20150105', [(3, 'SAG 3D T1 POST', '100500', dict(T1, ContrastBolusAgent='GADAVIST'), None),
                                    flair, swi]),
              ('S004', '20150105', [t1, flair, (7, 'AX SWI', '102000', SWI_PHASE_ONLY, None)]),
              ('S005', '20150105', [(3, 'SAG 3D T1', '100500', NO_SIZE, None), flair, swi]),
              ('S005', '20170301', [(3, 'SAG 3D T1', '100500', NO_SIZE, None), flair, swi])]
    project = study_project(tmp_path, 'sets', visits)
    for subject, day, scans in visits:
        archive_objects(project, f'{subject}_{day}.zip', exam(tmp_path, day, scans))
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0
    capsys.readouterr()
    assert summarize(project) == 0
    out = capsys.readouterr().out
    assert 'modalities: T1, T1_POST, T2, FLAIR, DWI, SWI and QSM (default; --modalities all for every modality)\n' \
        in out
    assert '\n' + SETS in out
    assert 'T1, 5 sessions (71%)' in out  # S003's T1 is a T1_POST
    folder = only_folder(project)
    quality = {r['bin']: r['sessions'] for r in table(folder, 'scan_quality') if r['modality'] == 'T1'}
    assert quality['unknown'] == '2' and quality['2D'] == '1'  # S005's 3D T1 has no size; S002's is 2D
    rows = table(folder, 'scan_sets')
    assert list(rows[0]) == ['set', 'panel', 'bin', 'subjects']
    # The blocks' numbers are the table's.
    for block in SETS.split('\n\n'):
        lines = block.splitlines()
        if ' at one session' not in lines[0]:
            continue
        name = lines[0].split(' at one session')[0]
        assert lines[0].split(', ')[1].split(' of ')[0] == next(r['subjects'] for r in rows
                                                               if r['set'] == name and r['panel'] == 'subjects')
        if not any(line.startswith('  sessions each') for line in lines):
            continue
        for panel in ('sessions each', 'first to last'):
            assert block_line(lines, panel) == ', '.join(f"{r['bin']}: {r['subjects']}" for r in rows
                                                         if r['set'] == name and r['panel'] == panel), (name, panel)
    # 0.15.0: the top's names break after "+ FLAIR", so seven fit side by side.
    texts = [(text.replace('\n', ' '), font) for text, font in dict(found)['scan_sets.png']]
    for name in ('3D T1', '3D T1 + FLAIR', '3D T1 + FLAIR + T2', '3D T1 + FLAIR + SWI', '3D T1 + FLAIR + DWI',
                 '3D T1 + FLAIR + QSM', '3D T1 + FLAIR + T1_POST'):
        assert (name, 'DejaVu Sans') in texts
        assert (f'{name}: sessions with the set, per subject', 'DejaVu Sans') in texts


# ---- step 3 of 0.10.1: the rows behind the counts, in data/ -------------------------------------------------------

DATA_FILES = ['flagged_scans.csv', 'image_measures.csv', 'listed_sessions.csv', 'pipeline_uploads.csv',
              'protocol_names.csv', 'protocol_names.txt', 'protocol_odd_scans.csv', 'protocol_settings.csv',
              'scans.csv', 'sessions.csv', 'shared_sittings.csv',
              'subjects.csv']  # sorted


def data_rows(folder):
    """{file name: rows} of a summary folder's data/ CSV files."""
    found = {}
    for name in (n for n in DATA_FILES if n.endswith('.csv')):
        with (folder / 'data' / name).open(newline='', encoding='utf-8') as f:
            found[name] = list(csv.DictReader(f))
    return found


def found_shared(folder):
    with (folder / 'data/shared_sittings.csv').open(newline='', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames == ['sitting', 'subject_id', 'upload', 'other_subject_id', 'other_upload']
        return list(reader)


def test_the_data_files_hold_every_session_visit_scan_and_subject(project, tmp_path, converter, capsys):
    """data/ for the study of the first test. Sessions: the 6 of the state; S003's waits for its conversion and is in
    no other file. Visits: 4, S001's two sessions of 2016-04-15 in one row, under select's session (the date). Scans:
    every NIfTI volume of the described visits; the counted ones are each visit's units, by role and quality. Then
    select, run after it with the default profile (every volume listed), writes the same value in every column the
    two scan files share, and its evaluated visits are the visits of visits.csv."""
    from mri_dicom_pipeline.describe import MODALITY_ORDER, best_quality
    from mri_dicom_pipeline.selection.command import VOLUME_FIELDS
    from mri_dicom_pipeline.summarize import data
    from test_selection import rows
    build_study(project, tmp_path, converter)
    assert summarize(project, '--modalities', 'all', '--no-plots') == 0
    folder = only_folder(project)
    assert sorted(p.name for p in (folder / 'data').iterdir()) == DATA_FILES
    criteria = json.loads((folder / 'criteria.json').read_text())
    assert criteria['given']['no_data'] is False
    assert criteria['data'] == {'written': True, 'files': ['data/pipeline_uploads.csv', 'data/sessions.csv',
                                                          'data/scans.csv', 'data/subjects.csv',
                                                          'data/shared_sittings.csv', 'data/listed_sessions.csv',
                                                          'data/flagged_scans.csv', 'data/image_measures.csv',
                                                          'data/protocol_names.csv', 'data/protocol_names.txt',
                                                          'data/protocol_settings.csv',
                                                          'data/protocol_odd_scans.csv']}
    assert found_shared(folder) == []  # 0.21.0: no sitting key is found under two subjects in this study
    found = data_rows(folder)
    sessions, visits, scans, subjects = (found[name] for name in ('pipeline_uploads.csv', 'sessions.csv', 'scans.csv',
                                                                  'subjects.csv'))
    assert list(sessions[0]) == ['subject_id', 'upload', 'date', 'prepared', 'conversion', 'accepted_partial',
                                 'described', 'reason', 'outside_dates']
    sets = ['set_3d_t1', 'set_3d_t1_flair', 'set_3d_t1_flair_t2', 'set_3d_t1_flair_swi', 'set_3d_t1_flair_dwi',
            'set_3d_t1_flair_qsm', 'set_3d_t1_flair_t1_post']
    assert list(subjects[0]) == ['row', 'subject_id', 'sessions', 'first_session', 'last_session', 'span_days',
                                 'span_years'] + [f'{c}_{part}' for c in sets for part in ('sessions', 'span_days')]
    assert list(visits[0])[:11] == ['subject_id', 'session', 'date', 'uploads', 'session_number', 'days_since_first',
                                    'year', 'scanner', 'field_t', 'manufacturer', 'modalities']
    assert list(visits[0])[11:] == [c for m in MODALITY_ORDER for c in (f'n_{m}', f'quality_{m}')] + sets
    assert list(scans[0]) == ['subject_id', 'session', 'date', 'volume_id', 'series_number', 'role', 'family',
                              'kind', 'part', 'acquisition_id', 'counted', 'quality', 'source', 'image_type', 'mr_acq',
                              'tr_ms', 'te_ms', 'ti_ms', 'flip_deg', 'orientation', 'grid_mm', 'native_mm', 'gap_mm',
                              'n_slices', 'n_volumes', 'b_max', 'n_dirs', 'pe_dir', 'contrast_phase',
                              'contrast_evidence', 'manufacturer', 'model', 'field_t', 'software']
    assert [(r['subject_id'], r['upload'], r['date'], r['prepared'], r['conversion'], r['accepted_partial'],
             r['described'], r['reason'], r['outside_dates']) for r in sessions] == [
        ('S001', '20150310', '2015-03-10', 'ready', 'converted', 'false', 'true', '', 'false'),
        ('S001', '20160415', '2016-04-15', 'ready', 'converted', 'false', 'true', '', 'false'),
        ('S001', '20160415_2', '2016-04-15', 'ready', 'converted', 'false', 'true', '', 'false'),
        ('S001', '20180520', '2018-05-20', 'ready', 'converted', 'false', 'true', '', 'false'),
        ('S002', '20170101', '2017-01-01', 'ready', 'converted', 'false', 'true', '', 'false'),
        ('S003', '20170601', '2017-06-01', 'ready', 'not converted', 'false', 'false', 'not_converted', 'false')]
    assert [(r['subject_id'], r['session'], r['date'], r['uploads'], r['session_number'], r['days_since_first'],
             r['year'], r['scanner'], r['field_t'], r['manufacturer'], r['modalities'], r['set_3d_t1_flair'],
             r['set_3d_t1_flair_swi']) for r in visits] == [
        ('S001', '20150310', '2015-03-10', '20150310', '1', '0', '2015', 'GE 3 T', '3', 'GE', 'T1;FLAIR;LOCALIZER',
         'true', 'false'),
        ('S001', '20160415', '2016-04-15', '20160415;20160415_2', '2', '402', '2016', 'GE 3 T', '3', 'GE',
         'T1;T1_POST;FLAIR;LOCALIZER', 'true', 'false'),
        ('S001', '20180520', '2018-05-20', '20180520', '3', '1167', '2018', 'GE 1.5 T', '1.5', 'GE', 'T1', 'false',
         'false'),
        ('S002', '20170101', '2017-01-01', '20170101', '1', '0', '2017', 'SIEMENS 1.5 T', '1.5', 'SIEMENS', 'T1;DWI',
         'false', 'false')]
    assert [(r['row'], r['subject_id'], r['sessions'], r['first_session'], r['last_session'], r['span_days'],
             r['span_years'], r['set_3d_t1_flair_sessions'], r['set_3d_t1_flair_span_days'],
             r['set_3d_t1_flair_swi_sessions'], r['set_3d_t1_flair_swi_span_days']) for r in subjects] == [
        ('1', 'S001', '3', '2015-03-10', '2018-05-20', '1167', '3.2', '2', '402', '0', ''),
        ('2', 'S002', '1', '2017-01-01', '2017-01-01', '0', '0', '0', '', '0', '')]
    assert 'S003' not in {r['subject_id'] for r in visits + scans + subjects}
    # Every scan of a visit, in session then series-number order; the counted ones are its units.
    keys = [(r['subject_id'], r['date']) for r in scans]
    assert len(scans) == 11 and keys == sorted(keys)
    afternoon = ['/20160415_2/' in r['source'] for r in scans if r['date'] == '2016-04-15']
    assert afternoon == [False] * 2 + [True] * 2  # the morning session's scans, then the afternoon's
    for v in visits:
        own = [r for r in scans if (r['subject_id'], r['session']) == (v['subject_id'], v['session'])]
        units = {}
        for r in own:
            if r['counted'] == 'true':
                units.setdefault(r['role'], []).append(r['quality'])
        assert {m: len(q) for m, q in units.items()} == {m: int(v[f'n_{m}']) for m in MODALITY_ORDER
                                                         if v[f'n_{m}'] != '0'}, v['date']
        assert {m: best_quality(q) for m, q in units.items()} == {m: v[f'quality_{m}'] for m in MODALITY_ORDER
                                                                  if v[f'quality_{m}']}, v['date']
    reformat = [r for r in scans if r['role'] == 'T1' and r['counted'] == 'false']
    assert len(reformat) == 1 and reformat[0]['kind'] != 'native'  # the reformat of 2015: no acquisition, no unit
    # select agrees on every column the two scan files share, for every volume, and on the visits.
    assert runner.main('select', ['--project-root', str(project)]) == 0
    shared = [k for k in data.SCAN_FIELDS if k in VOLUME_FIELDS]
    assert set(data.SCAN_FIELDS) - set(shared) == {'date', 'counted', 'quality'}
    volumes = rows(project / 'Selected/selection_volumes.csv')
    assert sorted(r['source'] for r in volumes) == sorted(r['source'] for r in scans)
    by_source = {r['source']: r for r in scans}
    for r in volumes:
        assert {k: by_source[r['source']][k] for k in shared} == {k: r[k] for k in shared}, r['volume_id']
    evaluated = {(r['subject_id'], r['session'], r['sessions']) for r in rows(project / 'Selected/selection.csv')
                 if r['outcome'] != 'source_not_ready'}
    assert evaluated == {(r['subject_id'], r['session'], r['uploads']) for r in visits}


def test_every_count_of_the_summary_follows_from_the_data_files(shared_study, capsys):
    """The summary's numbers, rebuilt from visits.csv and subjects.csv (and the protocols from the counted rows of
    scans.csv), are the tables' numbers: visits each, first to last, the modality combinations' parts (0.12.0),
    quality bins, scanners per year, protocols, scan sets and gaps; and the Visits block's modalities line."""
    from collections import Counter
    from mri_dicom_pipeline.describe import (FOLLOW_LABELS, LONG_FOLLOW_LABELS, LONG_VISIT_BINS, MODALITY_ORDER,
                                             QUALITY_BINS, VISIT_BINS, follow_bin, visits_bin)
    from mri_dicom_pipeline.plots.tables import gap_rows
    project = shared_study
    before = set(folders(project))
    assert summarize(project, '--modalities', 'all', '--no-plots') == 0
    folder = new_folder(project, before)
    found = data_rows(folder)
    visits, scans, subjects = found['sessions.csv'], found['scans.csv'], found['subjects.csv']
    listed = ['T1', 'T1_POST', 'FLAIR', 'DWI']
    # 0.26.0: sessions_follow_up's bins run to 20+, and sessions_at_least counts the same subjects "at least"
    each = Counter(visits_bin(int(r['sessions']), 20) for r in subjects)
    span = Counter(follow_bin(int(r['sessions']), int(r['span_days']), LONG_FOLLOW_LABELS) for r in subjects)
    assert {(r['panel'], r['bin']): int(r['subjects']) for r in table(folder, 'sessions_follow_up')} == {
        **{('sessions each', b): each[b] for b in LONG_VISIT_BINS},
        **{('first to last', b): span[b] for b in LONG_FOLLOW_LABELS}}
    assert [(r['bin'], int(r['subjects'])) for r in table(folder, 'sessions_at_least')] == [
        (f'{n}+', sum(int(r['sessions']) >= n for r in subjects)) for n in range(1, 21)]
    # modality_combinations (0.12.0): a modality is 3D at a visit when its best quality bin is a 3D one.
    three_d = {'T1', 'T1_POST', 'T2', 'FLAIR', 'SWI', 'QSM', 'GRE'}

    def part(r, others):
        if not r['quality_T1'].startswith('3D'):
            return 'no 3D T1'
        return 'all 3D' if all(r[f'quality_{m}'].startswith('3D') for m in others if m in three_d) else \
            '3D T1, another only 2D'

    combos = Counter()
    for r in visits:
        for others in ((), ('FLAIR',), ('FLAIR', 'T2'), ('FLAIR', 'SWI'), ('FLAIR', 'DWI'), ('FLAIR', 'QSM'),
                       ('FLAIR', 'T1_POST')):
            if r['n_T1'] != '0' and all(r[f'n_{m}'] != '0' for m in others):
                combos[(' + '.join(('T1', *others)), part(r, others))] += 1
    assert {(r['combination'], r['part']): int(r['sessions']) for r in table(folder, 'modality_combinations')
            if r['sessions'] != '0'} == dict(combos)
    quality = {m: Counter(r[f'quality_{m}'] for r in visits if r[f'n_{m}'] != '0') for m in listed}
    assert {(r['modality'], r['bin']): int(r['sessions']) for r in table(folder, 'scan_quality')} == {
        (m, b): quality[m][b] for m in listed for b in QUALITY_BINS}
    scanners = Counter((r['year'], r['scanner']) for r in visits)
    assert {(r['year'], r['scanner']): int(r['sessions']) for r in table(folder, 'scanners_by_year')
            if r['sessions'] != '0'} == dict(scanners)
    families = Counter((r['role'], r['family'] or 'unknown') for r in scans
                       if r['counted'] == 'true' and r['role'] in listed)
    assert {(r['modality'], r['family']): int(r['units']) for r in table(folder, 'protocols')} == dict(families)
    out = capsys.readouterr().out
    present = {m: sum(r[f'n_{m}'] != '0' for r in visits) for m in MODALITY_ORDER}
    assert '  modalities      ' + ', '.join(f'{m} {n}' for m, n in present.items() if n) + '\n' in out
    sets = {}
    from mri_dicom_pipeline.summarize.data import SET_COLUMNS
    from mri_dicom_pipeline.plots.tables import SCAN_SETS
    for (_, name, _, _), column in zip(SCAN_SETS, SET_COLUMNS):
        having = [r for r in subjects if r[f'{column}_sessions'] != '0']
        assert sum(int(r[f'{column}_sessions']) for r in having) == sum(r[column] == 'true' for r in visits)
        each = Counter(visits_bin(int(r[f'{column}_sessions'])) for r in having)
        span = Counter(follow_bin(int(r[f'{column}_sessions']), int(r[f'{column}_span_days'])) for r in having)
        sets[(name, 'subjects', '')] = len(having)
        sets |= {(name, 'sessions each', b): each[b] for b in VISIT_BINS}
        sets |= {(name, 'first to last', b): span[b] for b in FOLLOW_LABELS}
    assert {(r['set'], r['panel'], r['bin']): int(r['subjects']) for r in table(folder, 'scan_sets')} == sets
    days = {}
    for r in visits:
        days.setdefault(r['subject_id'], []).append(int(r['days_since_first']))
    gaps = [b - a for d in days.values() for a, b in zip(d, d[1:])]
    assert [(r['from_months'], r['gaps']) for r in table(folder, 'gaps')] == [
        (str(r['from_months']), str(r['gaps'])) for r in gap_rows(gaps)]


def test_no_data_leaves_data_out_and_the_date_window_limits_the_rows(shared_study, capsys):
    """--no-data writes no data/ and says so. A repeated run gives identical data/ files. With --visits-from
    and --visits-to, visits.csv, scans.csv and subjects.csv keep only what lies between the dates, while
    pipeline_sessions.csv lists all six sessions and flags the two before and after; S003's session lies between
    them and is still not converted."""
    project = shared_study
    before = set(folders(project))
    capsys.readouterr()
    assert summarize(project, '--no-plots', '--no-data') == 0
    out = capsys.readouterr().out
    assert '\nData: not written (--no-data)\nWrote Reports/summary/' in out and 'data/' not in out
    folder = new_folder(project, before)
    assert sorted(p.name for p in folder.iterdir()) == ['criteria.json', 'summary.txt', 'tables']
    criteria = json.loads((folder / 'criteria.json').read_text())
    assert criteria['given']['no_data'] is True and criteria['data'] == {'written': False, 'files': []}
    assert summarize(project, '--no-plots') == 0
    assert summarize(project, '--no-plots') == 0
    first, second = folders(project)[-2:]
    assert first != folder and second != folder
    assert digest(first / 'data') == digest(second / 'data') and len(digest(first / 'data')) == 12
    before = set(folders(project))
    assert summarize(project, '--no-plots', '--sessions-from', '2016-01-01', '--sessions-to', '20171231') == 0
    (window,) = set(folders(project)) - before
    found = data_rows(window)
    assert [(r['upload'], r['described'], r['reason'], r['outside_dates']) for r in found['pipeline_uploads.csv']] \
        == [('20150310', 'false', '', 'true'), ('20160415', 'true', '', 'false'), ('20160415_2', 'true', '', 'false'),
            ('20180520', 'false', '', 'true'), ('20170101', 'true', '', 'false'),
            ('20170601', 'false', 'not_converted', 'false')]
    assert [(r['subject_id'], r['date'], r['session_number'], r['days_since_first'])
            for r in found['sessions.csv']] == [
        ('S001', '2016-04-15', '1', '0'), ('S002', '2017-01-01', '1', '0')]
    assert sorted({r['date'] for r in found['scans.csv']}) == ['2016-04-15', '2017-01-01']
    assert [(r['subject_id'], r['sessions'], r['first_session'], r['last_session'], r['span_days'])
            for r in found['subjects.csv']] == [('S001', '1', '2016-04-15', '2016-04-15', '0'),
                                                ('S002', '1', '2017-01-01', '2017-01-01', '0')]
    # 0.26.0: the reference CSV's sessions inside the dates only
    assert [tuple(r.values()) for r in found['listed_sessions.csv']] == [
        ('S001', '2016-04-15', 'processed', ''), ('S002', '2017-01-01', 'processed', ''),
        ('S003', '2017-06-01', 'uploaded_not_processed', 'not converted yet')]


def test_subject_ids_and_visit_dates_are_in_data_and_nowhere_else(shared_study, monkeypatch, capsys):
    """The study's subject IDs, session labels and visit dates (YYYYMMDD and YYYY-MM-DD) are in data/, and in no
    other file of the folder (a PNG in every chunk but its compressed pixels), in no text of a plot and not on the
    console. 0.17.0: but plots/'s timelines, labelled by subject ID on calendar years: no ID or date in
    plots/deidentified/, tables/, summary.txt or criteria.json, nor in the text of a figure saved anywhere else."""
    pytest.importorskip('matplotlib')
    project = shared_study
    before = set(folders(project))
    found = text_artists(monkeypatch)
    capsys.readouterr()
    assert summarize(project, '--modalities', 'all') == 0
    captured = capsys.readouterr()
    folder = new_folder(project, before)
    needles = {s for s, _ in SESSIONS} | {d for _, d in SESSIONS} | {f'{d[:4]}-{d[4:6]}-{d[6:]}' for _, d in SESSIONS}
    needles.add('20160415_2')
    # 0.17.0: plots/ has the timelines labelled with the IDs (data/ had them from 0.12.1 to 0.16.1); every figure
    # saved into plots/deidentified/, and every other figure of plots/, has none.
    assert sorted({name.split('/')[0] for name, _ in found if '/' in name}) == ['deidentified']
    outside = {'console': captured.out + captured.err,
               'figures': '\n'.join(text for name, texts in found if not name.startswith('timelines')
                                    for text, _ in texts)}
    for path in folder.rglob('*'):
        parts = path.relative_to(folder).parts
        if path.is_file() and parts[0] != 'data' and not (parts[0] == 'plots' and parts[1].startswith('timelines')):
            outside[path.relative_to(folder).as_posix()] = searchable_bytes(path).decode('utf-8', 'replace')
    # The console, the figures' text, summary.txt and criteria.json, every plot of plots/deidentified/, the plots of
    # plots/ but its timelines (0.28.0: its protocol names among them), and every table.
    assert len(outside) == 2 + 2 + len(PLOT_FILES) + len(COPIED) + len(NAME_FILES) + len(MASTER_TABLES)
    assert {name: sorted(n for n in needles if n in text) for name, text in outside.items()
            if any(n in text for n in needles)} == {}
    labels = {text for name, texts in found if name.startswith('timelines') for text, _ in texts}
    assert {'S001', 'S002'} <= labels
    inside = '\n'.join(path.read_text(encoding='utf-8') for path in (folder / 'data').glob('*.csv'))
    assert sorted(n for n in needles if n not in inside) == []
    assert str(project) not in inside and project.as_posix() not in inside


# ---- 0.12.0: criteria across visits on the master data, the timelines, not_identified --------------------------------

MASTER_RESULT = """\
Result
  sessions        2 qualifying, 2 not qualifying
  subjects        1 with a qualifying session; 1 qualify now
  not now         1: too few sessions 0, intervals 0, span 0, no qualifying session 1
  chain span      1 session: 0, <1 y: 0, 1-2 y: 1, 2-3 y: 0, 3-4 y: 0, 4-5 y: 0, 5-6 y: 0, 6-7 y: 0, 7-8 y: 0,
                  8-9 y: 0, 9-10 y: 0, 10+ y: 0

"""


def test_criteria_on_the_master_data(shared_study, monkeypatch, capsys):
    """--require T1,FLAIR --min-visits 2 on the study: S001's visits of 2015 and 2016 have an acquisition of T1 and of
    FLAIR (the 2016 FLAIR is 2D, which counts), its 2018 visit lacks FLAIR, S002 has none: S001 qualifies, 402 days
    apart, and S002 has no qualifying visit. Nothing is pending on the master data, so nothing says "after review":
    not the text, the funnel, the overview or the timelines."""
    project = shared_study
    before = set(folders(project))
    found = text_artists(monkeypatch) if plots.available() else []
    capsys.readouterr()
    assert summarize(project, '--require', 'T1,FLAIR', '--min-sessions', 2) == 0
    out = capsys.readouterr().out
    assert '\ncriteria: T1 and FLAIR required (--require); at least 2 qualifying sessions\n' in out
    assert 'modalities: T1, T1_POST, T2, FLAIR, DWI, SWI and QSM (default; --modalities all for every modality)\n' \
        in out
    # 0.26.0: sessions_at_least and the not-processed timeline; listed_sessions.csv
    # 0.28.0: the four protocol_names figures; protocol_names.csv and protocol_names.txt
    assert '\n\n' + MASTER_RESULT + plots_line('Plots: 35 written in plots/ (subject IDs and session dates; '
                                                'timelines: 7 PDFs, 7 pages), 35 in plots/deidentified/ to share, '
                                                f'with their tables in tables/{SKIPS}') in out
    assert f'\nData: 13 files in data/ (subject IDs and session dates; {SHARE})\n' in out
    assert 'after review' not in out
    assert out.rstrip().endswith('To publish: mri-dicom-pipeline select --publish with your select options and '
                                 '--subjects REPORT_ROOT/summary/' + out.rstrip().split('REPORT_ROOT/summary/')[1])
    assert '/data/qualifying_subjects.csv (these counts are of acquisitions: select still chooses each scan' in out
    folder = new_folder(project, before)
    assert [(r['step'], r['subjects']) for r in table(folder, 'funnel')] == [
        ('subjects in scope', '2'), ('with a qualifying session', '1'), ('with 2+ qualifying sessions', '1'),
        ('qualify now', '1')]
    assert [(r['row'], r['group'], r['after_from_years']) for r in table(folder, 'overview')] == [
        ('1', 'qualifies', ''), ('2', 'no qualifying session', '')]
    assert [(r['combination'], r['part'], r['sessions']) for r in table(folder, 'chain_modality_combinations')
            if r['sessions'] != '0'] == [('T1', 'all 3D', '2'), ('T1 + FLAIR', 'all 3D', '1'),
                                       ('T1 + FLAIR', '3D T1, another only 2D', '1'),
                                       ('T1 + FLAIR + T1_POST', '3D T1, another only 2D', '1')]  # 0.15.0: 2016's
    rows = data_rows(folder)
    visits, subjects = rows['sessions.csv'], rows['subjects.csv']
    assert list(visits[0])[-3:] == ['status', 'missing', 'in_chain']
    assert [(r['status'], r['missing'], r['in_chain']) for r in visits] == [
        ('qualifying', '', 'true'), ('qualifying', '', 'true'), ('not_qualifying', 'FLAIR', 'false'),
        ('not_qualifying', 'FLAIR', 'false')]
    assert list(subjects[0])[-7:] == ['sessions_qualifying', 'qualifies', 'chain', 'chain_sessions', 'chain_span_days',
                                      'chain_span_years', 'reason']
    assert [(r['qualifies'], r['chain_sessions'], r['chain_span_days'], r['reason']) for r in subjects] == [
        ('true', '2', '402', ''), ('false', '0', '', 'no_qualifying_session')]
    with (folder / 'data/qualifying_subjects.csv').open(newline='', encoding='utf-8') as f:
        assert list(csv.DictReader(f)) == [{'subject_id': 'S001'}]
    criteria = json.loads((folder / 'criteria.json').read_text())
    assert criteria['criteria'] == {
        'given': {'require': 'T1,FLAIR', 'min_visits': 2, 'min_interval': None, 'max_interval': None,
                  'min_span': None},
        'resolved': {'require': ['T1', 'FLAIR'], 'require_from': 'option', 'min_visits': 2,
                     'min_interval_days': None, 'max_interval_days': None, 'min_span_days': None}}
    assert criteria['data']['files'] == [f'data/{name}' for name in DATA_ORDER] + ['data/qualifying_subjects.csv']
    if found:
        page = [t for name, texts in found if name == 'deidentified/timelines.pdf page 1' for t, _ in texts]
        joined = ' '.join(' '.join(page).split())
        assert 'not 3D' in page and '2D only' not in page and 'chain once reviews are done' not in joined
        assert 'qualifying chain' in page and 'no qualifying session' in page
        legend = [t for name, texts in found if name == 'overview.png' for t, _ in texts]
        assert 'qualifying chain' in legend and 'chain once reviews are done (up to)' not in legend
        # 0.12.1: the copy with IDs, in the same order (S001 qualifies, row 1; S002 has no qualifying visit, row 2);
        # 0.17.0: plots/'s, on calendar years (2015 to 2019: the visits and S003's problem visit lie in 2015-2018).
        copy = [t for name, texts in found if name == 'timelines.pdf page 1' for t, _ in texts]
        assert [t for t in page if t.startswith('row ')] == ['row 1', 'row 2']
        assert [t for t in copy if t in ('S001', 'S002')] == ['S001', 'S002']
        assert not [t for t in copy if t.startswith('row ')]
        notes = ('"row N" is the subject\'s row in subjects.csv',
                 'Lanes are labelled by subject ID; plots/deidentified/timelines.pdf is the copy to share')
        assert notes[0] in page and notes[1] in copy
        years = [str(y) for y in range(2015, 2020)]
        assert list(dict.fromkeys(t for t in copy if t in years)) == years and 'year' in copy
        x_words = ("x is years since the subject's first session", "x is the session's date")
        axis = ('0', '1', '2', '3', '4', "years since the subject's first session")
        assert [t for t in words(copy) if t not in ('S001', 'S002', notes[1], 'year', *years)] == [  # the same header
            t.replace(*x_words) for t in words(page) if t not in ('row 1', 'row 2', notes[0], *axis)]  # and legends
    # With no modality required, every described visit qualifies.
    assert summarize(project, '--min-sessions', 3, '--no-plots') == 0
    out = capsys.readouterr().out
    assert 'criteria: no modality required (--require names none); at least 3 qualifying sessions\n' in out
    assert '  sessions        4 qualifying, 0 not qualifying\n' in out
    assert '2 with a qualifying session; 1 qualify now' in out


def test_every_count_of_the_criteria_follows_from_the_data_files(shared_study, capsys):
    """The master's Result block, funnel, chain spans and qualifying gaps, rebuilt from visits.csv and subjects.csv."""
    from collections import Counter
    from datetime import date
    from mri_dicom_pipeline.describe import FOLLOW_LABELS, follow_bin
    from mri_dicom_pipeline.plots.tables import gap_rows
    project = shared_study
    before = set(folders(project))
    capsys.readouterr()
    assert summarize(project, '--require', 'T1', '--min-sessions', 2, '--max-interval', '2y', '--no-plots') == 0
    out = capsys.readouterr().out
    folder = new_folder(project, before)
    rows = data_rows(folder)
    visits, subjects = rows['sessions.csv'], rows['subjects.csv']
    status = Counter(r['status'] for r in visits)
    assert f"  sessions        {status['qualifying']} qualifying, {status['not_qualifying']} not qualifying\n" in out
    now = [r for r in subjects if r['qualifies'] == 'true']
    with_one = sum(r['sessions_qualifying'] != '0' for r in subjects)
    assert f"  subjects        {with_one} with a qualifying session; {len(now)} qualify now\n" in out
    spans = Counter(follow_bin(int(r['chain_sessions']), int(r['chain_span_days'])) for r in now)
    assert block_line(out.splitlines(), 'chain span') == ', '.join(f'{b}: {spans[b]}' for b in FOLLOW_LABELS)
    fail = Counter(r['reason'] for r in subjects if r['qualifies'] == 'false')
    assert [(r['step'], int(r['subjects'])) for r in table(folder, 'funnel')] == [
        ('subjects in scope', len(subjects)),
        ('with a qualifying session', len(subjects) - fail['no_qualifying_session']),
        ('with 2+ qualifying sessions', len(subjects) - fail['no_qualifying_session'] - fail['too_few_sessions']),
        ('with each gap at most 2y', len(now)), ('qualify now', len(now))]
    days = {}
    for r in visits:
        if r['status'] == 'qualifying':
            days.setdefault(r['subject_id'], []).append(date.fromisoformat(r['date']).toordinal())
    gaps = [b - a for d in days.values() for a, b in zip(d, d[1:])]
    assert [(r['from_months'], r['gaps']) for r in table(folder, 'qualifying_gaps') if r['kind'] == 'bin'] == [
        (str(r['from_months']), str(r['gaps'])) for r in gap_rows(gaps)]
    with (folder / 'data/qualifying_subjects.csv').open(newline='', encoding='utf-8') as f:
        assert [r['subject_id'] for r in csv.DictReader(f)] == [r['subject_id'] for r in now]


def test_the_timelines_show_every_subject_with_hollow_cells_unless_3d():
    """Every subject in scope has a lane, in subjects.csv order without criteria. A cell is filled for a 3D
    acquisition, hollow when the modality has acquisitions and none is recorded as 3D (0.13.0; pale before), and filled
    for any acquisition of a modality that is never 3D (DWI); none, no box, for no acquisition (0.13.0; light gray
    before). 0.17.0: an acquisition with no type in its header (acq "") is not 3D, as the scan sets count it: a 2D T1
    with a T1 of no type is hollow, and so is a T1 of no type alone (both were filled until 0.16.1); a 3D T1 with a T1
    of no type is filled. The legend's word for the hollow box is "not 3D". A select folder's cells are unchanged: a
    chosen scan of no type is filled, a chosen 2D scan hollow."""
    from mri_dicom_pipeline.plots import tables, timelines
    from mri_dicom_pipeline.summarize import data, longitudinal

    def record(subject, day, modalities):
        return {'subject': subject, 'day': 736000 + day, 'year': 2016, 'status': 'described', 'counted': True,
                'modalities': {m: [{'acq': acq, 'quality': {'2D': '2D', '3D': '3D <=1.0 mm'}.get(acq, 'unknown')}
                                   for acq in acqs] for m, acqs in modalities.items()}}

    records = [record('b', 10, {'T1': ['3D'], 'FLAIR': ['2D']}), record('b', 400, {'T1': ['2D', '2D'], 'DWI': ['2D']}),
               record('a', 5, {'T1': ['2D', '3D']}), record('c', 0, {'T1': ['2D', ''], 'FLAIR': ['']}),
               record('c', 100, {'T1': ['']}), record('c', 200, {'T1': ['3D', ''], 'DWI': ['']})]
    scope = data.scope_of(records)
    assert [s['subject_id'] for s in scope] == ['a', 'b', 'c']
    lanes = longitudinal.lanes(scope, ['T1', 'FLAIR', 'DWI'], 'master', False)
    assert [(lane['row'], lane['subject'], lane['group'], lane['chain'], lane['after']) for lane in lanes] == [
        (1, 'a', '', None, None), (2, 'b', '', None, None), (3, 'c', '', None, None)]
    assert [v['cells'] for v in lanes[0]['visits']] == [['filled', 'none', 'none']]
    assert [v['cells'] for v in lanes[1]['visits']] == [['filled', 'hollow', 'none'], ['hollow', 'none', 'filled']]
    assert [v['cells'] for v in lanes[2]['visits']] == [['hollow', 'hollow', 'none'], ['hollow', 'none', 'none'],
                                                        ['filled', 'none', 'filled']]
    assert [tables.has_3d_t1(v) for v in records[3:]] == [False, False, True]  # the scan sets agree
    assert [keys[1][2] for _, keys in timelines.cell_keys(['T1', 'FLAIR'], 'master')] == ['not 3D', 'not 3D']
    # A select folder: a chosen scan is filled whatever its type, but a chosen 2D scan of a modality that can be 3D.
    chosen = {'status': 'evaluated', 'outcomes': {'T1': 'selected', 'FLAIR': 'selected', 'T2': 'review_required',
                                                  'SWI': 'missing', 'DWI': 'selected'},
              'modalities': {'T1': [{'acq': ''}], 'FLAIR': [{'acq': '2D'}], 'DWI': [{'acq': '2D'}]}}
    assert [longitudinal.cell(chosen, m, 'derivative') for m in ('T1', 'FLAIR', 'T2', 'SWI', 'DWI')] == [
        'filled', 'hollow', 'review', 'none', 'filled']
    plot = tables.timelines(lanes, ['T1', 'FLAIR', 'DWI'], ['included: All data'], '', 'master', False)
    assert [lane['row'] for lane in plot.data['lanes']] == [1, 2, 3] and plot.skip == ''
    assert (plot.data['now'], plot.data['after'], plot.data['rest']) == (0, 0, 3)
    assert tables.timelines([], ['T1'], [], '', 'master', False).skip == 'no subject in scope'


def pdf_pages(path):
    return len(re.findall(rb'/Type\s*/Page\b(?!s)', path.read_bytes()))


def test_the_timelines_are_drawn_again_in_plots_with_subject_ids(shared_study, monkeypatch, capsys):
    """0.12.1: the copy of the timelines labelled by subject ID: S001 and S002, the two subjects in scope (S003 is not
    converted). 0.17.0: it is plots/'s, on calendar years, and plots/deidentified/'s keeps "row N"; until 0.16.1 the
    copy was in data/ and plots/ had "row N". data/ holds the CSV files (and, 0.28.0, protocol_names.txt) only: the
    Data line counts them, and criteria.json lists them alone. With --no-data, plots/deidentified/ is complete,
    plots/ holds the other plots and no timeline, data/ is not written, and the Plots line says plots/ holds no ID."""
    pytest.importorskip('matplotlib')
    project = shared_study
    found = text_artists(monkeypatch)
    before = set(folders(project))
    capsys.readouterr()
    assert summarize(project) == 0
    out = capsys.readouterr().out
    folder = new_folder(project, before)
    assert '\n' + DRAWN + '\n' + DATA_LINE + '\n' in out
    assert sorted(p.name for p in (folder / 'data').iterdir()) == sorted(DATA_FILES)
    assert plot_folders(folder) == (sorted(PLOT_FILES),) * 2
    for name in TIMELINE_FILES[::2]:  # 0.13.0: each scan set's timeline too
        assert pdf_pages(folder / 'plots' / name) == pdf_pages(folder / 'plots/deidentified' / name) == 1, name
    files = json.loads((folder / 'criteria.json').read_text())['data']['files']
    assert files == [f'data/{name}' for name in DATA_ORDER]
    texts = {name: [t for t, _ in found_texts] for name, found_texts in found}
    for name in ('timelines.pdf page 1', 'timelines_p1.png'):
        shared = texts[f'deidentified/{name}']
        assert [t for t in shared if t.startswith('row ') or t.startswith('S00')] == ['row 1', 'row 2']
        assert [t for t in texts[name] if t.startswith('row ') or t.startswith('S00')] == ['S001', 'S002']
    assert '"row N" is the subject\'s row in subjects.csv' in texts['deidentified/timelines.pdf page 1']
    assert 'Lanes are labelled by subject ID; plots/deidentified/timelines.pdf is the copy to share' in \
        texts['timelines.pdf page 1']
    found.clear()
    before = set(folders(project))
    assert summarize(project, '--no-data') == 0
    out = capsys.readouterr().out
    folder = new_folder(project, before)
    assert '\nPlots: 9 written in plots/ (no subject IDs or dates: --no-data), 27 in plots/deidentified/ to share ' \
           f'(timelines: 7 PDFs, 7 pages), with their tables in tables/{SKIPS}\nData: not written (--no-data)\n' in out
    assert plot_folders(folder) == (sorted(COPIED), sorted(PLOT_FILES)) and not (folder / 'data').exists()
    assert json.loads((folder / 'criteria.json').read_text())['data'] == {'written': False, 'files': []}
    assert 'deidentified/timelines.pdf page 1' in dict(found)
    assert not [name for name, _ in found if name.startswith('timelines')]


def test_a_timeline_per_scan_set_on_the_master_data(shared_study, monkeypatch, capsys):
    """0.13.0: a timeline per scan set with a subject, in plots/deidentified/ and with the subject IDs in plots/
    (0.17.0; in plots/ and data/ until 0.16.1). 3D T1: S001 (its 2015 and 2016 visits, 402 days apart; its 2018 visit
    has a 2D T1 only, not drawn since 0.17.0) and S002 (one visit), rows 1 and 2. 3D T1 + FLAIR: S001 alone, row 1. 3D
    T1 + FLAIR + T1_POST (0.15.0): S001 alone, its 2016 visit, row 1, its cells T1, FLAIR and T1_POST. The other four
    sets have no subject: their timelines are skipped and named. With criteria, a set's timeline has no chain line and
    no group: each lane's label is its visits with the set and their span, and its legend names its modalities'
    symbols; the Plots line counts its files, and the Data line and criteria.json data/'s files only: CSV files and
    (0.28.0) protocol_names.txt."""
    pytest.importorskip('matplotlib')
    project = shared_study
    found = text_artists(monkeypatch)
    before = set(folders(project))
    capsys.readouterr()
    assert summarize(project, '--require', 'T1,FLAIR', '--min-sessions', 2) == 0
    out = capsys.readouterr().out
    folder = new_folder(project, before)
    assert 'Plots: 35 written in plots/ (subject IDs and session dates; timelines: 7 PDFs, 7 pages), 35 in ' \
           f'plots/deidentified/ to share, with their tables in tables/{SKIPS}\n' in out  # 0.28.0: + 4 names
    assert f'\nData: 13 files in data/ (subject IDs and session dates; {SHARE})\n' in out
    for names in plot_folders(folder):
        assert sorted(name for name in names if name.startswith('timelines')) == sorted(TIMELINE_FILES)
    assert [name for name in json.loads((folder / 'criteria.json').read_text())['data']['files']
            if not name.endswith('.csv')] == ['data/protocol_names.txt']
    texts = {name: [t for t, _ in figure] for name, figure in found}
    t1 = texts['deidentified/timelines_t1.pdf page 1']
    t1_flair = texts['deidentified/timelines_t1_flair.pdf page 1']
    assert 'Subject timelines, 3D T1: page 1 of 1' in t1 and 'Subject timelines, 3D T1 + FLAIR: page 1 of 1' in t1_flair
    subtitle = ' '.join(' '.join(t for t in t1 if t.startswith('Included:')).split())
    assert 'lanes 1-2 of 2: the subjects with at least one session with 3D T1 (T1 3D), in subjects.csv order, and ' \
           "only their sessions with the set; x is years since the subject's first session" in subtitle
    assert 'criteria:' not in subtitle
    assert [t for t in t1 if t.startswith('row ')] == ['row 1', 'row 2']
    assert [t for t in t1 if 'with the set ·' in t] == ['2 sessions with the set · 1.1 y',
                                                        '1 session with the set · 0.0 y']
    assert [t for t in t1_flair if t.startswith('row ')] == ['row 1']
    assert [t for t in t1_flair if 'with the set ·' in t] == ['2 sessions with the set · 1.1 y']
    for page in (t1, t1_flair):
        assert not {'Lines:', 'qualifying chain', 'follow-up', 'no qualifying session'} & set(page)
        assert not [t for t in page if t.startswith('qualifies')]
    assert ['T1', '3D', 'not 3D'] == [t for t in t1 if t in ('T1', 'FLAIR', '3D', 'not 3D')]
    assert ['T1', '3D', 'not 3D', 'FLAIR', '3D', 'not 3D'] == [t for t in t1_flair
                                                               if t in ('T1', 'FLAIR', '3D', 'not 3D')]
    copy = texts['timelines_t1.pdf page 1']
    assert [t for t in copy if t in ('S001', 'S002')] == ['S001', 'S002'] and not [t for t in copy
                                                                                 if t.startswith('row ')]
    assert 'Lanes are labelled by subject ID; plots/deidentified/timelines_t1.pdf is the copy to share' in copy
    assert [t for t in texts['timelines_t1_flair_p1.png'] if t in ('S001', 'S002')] == ['S001']
    post = texts['deidentified/timelines_t1_flair_t1post.pdf page 1']  # 0.15.0
    assert 'Subject timelines, 3D T1 + FLAIR + T1_POST: page 1 of 1' in post
    assert [t for t in post if t.startswith('row ')] == ['row 1']
    assert [t for t in post if 'with the set ·' in t] == ['1 session with the set · 0.0 y']
    assert [t for t in post if t in ('T1', 'FLAIR', 'T1_POST')] == ['T1', 'FLAIR', 'T1_POST']
    assert not [name for name in texts if name.startswith(('timelines_t1_flair_', 'deidentified/timelines_t1_flair_'))
                and any(key in name for key in ('_t2', '_swi', '_dwi', '_qsm'))]


def test_only_the_data_copy_reads_the_lanes_subject():
    """0.12.1: a lane carries its subject ID for the copy labelled by subject ID (data/'s until 0.16.1, plots/'s since
    0.17.0), and since 0.17.0 the day numbers of its visits and lines for that copy's calendar axis. The overview's
    table, built from the same lanes, and the timelines plot, its rows and plots/deidentified/'s pages, never read
    them: every lane and visit here fails the test when one is read. plots/'s copy reads them, which shows the guard
    works."""
    from mri_dicom_pipeline.plots import tables
    from mri_dicom_pipeline.summarize import data, longitudinal

    class Guarded(dict):
        def __getitem__(self, key):
            if key in ('subject', 'day', 'follow_days', 'chain_days', 'after_days'):
                raise AssertionError(f'the {"subject ID" if key == "subject" else key} was read')
            return super().__getitem__(key)

        def get(self, key, default=None):
            return self[key] if key in self else default

    def record(subject, day, status='qualifying'):
        return {'subject': subject, 'day': 736000 + day, 'year': 2016, 'status': 'described', 'counted': True,
                'modalities': {'T1': [{'acq': '3D', 'quality': '3D <=1.0 mm'}]},
                'criteria': {'in_chain': status == 'qualifying', 'in_chain_after_review': False}}

    scope = data.scope_of([record('IDSENT_A', 0), record('IDSENT_A', 400), record('IDSENT_B', 10)])
    for s, (qualifies, reason) in zip(scope, ((True, ''), (False, 'too_few_visits'))):
        s.update(qualifies=qualifies, qualifies_after_review=qualifies, reason=reason)
    lanes = [Guarded(lane, visits=[Guarded(v) for v in lane['visits']])
             for lane in longitudinal.lanes(scope, ['T1'], 'master', True)]
    assert [dict.__getitem__(lane, 'subject') for lane in lanes] == ['IDSENT_A', 'IDSENT_B']
    assert [dict.__getitem__(lane, 'follow_days') for lane in lanes] == [(736000, 736400), (736010, 736010)]
    overview = tables.overview(lanes, ['criteria: x'])
    assert 'subject' not in overview.columns and 'IDSENT' not in repr(overview.rows) + overview.subtitle
    plot = tables.timelines(lanes, ['T1'], ['criteria: x'], '', 'master', True)
    assert plot.columns is None and plot.rows == []
    if not plots.available():
        return
    from mri_dicom_pipeline.plots import style, timelines
    with style.context():
        texts = style.figure_text(timelines.page(plot, 0))
        assert [t for t in texts if t.startswith('row ')] == ['row 1', 'row 2']
        assert not [t for t in texts if 'IDSENT' in t]
        with pytest.raises(AssertionError, match='the subject ID was read'):
            timelines.fit(plot, True)
        with pytest.raises(AssertionError, match='the day was read'):
            timelines.page(plot, 0, ids=True)


def test_the_seven_modality_timeline_on_the_master_data(shared_study, monkeypatch, capsys):
    """0.15.0: timelines_modalities.pdf, right after timelines.pdf, one more PDF in the Plots line, in
    plots/deidentified/ with "row N" and in plots/ with the subject IDs (0.17.0; in plots/ and data/ until 0.16.1), at
    timelines.pdf's box size; with --no-data, plots/deidentified/ only. Its lanes: S001 and S002, rows 1 and 2,
    every visit with seven cells, top to bottom T1, FLAIR, T2, DWI, SWI, QSM and T1_POST, though --modalities lists
    T1 alone: S001's 2015 visit a 3D T1 and a 3D FLAIR, its 2016 visit a 3D T1, a 2D FLAIR (hollow) and a 3D T1_POST,
    its 2018 visit a 2D T1 SE (hollow); S002's visit a 3D T1 and a DWI (filled: never 3D)."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import style, tables
    from test_plots import drawn_cells, timeline_boxes
    project = shared_study
    found = text_artists(monkeypatch)
    saved, pdf = {}, style.save_pdf

    def keep(figures, path):
        saved[f'{Path(path).parent.name}/{Path(path).name}'] = figures
        pdf(figures, path)

    monkeypatch.setattr(style, 'save_pdf', keep)
    before = set(folders(project))
    capsys.readouterr()
    assert summarize(project, '--modalities', 'T1') == 0
    out = capsys.readouterr().out
    folder = new_folder(project, before)
    assert '(subject IDs and session dates; timelines: 7 PDFs, 7 pages)' in out  # 0.26.0: + the not-processed
    assert TIMELINE_FILES[2:4] == MODALITY_TIMELINE
    for names in plot_folders(folder):
        assert set(MODALITY_TIMELINE) <= set(names)
    texts = {name: [t for t, _ in figure] for name, figure in found}
    page = texts['deidentified/timelines_modalities.pdf page 1']
    assert 'Subject timelines, seven modalities: page 1 of 1' in page
    assert 'lanes 1-2 of 2: every subject in scope, in subjects.csv order' in ' '.join(' '.join(page).split())
    assert [t for t in page if t.startswith('row ')] == ['row 1', 'row 2']
    assert [t for t in page if ' · ' in t] == ['3 sessions · 3.2 y', '1 session · 0.0 y']
    assert [t for t in page if t in tables.MODALITY_CELLS] == list(tables.MODALITY_CELLS)
    copy = texts['timelines_modalities.pdf page 1']
    assert [t for t in copy if t in ('S001', 'S002')] == ['S001', 'S002'] and not [t for t in copy
                                                                                 if t.startswith('row ')]
    assert 'Lanes are labelled by subject ID; plots/deidentified/timelines_modalities.pdf is the copy to share' in copy
    (fig,), (reference,) = saved['deidentified/timelines_modalities.pdf'], saved['deidentified/timelines.pdf']
    c = [style.MODALITY_COLORS[m] for m in tables.MODALITY_CELLS]  # the rows top to bottom (0.16.1: by modality)
    assert drawn_cells(fig) == {(2, 0.0): [('filled', c[0]), ('filled', c[1])],
                                (2, 1.1): [('filled', c[0]), ('hollow', c[1]), ('filled', c[6])],
                                (2, 3.2): [('hollow', c[0])], (1, 0.0): [('filled', c[0]), ('filled', c[3])]}
    sizes = {(w, h) for figure in (fig, reference, *saved['plots/timelines_modalities.pdf'],
                                   *saved['plots/timelines.pdf'])
             for found_ in timeline_boxes(figure).values() for w, h, *_ in found_}
    assert max(w for w, _ in sizes) - min(w for w, _ in sizes) < 0.01
    assert max(h for _, h in sizes) - min(h for _, h in sizes) < 0.01
    found.clear()
    before = set(folders(project))
    assert summarize(project, '--no-data') == 0
    folder = new_folder(project, before)
    names, copies = plot_folders(folder)
    assert set(MODALITY_TIMELINE) <= set(copies) - set(names) and not (folder / 'data').exists()
    assert 'deidentified/timelines_modalities.pdf page 1' in dict(found) and not [
        name for name, _ in found if name.startswith('timelines')]


def test_a_session_of_no_visit_is_not_identified(project, tmp_path, converter, capsys):
    """0.12.0: a session with no subject ID or no label in the state belongs to no visit; pipeline_sessions.csv gives
    it the reason not_identified (0.10.1 left the reason empty)."""
    from mri_dicom_pipeline.state import State
    build_study(project, tmp_path, converter)
    state = State(project / 'Reports')
    state.checkpoint({'key': 'unnamed', 'session': {'status': 'ready'}})
    state.flush()
    capsys.readouterr()
    assert summarize(project, '--no-plots') == 0
    sessions = data_rows(only_folder(project))['pipeline_uploads.csv']
    assert [(r['subject_id'], r['upload'], r['described'], r['reason']) for r in sessions][-1] == \
        ('', '', 'false', 'not_identified')
    assert sum(r['reason'] == 'not_identified' for r in sessions) == 1


# ---- 0.16.0: what holds the master data back --------------------------------------------------------------------

ZQ = 'ZQ7731'  # a subject with no described visit, only a held ZIP


def problem_issues(project):
    """Issues as prepare writes them, with distinctive subjects, dates and paths: a date: note of 2 days on S001's
    2015 visit; a held ZIP of ZQ7731 whose DICOM date is 42 days from its name; S002's ZIP of 2017-11-01, 304 days
    after its listed date; a damaged S001 _2 copy on its described 2018 visit; an unnamed ZIP of S001's (no session,
    so not placed); S003's prepared session is not converted (build_study)."""
    from mri_dicom_pipeline import prepare
    from mri_dicom_pipeline.state import State
    uploads = project / 'DicomUploads'

    def hold(path, reason, sid, label, **flags):
        found = {'key': f'prepare:{path}', 'stage': 'prepare', 'subject': sid, 'session': label, 'reason': reason,
                 'path': str(path), **flags}
        if not flags:
            found['held_reason'] = reason
        return found

    issues = [{'key': 'date:S001/20150310', 'stage': 'prepare', 'subject': 'S001', 'session': '20150310',
               'reason': prepare.date_note(['20150312'], '20150310', 'S001'), 'path': ''},
              hold(uploads / 'HELD_FOR_REVIEW' / f'{ZQ}_batch' / f'{ZQ}_20190704.zip',
                   prepare.too_far_reason(['20190815'], 42, '20190704', ZQ, 2, {'20190704'}), ZQ, '20190704'),
              hold(uploads / 'HELD_FOR_REVIEW' / 'S002' / 'S002_20171101.zip',
                   prepare.unlisted_reason('S002', '20171101', ['20171101'], {'20170101'}, True), 'S002', '20171101'),
              hold(uploads / 'CORRUPTED_FILE' / 'S001' / 'S001_20180520_2.zip',
                   'Cut short or damaged ZIP (BadZipFile); get a fresh copy into Uploads, and delete this one once '
                   'the fresh copy is prepared', 'S001', '20180520_2', zip_damaged='BadZipFile'),
              hold(uploads / 'HELD_FOR_REVIEW' / 'S001' / 'export_6631.zip',
                   'StudyDate 20210202 is not listed for S001 in the reference CSV; the nearest listed date is '
                   '20180520 (989 days away); update the reference CSV or use --allow-unlisted-dates', 'S001', '')]
    state = State(project / 'Reports')
    state.checkpoint({'issues': issues})
    state.flush()
    return issues


def test_what_holds_the_master_data_back(project, tmp_path, converter, monkeypatch, capsys):
    """0.16.0, on build_study with problem_issues: pipeline_status (S003's session not converted yet; four ZIPs in
    HELD_FOR_REVIEW and CORRUPTED_FILE by category), date_gaps (the note and the 42-day hold on the left, S002's
    304 days on the right), the held, why line, and the problem timeline: S001 (row 1: its 2018 visit described and
    damaged), S002 (row 2: held), then S003 and ZQ7731, which have no described visit, other 1 and 2, by ID; the
    unnamed ZIP is not drawn. With criteria (T1, 2 visits 9 to 15 months apart) S002 could qualify once its held
    ZIP does: the Result block's once fixed line. Without matplotlib the tables and lines are the same. No subject,
    date or path of an issue reaches summary.txt, plots/deidentified/ or tables/; the IDs are in plots/'s copy only
    (0.17.0; data/'s until 0.16.1)."""
    build_study(project, tmp_path, converter)
    issues = problem_issues(project)
    found = text_artists(monkeypatch) if plots.available() else []
    capsys.readouterr()
    assert summarize(project, '--modalities', 'T1') == 0
    captured = capsys.readouterr()
    out = captured.out
    assert '  ZIPs waiting    1 held for review, 1 damaged, 1 duplicate to delete\n' \
           '  held, why       1 damaged or cut short, 1 DICOM date too far from the ZIP name, 1 not in the reference ' \
           'CSV,\n                  1 unnamed ZIP that could not be named\n' in out
    assert 'select outcomes' not in out and '\nResult\n' not in out
    folder = only_folder(project)
    status = table(folder, 'pipeline_status')
    assert [(r['panel'], r['cause'], r['acts'], r['folder'], r['count']) for r in status if r['count'] != '0'] == [
        ('uploads', 'not converted yet', 'the next run', '', '1'),
        ('zips', 'damaged or cut short', '', 'CORRUPTED_FILE', '1'),
        ('zips', 'DICOM date too far from the ZIP name', '', 'HELD_FOR_REVIEW', '1'),
        ('zips', 'not in the reference CSV', '', 'HELD_FOR_REVIEW', '1'),
        ('zips', 'unnamed ZIP that could not be named', '', 'HELD_FOR_REVIEW', '1')]
    assert len(status) == 55  # 15 causes (0.21.0: held by prepare, held by convert) and 10 x 4 ZIP cells
    gaps = table(folder, 'date_gaps')
    assert [(r['panel'], r['bin'], r['part'], r['count']) for r in gaps if r['count'] != '0'] == [
        ('left', '0-2 days', 'prepared', '1'), ('left', '1-12 months', 'held', '1'),
        ('right', '1-12 months', 'held', '1')]
    assert len(gaps) == 20
    if found:
        texts = {name: [t for t, _ in figure] for name, figure in found}
        page = texts['deidentified/timelines_problems.pdf page 1']
        assert [t for t in page if t.startswith(('row ', 'other ')) and t != 'other problem'] == [
            'row 1', 'row 2', 'other 1', 'other 2']
        right = r'\d+ (described|held|damaged|not converted|other)( · |$)'
        assert [t for t in page if re.match(right, t)] == ['3 described · 1 damaged', '1 described · 1 held',
                                                           '1 not converted', '1 held']
        joined = ' '.join(' '.join(page).split())
        assert '1 problem has no subject or date and is not drawn' in joined and 'could qualify' not in joined
        copy = texts['timelines_problems.pdf page 1']
        assert [t for t in copy if t in ('S001', 'S002', 'S003', ZQ)] == ['S001', 'S002', 'S003', ZQ]
        assert {'pipeline_status.png', 'date_gaps.png'} <= set(texts)
    # Nothing of an issue's outside data/ and plots/'s timelines: the console, the figures' text and every other file.
    needles = {ZQ, '20190704', '20190815', '20171101', '20180520_2', 'export_6631', '20210202', str(tmp_path),
               tmp_path.as_posix()} | {i['reason'] for i in issues}
    outside = {'console': captured.out + captured.err,
               'figures': '\n'.join(t for name, figure in found if not name.startswith('timelines') for t, _ in figure)}
    for p in folder.rglob('*'):
        parts = p.relative_to(folder).parts
        if p.is_file() and parts[0] != 'data' and not (parts[0] == 'plots' and parts[1].startswith('timelines')):
            outside[p.relative_to(folder).as_posix()] = searchable_bytes(p).decode('utf-8', 'replace')
    assert {name: sorted(n for n in needles if n in text) for name, text in outside.items()
            if any(n in text for n in needles)} == {}
    # With criteria: S002's visit of 2017-01-01 and its held ZIP of 2017-11-01 would make a chain (the problem
    # timeline's subtitle says the same: test_data_health.py).
    assert summarize(project, '--require', 'T1', '--min-sessions', 2, '--min-interval', '9m', '--max-interval', '15m',
                     '--no-plots', '--no-data') == 0
    out = capsys.readouterr().out
    assert '\n  once fixed      up to 1 more subject, if every problem session qualified\n' in out
    # Without matplotlib: the same tables and lines.
    monkeypatch.setitem(sys.modules, 'matplotlib', None)
    assert summarize(project, '--modalities', 'T1') == 0
    out = capsys.readouterr().out
    latest = folders(project)[-1]
    assert 'plots skipped: install mri-dicom-pipeline[plots]' in out and '  held, why       1 damaged' in out
    assert table(latest, 'pipeline_status') == status and table(latest, 'date_gaps') == gaps

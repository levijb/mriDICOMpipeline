"""The QC of a defaced export at its full size (0.27.0): flagged sessions with their full pages, contact sheets for
every other session, a decision per sheet and per flagged page, --qc-sheets for a run built by 0.26.0, the default
release names, and the key in a lab folder.

Defaced with test_export_deface.py's stand-in for FSL. The heads of the sheet tests are shapes: an ellipsoid with a
nose and a chin, defaced or not; the real-FSL tests draw a sheet of pydeface's own template. Every code, date and
value is made up.
"""
import csv
import json
import os
import re
import stat
import subprocess
import sys

import pytest

np = pytest.importorskip('numpy')
nib = pytest.importorskip('nibabel')
pytest.importorskip('matplotlib')

from mri_dicom_pipeline import export, fsutil  # noqa: E402
from mri_dicom_pipeline.export import deface, release, sheets  # noqa: E402
from test_export import write_key  # noqa: E402
from test_export_deface import (assert_no_identifiers, published, report_rows, reports, root,  # noqa: E402
                                standin)
from test_export_hardening import modes, posix  # noqa: E402
from test_export_release import OLD, approve, build, call, record, run_id  # noqa: E402
from test_selection import old_release  # noqa: E402

__all__ = ['published', 'root', 'standin']  # fixtures
RELEASE_0_26_0 = '9fb011e'  # main after round 34's merge


def qc_of(tmp_path, k=-1):
    return reports(tmp_path)[k] / 'qc'


def review(tmp_path, k=-1):
    return json.loads((qc_of(tmp_path, k) / 'review.json').read_text())


def flagged_session(tmp_path):
    """The one flagged session of the fixture: the visit with no structural scan, whose template registers on its own
    b0. Its label is drawn at random in public mode."""
    [row] = report_rows(qc_of(tmp_path) / 'flagged.csv')
    return row['session']


def decide(tmp_path, action, item, *extra):
    kind, value = item.split(' ', 1)
    by = ['--approved-by=A. Tester'] if action == 'approve' else []
    return call(tmp_path, f'--{action}', run_id(tmp_path), f'--{kind}', value, *by, *extra)


@pytest.fixture
def waiting(root, tmp_path, standin, capsys):
    """A public export with an older key, built and waiting with its sheets made. Returns the waiting folder."""
    standin()
    write_key(tmp_path / 'key.csv', OLD)
    assert build(tmp_path, root, '--key', tmp_path / 'key.csv', mode='public') == 0
    return tmp_path / '.awaiting_qc_out'


# ---- 1. flagged sessions -------------------------------------------------------------------------------------------

def tried(name, **cells):
    row = {'export': f'sub-001/ses-01/anat/sub-001_ses-01_{name}.nii.gz', 'method': 'rigid', 'outcome': 'defaced',
           'first_try': '', 'displacement_mm': '1.5', 'removed_percent': '8.1', 'no_face_in_view': 'false',
           'worst_shift_mm': '0', 'worst_removed_percent': '8.1'}
    return dict(row, **cells)


def session(*rows, left=(), scans=None):
    left = [{'export': f'sub-001/ses-01/anat/sub-001_ses-01_{name}.nii.gz', 'reason': reason} for name, reason in left]
    gone = {r['export'] for r in left}
    return {'tried': list(rows), 'left': left, 'scans': scans if scans is not None else [
        r['export'] for r in rows if r['export'] not in gone and r['outcome'] == 'defaced']}


@pytest.mark.parametrize('s, said', [
    (session(tried('T1w', method='template'), tried('FLAIR')), []),
    (session(tried('FLAIR', first_try='rigid: registration_implausible (21.3 mm)', method='template_per_scan')),
     ['FLAIR: needed another try (rigid: registration_implausible (21.3 mm))',
      'FLAIR: the template registered on the scan itself']),
    (session(tried('FLAIR', displacement_mm='15')), ['FLAIR: moved 15 mm, near the limit of 20 mm']),
    (session(tried('FLAIR', displacement_mm='14.9')), []),
    (session(tried('FLAIR', displacement_mm='17', method='template_per_scan', first_try='rigid: x')),
     ['FLAIR: needed another try (rigid: x)', 'FLAIR: the template registered on the scan itself']),
    (session(tried('dwi', worst_shift_mm='6')), ['dwi: a volume\'s head shifted 6 mm, near the limit of 8 mm']),
    (session(tried('dwi', worst_shift_mm='5.9')), []),
    (session(tried('FLAIR', removed_percent='26.25')), ['FLAIR: removes 26.25% of the head, near the limit of 35%']),
    (session(tried('dwi', worst_removed_percent='30')), ['dwi: removes 30% of the head, near the limit of 35%']),
    (session(tried('T1w', method='template', removed_percent='1.9')),
     ['T1w: removes only 1.9% of the head (the least is 1%)']),
    (session(tried('T1w', method='template', removed_percent='2'), tried('FLAIR', removed_percent='1')), []),
    (session(tried('FLAIR', no_face_in_view='true')), ['FLAIR: no face in view']),
    (session(tried('T1w', method='template'), tried('FLAIR', outcome='mask_removes_too_much'),
             left=[('FLAIR', 'mask_removes_too_much')]),
     ['FLAIR: left out (mask_removes_too_much)', 'every FLAIR left out']),
    (session(tried('T1w', method='template'), left=[('acq-swi_part-phase_T2starw', 'no_magnitude_partner')]),
     ['acq-swi_part-phase_T2starw: left out (no_magnitude_partner)', 'every T2starw left out']),
    # A projection is never defaced, and a withheld scan is the owner's own decision: neither is counted, but a
    # session that lost every scan of a kind is looked at.
    (session(tried('T1w', method='template'), left=[('rec-mip_angio', 'projection_not_defaceable')]), []),
    (session(tried('T1w', method='template'), tried('FLAIR'), left=[('ce-gadolinium_T1w', 'withheld_at_qc')]), []),
    (session(tried('T1w', method='template'), left=[('FLAIR', 'withheld_at_qc')], scans=[
        'sub-001/ses-01/anat/sub-001_ses-01_T1w.nii.gz']), ['every FLAIR left out']),
])
def test_the_flagged_rules(s, said):
    assert sheets.reasons(s, drawn=True, page_found=True) == said


def test_a_page_not_drawn_is_flagged_only_when_the_build_drew_pages():
    s = session(tried('T1w', method='template'))
    assert sheets.reasons(s, drawn=True, page_found=False) == ['its QC page was not drawn']
    assert sheets.reasons(s, drawn=False, page_found=False) == []


def test_the_thresholds_are_recorded(waiting, tmp_path):
    options = json.loads((reports(tmp_path)[0] / 'options.json').read_text())
    assert options['defacing']['flags'] == sheets.FLAGS == review(tmp_path)['flags']
    assert sheets.FLAGS['displacement_mm'] == 0.75 * deface.MAX_DISPLACEMENT_MM == 15
    assert (sheets.FLAGS['worst_shift_mm'], sheets.FLAGS['removed_percent']) == (6, 26.25)
    assert options['qc_review'] == {'sessions': 4, 'flagged': 1, 'pages_missing': 0, 'sheets': 1, 'on_sheets': 3,
                                    'scans': 17}
    assert 'qc_sheets' in options['seconds_by_phase']


def test_a_build_flags_and_copies_its_pages_by_export_label(waiting, tmp_path, capsys):
    console = capsys.readouterr().out
    qc, report = qc_of(tmp_path), reports(tmp_path)[0]
    flagged = report_rows(qc / 'flagged.csv')
    dwi_only = sheets.session_of(next(r for r in report_rows(report / 'defacing.csv')
                                      if r['method'] == 'template_per_scan')['export'])
    assert [(r['session'], r['page']) for r in flagged] == [(dwi_only, f'flagged/{dwi_only.replace("/", "_")}.png')]
    assert re.fullmatch(r'sub-00[12]/ses-0[12]', dwi_only)
    assert 'the template registered on the scan itself' in flagged[0]['reasons']
    page = qc / '7702_20180101.png'  # the visit's own page, named by its code and date
    assert (qc / flagged[0]['page']).read_bytes() == page.read_bytes()
    assert {r['session'] for r in report_rows(qc / 'sheets.csv')} | {dwi_only} == {
        sheets.session_of(r['export']) for r in report_rows(report / 'files.csv') if r['kind'] == 'data'}
    assert 'Flagged: 1 session, each with its full QC page in' in console
    assert 'Contact sheets: 1 sheet of 3 sessions (17 scans)' in console
    for text in ((qc / 'flagged.csv').read_text(), (qc / 'sheets.csv').read_text(), console.replace(str(tmp_path), '')):
        assert_no_identifiers(text)


# ---- 2. contact sheets ---------------------------------------------------------------------------------------------

def test_a_sheet_lists_every_scan_in_label_order_with_no_identifier(waiting, tmp_path, monkeypatch):
    qc = qc_of(tmp_path)
    listed = report_rows(qc / 'sheets.csv')
    assert [(r['sheet'], r['tile']) for r in listed] == [('1', '1'), ('1', '2'), ('1', '3')]
    assert [r['session'] for r in listed] == sorted(r['session'] for r in listed)
    manifest = report_rows(reports(tmp_path)[0] / 'manifest.csv')
    shown = {f"{r['session']}/{scan}" for r in listed for scan in r['scans'].split(';')}
    assert shown == {r['export'] for r in manifest if r['kind'] == 'data' and not r['export'].startswith(
        report_rows(qc / 'flagged.csv')[0]['session'] + '/')}
    assert sorted(p.name for p in (qc / 'sheets').iterdir()) == ['sheet_01.png']
    # The text drawn: the title, the note, the labels and the scans' names; no code, date or path.
    drawn = []
    original = sheets.draw_sheet
    monkeypatch.setattr(sheets, 'draw_sheet', lambda *a, **k: drawn.append(original(*a, **k)) or drawn[-1])
    assert call(tmp_path, '--qc-sheets', run_id(tmp_path)) == 0
    lines = [line for line, _ in drawn[0]['lines']]
    assert lines[0] == f'Contact sheet 1 of 1  ·  run {run_id(tmp_path)}'
    assert {r['session'] for r in listed} <= set(lines) and {'T1w', 'FLAIR', 'dwi', 'acq-dwi_dir-j_epi'} <= set(lines)
    for line in lines[1:]:
        assert_no_identifiers(line)
        assert str(tmp_path) not in line and ':\\' not in line and not re.search(r'(^|\s)/\w', line)
    assert drawn[0]['boxes'] and all(0 <= b[0] < b[2] and 0 <= b[1] < b[3] for b in drawn[0]['boxes'].values())


def test_sessions_beyond_a_sheet_go_on_the_next(waiting, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sheets, 'SHEET_SESSIONS', 2)
    assert call(tmp_path, '--qc-sheets', run_id(tmp_path)) == 0
    assert 'Contact sheets: 2 sheets of 3 sessions' in capsys.readouterr().out
    listed = report_rows(qc_of(tmp_path) / 'sheets.csv')
    assert [(r['sheet'], r['tile']) for r in listed] == [('1', '1'), ('1', '2'), ('2', '1')]
    assert sorted(p.name for p in (qc_of(tmp_path) / 'sheets').iterdir()) == ['sheet_01.png', 'sheet_02.png']
    assert [s['item'] for s in review(tmp_path)['sheets']] == ['sheet 1', 'sheet 2']


def grid(side, shape):
    affine = np.diag([side, side, side, 1.0])
    affine[:3, 3] = [-(n - 1) / 2 * side for n in shape]
    return affine


def head(face=True, defaced=False, shape=(64, 84, 76), side=2.5):
    """A head of shapes on a RAS grid: an ellipsoid with a brighter rim and, with face, a nose and a chin in front of
    its lower half. defaced: everything in front of y = 40 mm and below z = 0 mm set to 0, as a face mask would."""
    affine = grid(side, shape)
    ijk = np.indices(shape).reshape(3, -1)
    x, y, z = (affine[:3, :3] @ ijk + affine[:3, 3:]).reshape(3, *shape)
    inside = (x / 70) ** 2 + (y / 90) ** 2 + (z / 85) ** 2 <= 1
    rim = inside & ((x / 64) ** 2 + (y / 84) ** 2 + (z / 79) ** 2 > 1)
    data = 400.0 * inside + 500.0 * rim
    if face:
        nose = (np.abs(x) < 10) & (y >= 86) & (y < 102) & (z > -30) & (z < 0)
        chin = (np.abs(x) < 22) & (y >= 72) & (y < 92) & (z > -78) & (z < -50)
        data += 900.0 * (nose | chin)
    if defaced:
        data[(y >= 40) & (z < 0)] = 0
    return data.astype(np.int16), affine


def save(data, affine, path):
    img = nib.Nifti1Image(data, affine)
    img.set_sform(affine, code=1)
    img.set_qform(affine, code=1)
    nib.save(img, str(path))
    return path


def face_brightness(png, box):
    """The mean of the side view's front-lower part (the face), 0 to 1, read back from a drawn sheet."""
    import matplotlib.image
    pixels = matplotlib.image.imread(str(png))[..., :3].mean(axis=2)
    left, top, right, bottom = box
    width, height = right - left, bottom - top
    return float(pixels[top + int(0.55 * height):bottom, left + int(0.75 * width):right].mean())


def test_an_undefaced_head_shows_a_face_on_its_tile(tmp_path):
    """The proof: two sessions, one defaced and one not. The undefaced tile's side view shows the face's profile
    bright where the defaced one is black, read back from the PNG."""
    scans = {'defaced': save(*head(defaced=True), tmp_path / 'defaced.nii.gz'),
             'undefaced': save(*head(), tmp_path / 'undefaced.nii.gz')}
    tiles = [(f'sub-00{k + 1}/ses-01', [('T1w', *sheets.views(path))]) for k, path in enumerate(scans.values())]
    drawn = sheets.draw_sheet(tmp_path / 'sheet.png', 'Contact sheet 1 of 1', tiles)
    defaced, undefaced = (face_brightness(tmp_path / 'sheet.png', drawn['boxes'][(k, 0, 1)]) for k in (0, 1))
    assert defaced < 0.02 and undefaced > 0.3, (defaced, undefaced)
    # The mid-sagittal slice shows it too, as the nose and chin lie on the midline here.
    defaced, undefaced = (face_brightness(tmp_path / 'sheet.png', drawn['boxes'][(k, 0, 0)]) for k in (0, 1))
    assert defaced < 0.02 and undefaced > 0.2, (defaced, undefaced)


def nose(image):
    """The nose's place in a view of head(): y from 86 to 102 mm of -105 to 105 across, z from -30 to 0 mm of 95 to
    -95 down."""
    rows, cols = image.shape
    return image[int(0.52 * rows):int(0.64 * rows), int(0.92 * cols):int(0.97 * cols)]


def test_the_side_view_finds_a_face_off_the_midline(tmp_path):
    """A head 30 mm to the left of the grid's middle: the mid-sagittal slice misses the nose, the side view does not."""
    data, affine = head()
    moved = np.zeros_like(data)
    moved[:-12] = data[12:]
    sagittal, side = sheets.views(save(moved, affine, tmp_path / 'moved.nii.gz'))
    still_sagittal, still_side = sheets.views(save(data, affine, tmp_path / 'still.nii.gz'))
    assert np.allclose(side, still_side)
    assert nose(side).mean() > 0.6 and nose(still_sagittal).mean() > 0.6
    assert nose(sagittal).mean() < 0.05


def test_the_views_do_not_depend_on_the_voxel_order(tmp_path):
    """The same head stored LPS with its axes swapped gives the same views: the front is always on the right and the
    top of the head up."""
    data, affine = head()
    ras = sheets.views(save(data, affine, tmp_path / 'ras.nii.gz'))
    flipped = np.ascontiguousarray(data[::-1, ::-1].transpose(1, 0, 2))
    lps = np.zeros((4, 4))  # voxel axis 0 runs front to back, 1 left to right... from the right, 2 up
    lps[0, 1], lps[1, 0], lps[2, 2], lps[3, 3] = -2.5, -2.5, 2.5, 1
    lps[:3, 3] = [affine[0, 3] + (data.shape[0] - 1) * 2.5, affine[1, 3] + (data.shape[1] - 1) * 2.5, affine[2, 3]]
    other = sheets.views(save(flipped, lps, tmp_path / 'lps.nii.gz'))
    for a, b in zip(ras, other):
        assert a.shape == b.shape and np.allclose(a, b, atol=1e-6)


def test_qc_sheets_refuses_a_waiting_file_that_changed(waiting, tmp_path, capsys):
    path = next(waiting.rglob('*_FLAIR.nii.gz'))
    raw = bytearray(path.read_bytes())
    raw[-20] ^= 1
    path.write_bytes(bytes(raw))
    before = {p.name: p.read_bytes() for p in (qc_of(tmp_path) / 'sheets').iterdir()}
    assert call(tmp_path, '--qc-sheets', run_id(tmp_path)) == 2
    assert 'is not what the final check passed' in capsys.readouterr().err
    assert {p.name: p.read_bytes() for p in (qc_of(tmp_path) / 'sheets').iterdir()} == before
    assert not list(qc_of(tmp_path).glob('.building*'))


# ---- 3. the decisions ----------------------------------------------------------------------------------------------

def items(tmp_path):
    return [entry['item'] for entry in review(tmp_path)['sheets'] + review(tmp_path)['pages']]


def test_every_item_approved_releases_and_the_record_lists_each_decision(waiting, tmp_path, capsys):
    assert items(tmp_path) == ['sheet 1', f'page {flagged_session(tmp_path)}']
    capsys.readouterr()
    assert call(tmp_path, '--approve', run_id(tmp_path), '--approved-by=A. Tester') == 2
    err = capsys.readouterr().err
    assert '1 contact sheet (1) and 1 flagged page wait for a decision: nothing was released' in err
    assert not (tmp_path / 'out').exists()
    for item in items(tmp_path):
        assert decide(tmp_path, 'approve', item) == 0
    out = capsys.readouterr().out
    assert 'Recorded: sheet 1 approved.' in out and 'Recorded: the flagged page approved.' in out
    assert flagged_session(tmp_path) not in out
    assert '1 contact sheet: 1 approved, 0 rejected, 0 waiting; 1 flagged page: 1 approved' in out
    assert call(tmp_path, '--qc-status', run_id(tmp_path)) == 0
    assert 'Every sheet and flagged page is approved: release it with' in capsys.readouterr().out
    assert call(tmp_path, '--approve', run_id(tmp_path), '--approved-by=A. Tester') == 0
    assert (tmp_path / 'out').is_dir() and not waiting.exists()
    approval = record(tmp_path, name='approval.json')
    assert (approval['contact_sheets'], approval['flagged_pages']) == (1, 1)
    assert [(d['item'], d['decision'], d['who']) for d in approval['decisions']] == [
        (item, 'approved', 'A. Tester') for item in items(tmp_path)]
    rows = report_rows(qc_of(tmp_path) / 'decisions.csv')
    assert [r['sha256'] for r in rows] == [entry['sha256'] for entry in
                                           review(tmp_path)['sheets'] + review(tmp_path)['pages']]
    assert all(r['when'] for r in rows)
    assert call(tmp_path, '--qc-status', run_id(tmp_path)) == 0 and '(approved)' in capsys.readouterr().out
    assert decide(tmp_path, 'approve', 'sheet 1') == 2 and 'is already approved' in capsys.readouterr().err


def test_one_rejection_blocks_the_release_for_good(waiting, tmp_path, capsys):
    sheet, page = items(tmp_path)
    assert decide(tmp_path, 'reject', page, '--reason=an ear at the edge', '--rejected-by=B. Tester') == 0
    assert 'A rejection blocks this release for good' in capsys.readouterr().out
    assert decide(tmp_path, 'approve', sheet) == 0
    assert decide(tmp_path, 'approve', page) == 2
    assert 'the flagged page was rejected, and a rejection is final for the run' in capsys.readouterr().err
    assert call(tmp_path, '--approve', run_id(tmp_path), '--approved-by=A. Tester') == 2
    assert 'has a rejected sheet or page, and a rejection is final' in capsys.readouterr().err
    assert call(tmp_path, '--qc-status', run_id(tmp_path)) == 0
    status = capsys.readouterr().out
    assert '1 contact sheet: 1 approved, 0 rejected, 0 waiting; 1 flagged page: 0 approved, 1 rejected' in status
    assert 'A rejection blocks this release for good' in status and flagged_session(tmp_path) not in status
    rows = report_rows(qc_of(tmp_path) / 'decisions.csv')
    assert [(r['decision'], r['who'], r['reason']) for r in rows] == [
        ('rejected', 'B. Tester', 'an ear at the edge'), ('approved', 'A. Tester', '')]
    # Sheets made again keep the rejection: it is final for the run.
    assert call(tmp_path, '--qc-sheets', run_id(tmp_path)) == 0
    assert call(tmp_path, '--approve', run_id(tmp_path), '--approved-by=A. Tester') == 2
    assert 'a rejection is final' in capsys.readouterr().err and waiting.is_dir()
    assert call(tmp_path, '--discard', run_id(tmp_path)) == 0 and not waiting.exists()


def test_a_sheet_that_changed_needs_a_new_decision(waiting, tmp_path, capsys, monkeypatch):
    for item in items(tmp_path):
        assert decide(tmp_path, 'approve', item) == 0
    sheet = qc_of(tmp_path) / 'sheets' / 'sheet_01.png'
    good = sheet.read_bytes()
    sheet.write_bytes(good + b'\0')
    capsys.readouterr()
    assert call(tmp_path, '--qc-status', run_id(tmp_path)) == 0
    assert '1 contact sheet: 0 approved, 0 rejected, 1 waiting' in capsys.readouterr().out
    assert call(tmp_path, '--approve', run_id(tmp_path), '--approved-by=A. Tester') == 2
    assert '1 contact sheet (1) waits for a decision (1 changed since its last one)' in capsys.readouterr().err
    assert decide(tmp_path, 'approve', 'sheet 1') == 2
    assert 'sheet 1 is not the one --qc-sheets made' in capsys.readouterr().err
    # Made again, the same sheet has the same bytes, and its decision holds; a sheet that differs needs a new one.
    assert call(tmp_path, '--qc-sheets', run_id(tmp_path)) == 0 and sheet.read_bytes() == good
    monkeypatch.setattr(sheets, 'SHEET_SESSIONS', 2)
    assert call(tmp_path, '--qc-sheets', run_id(tmp_path)) == 0
    capsys.readouterr()
    assert call(tmp_path, '--approve', run_id(tmp_path), '--approved-by=A. Tester') == 2
    assert '2 contact sheets (1, 2) wait for a decision (1 changed since its last one)' in capsys.readouterr().err
    assert approve(tmp_path) == 0


def test_a_decision_names_an_item_of_the_run(waiting, tmp_path, capsys):
    assert decide(tmp_path, 'approve', 'sheet 2') == 2
    assert 'has no contact sheet 2' in capsys.readouterr().err
    assert decide(tmp_path, 'approve', 'page sub-999/ses-01') == 2
    err = capsys.readouterr().err
    assert '--page names no flagged session of run' in err and 'sub-999' not in err
    assert decide(tmp_path, 'approve', f'page {flagged_session(tmp_path).replace("/", "_")}') == 0  # either
    assert not (tmp_path / 'out').exists()


def test_the_release_checks_that_the_sheets_cover_it(waiting, tmp_path, capsys):
    for item in items(tmp_path):
        assert decide(tmp_path, 'approve', item) == 0
    listed = qc_of(tmp_path) / 'sheets.csv'
    rows = report_rows(listed)
    with listed.open('w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows[1:])
    capsys.readouterr()
    assert call(tmp_path, '--approve', run_id(tmp_path), '--approved-by=A. Tester') == 2
    assert 'qc/sheets.csv or qc/flagged.csv is not what --qc-sheets made' in capsys.readouterr().err
    data = json.loads((qc_of(tmp_path) / 'review.json').read_text())
    data['sheets_csv_sha256'] = fsutil.sha256(listed)
    fsutil.atomic_json(qc_of(tmp_path) / 'review.json', data)
    assert call(tmp_path, '--approve', run_id(tmp_path), '--approved-by=A. Tester') == 2
    assert 'of the waiting release are on no contact sheet and in no flagged session' in capsys.readouterr().err
    assert not (tmp_path / 'out').exists()


@pytest.fixture
def old_waiting(root, tmp_path):
    """A public export built and waiting by 0.26.0's own code (git archive of main at round 34's merge), defaced by
    a stand-in like test_export_deface.py's, in a process of its own."""
    env = old_release(tmp_path, RELEASE_0_26_0, '0.26.0')
    script = tmp_path / 'build_0260.py'
    script.write_text(STANDIN_0260, encoding='utf-8')
    write_key(tmp_path / 'key.csv', OLD)
    # 0.26.0 reads a root of exporter revision 2 at most, and select writes 3 since 0.32.0 (test_burned_in_text.py):
    # the root's marker says 2 while 0.26.0 builds, as the select of its time wrote it.
    marker = root / '.bids_export.json'
    current = marker.read_bytes()
    marker.write_text(json.dumps(dict(json.loads(current), exporter_revision=2)), encoding='utf-8')
    result = subprocess.run([sys.executable, str(script), '--project-root', str(tmp_path), '--mode', 'public',
                             '--bids-root', str(root), '--output', str(tmp_path / 'out'), '--name', 'Test export',
                             '--key', str(tmp_path / 'key.csv')], env=env, cwd=tmp_path, capture_output=True,
                            text=True, timeout=600)
    marker.write_bytes(current)
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    assert 'Look at every page in' in result.stdout  # 0.26.0's console
    return tmp_path / '.awaiting_qc_out'


STANDIN_0260 = '''import sys
from pathlib import Path
import nibabel as nib
import numpy as np
from mri_dicom_pipeline import runner
from mri_dicom_pipeline.export import deface


def block(image, out):
    img = nib.load(str(image))
    ijk = np.indices(img.shape[:3]).reshape(3, -1)
    world = img.affine[:3, :3] @ ijk + img.affine[:3, 3:4]
    keep = ~((world[1] >= 40.0) & (world[2] < 0.0))
    nib.save(nib.Nifti1Image(keep.reshape(img.shape[:3]).astype(np.uint8), img.affine), str(out))
    return Path(out)


class Tools:
    def template_mask(self, image, work):
        (Path(work) / 'template.mat').write_text('1 0 0 0\\n0 1 0 0\\n0 0 1 0\\n0 0 0 1\\n')
        return {'mask': block(image, Path(work) / 'template_mask.nii.gz'), 'matrix': Path(work) / 'template.mat'}

    def rigid_mask(self, reference, registered, image, work):
        return block(image, Path(work) / 'rigid_mask.nii.gz'), np.eye(4)

    def versions(self):
        return {'pydeface': '2.1.0', 'template_sha256': 'a' * 64, 'facemask_sha256': 'b' * 64, 'fsl': '6.0.7.18',
                'flirt': 'FLIRT version 6.0'}


deface.missing = lambda: None
deface.tools = lambda stop, work: Tools()
sys.exit(runner.main('export', sys.argv[1:]))
'''


def test_qc_sheets_makes_the_sheets_of_a_run_built_by_0_26_0(old_waiting, tmp_path, capsys):
    report = reports(tmp_path)[0]
    assert record(tmp_path)['package_version'] == '0.26.0' and not (report / 'qc' / 'review.json').exists()
    old = {p.relative_to(report).as_posix(): p.read_bytes() for p in report.rglob('*') if p.is_file()}
    waiting_before = {p.relative_to(old_waiting).as_posix(): p.read_bytes() for p in old_waiting.rglob('*')
                      if p.is_file()}
    assert call(tmp_path, '--approve', run_id(tmp_path), '--approved-by=A. Tester') == 2
    assert 'has no contact sheets yet' in capsys.readouterr().err
    assert call(tmp_path, '--qc-sheets', run_id(tmp_path)) == 0
    console = capsys.readouterr().out
    assert 'Contact sheets: 1 sheet of 3 sessions (17 scans)' in console and 'Flagged: 1 session' in console
    # Only the report's qc/ folder was written to (and the run's lock made); nothing of the report or the waiting
    # release changed.
    new = {p.relative_to(report).as_posix(): p.read_bytes() for p in report.rglob('*') if p.is_file()}
    assert {k: v for k, v in new.items() if k in old} == old
    assert all(k.startswith('qc/') for k in set(new) - set(old) - {'.release.lock'})
    assert {p.relative_to(old_waiting).as_posix(): p.read_bytes() for p in old_waiting.rglob('*')
            if p.is_file()} == waiting_before
    assert approve(tmp_path) == 0
    assert (tmp_path / 'key.csv').read_text().startswith(OLD) and (tmp_path / 'out').is_dir()
    assert len(record(tmp_path, name='approval.json')['decisions']) == 2


# ---- 4. default release names --------------------------------------------------------------------------------------

def test_the_modalities_in_the_packages_order():
    def plan(*roles):
        return {'visits': [{'files': [{'data': {'role': r}} for r in roles]}]}
    assert export.modalities(plan('FLAIR', 'T1', 'T1', '')) == 'T1 and FLAIR'
    assert export.modalities(plan('SWI', 'DWI', 'FLAIR', 'T1')) == 'T1, FLAIR, DWI and SWI'
    assert export.modalities(plan('T1')) == 'T1' and export.modalities(plan('')) == 'scans'


def name_of(folder):
    return json.loads((folder / 'dataset_description.json').read_text())['Name']


def plain(tmp_path, root, output, *extra):
    return call(tmp_path, '--mode', 'dua', '--bids-root', root, '--output', tmp_path / output, *extra)


def test_the_default_names_count_the_releases_of_each_mode(root, tmp_path, standin, capsys):
    standin()
    capsys.readouterr()
    assert plain(tmp_path, root, 'one') == 0
    console = capsys.readouterr().out
    first = name_of(tmp_path / 'one')
    # The package's modalities in its order; a role it does not list (the phase images' here) after them.
    assert first == 'MRI T1, T1_POST, FLAIR, DWI, SWI, SWI_MINIP, QSM, MRA and SWI_PHASE, collaborator release 1'
    assert f'Name: {first} (the default; --name gives another)' in console
    options = json.loads((reports(tmp_path)[0] / 'options.json').read_text())
    assert options['name'] == first and options['options']['name'] is None
    assert f'Name: {first} (the default)' in (reports(tmp_path)[0] / 'export.log').read_text()
    assert plain(tmp_path, root, 'two') == 0 and name_of(tmp_path / 'two') == first.replace('release 1', 'release 2')
    capsys.readouterr()
    assert plain(tmp_path, root, 'three', '--name', 'Our scans') == 0 and name_of(tmp_path / 'three') == 'Our scans'
    assert 'Name:' not in capsys.readouterr().out  # a name given is never printed
    log = (reports(tmp_path)[-1] / 'export.log').read_text()
    assert 'Name: Our scans (--name)' in log
    # Public mode counts its own; a waiting or discarded release is no release, an approved one is.
    write_key(tmp_path / 'key.csv', OLD)
    public = ['--mode', 'public', '--bids-root', root, '--key', tmp_path / 'key.csv']
    assert call(tmp_path, *public, '--output', tmp_path / 'p1') == 0
    assert 'public release 1 (the default' in capsys.readouterr().out
    assert call(tmp_path, '--discard', run_id(tmp_path)) == 0
    assert call(tmp_path, *public, '--output', tmp_path / 'p1') == 0
    assert approve(tmp_path) == 0 and name_of(tmp_path / 'p1').endswith(', public release 1')
    assert call(tmp_path, *public, '--output', tmp_path / 'p2', '--dry-run') == 0
    assert ', public release 2 (the default' in capsys.readouterr().out
    assert plain(tmp_path, root, 'four') == 0 and name_of(tmp_path / 'four').endswith('collaborator release 4')


@pytest.mark.parametrize('name, check', [('Release of 7701', 'study_code'), ('Scans to 2016-04-15', 'date'),
                                         ('Kept in /home/someone/scans', 'absolute_path')])
def test_a_name_with_an_identifier_is_a_leak(root, tmp_path, standin, capsys, name, check):
    standin()
    write_key(tmp_path / 'key.csv', OLD)
    assert call(tmp_path, '--mode', 'public', '--bids-root', root, '--output', tmp_path / 'out', '--key',
                tmp_path / 'key.csv', f'--name={name}') == 1
    assert 'Leak check: 1 file holds' in capsys.readouterr().out
    assert [(r['file'], r['check']) for r in report_rows(reports(tmp_path)[0] / 'leaks.csv')] == [
        ('dataset_description.json', check)]
    assert not (tmp_path / '.awaiting_qc_out').exists() and (tmp_path / 'key.csv').read_text() == OLD


def test_a_default_name_is_read_by_the_leak_check_too(root, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(export, 'default_name', lambda cfg, plan: 'MRI of 7702, collaborator release 1')
    assert plain(tmp_path, root, 'out', '--renumber', '--key', tmp_path / 'key.csv') == 1
    assert [(r['file'], r['check']) for r in report_rows(reports(tmp_path)[0] / 'leaks.csv')] == [
        ('dataset_description.json', 'study_code')]
    assert not (tmp_path / 'out').exists() and not (tmp_path / 'key.csv').exists()


# ---- 5. the key in a lab folder (POSIX) ------------------------------------------------------------------------------

@posix
def test_a_new_key_its_lock_and_its_marker_are_readable_by_the_folders_group(waiting, tmp_path):
    key = tmp_path / 'key.csv'
    marker, lock = release.marker_path(key), release.key_lock_path(key)
    for path in (marker, lock):
        assert stat.S_IMODE(path.stat().st_mode) == 0o640 and path.stat().st_gid == tmp_path.stat().st_gid
    assert approve(tmp_path) == 0
    assert stat.S_IMODE(key.stat().st_mode) == 0o640 and key.stat().st_gid == tmp_path.stat().st_gid
    # Everything else stays owner-only: the report with its pages, sheets and decisions.
    assert modes(tmp_path / 'Reports/export') == ({0o700}, {0o600})


@posix
def test_a_key_others_can_read_is_refused_and_its_group_may_read_it(root, tmp_path, capsys):
    key = tmp_path / 'keys' / 'key.csv'
    key.parent.mkdir()
    write_key(key, OLD)
    args = ['--mode', 'dua', '--renumber', '--bids-root', root, '--key', key, '--dry-run', '--output', tmp_path / 'o']
    key.chmod(0o644)
    assert call(tmp_path, *args) == 2
    assert f'can be read by users outside its group: run chmod 640 {key}' in capsys.readouterr().err
    key.chmod(0o640)
    key.parent.chmod(0o750)
    assert call(tmp_path, *args) == 0
    assert 'Warning' not in capsys.readouterr().out


@posix
def test_a_key_folder_others_can_read_is_warned_about(root, tmp_path, capsys):
    key = tmp_path / 'keys' / 'key.csv'
    key.parent.mkdir()
    key.parent.chmod(0o755)
    assert call(tmp_path, '--mode', 'dua', '--renumber', '--bids-root', root, '--key', key, '--output',
                tmp_path / 'out') == 0
    warning = f"Warning: the --key file's folder can be read by users outside its group"
    assert warning in capsys.readouterr().out
    assert warning in (reports(tmp_path)[0] / 'export.log').read_text()
    assert stat.S_IMODE(key.stat().st_mode) == 0o640


@posix
def test_a_key_that_cannot_take_its_folders_group_stays_owner_only(root, tmp_path, capsys, monkeypatch):
    key = tmp_path / 'key.csv'

    def chown(path, uid, gid):  # as for a folder whose group the user is not in
        raise PermissionError(1, 'Operation not permitted')
    monkeypatch.setattr(os, 'chown', chown)
    assert call(tmp_path, '--mode', 'dua', '--renumber', '--bids-root', root, '--key', key, '--output',
                tmp_path / 'out') == 0
    assert release.NOT_SHARED in capsys.readouterr().out
    assert stat.S_IMODE(key.stat().st_mode) == 0o600


def test_share_with_group_does_nothing_without_modes(tmp_path, monkeypatch):
    monkeypatch.setattr(fsutil, 'MODES', False)
    path = tmp_path / 'x'
    path.write_text('x')
    assert fsutil.share_with_group(path, tmp_path) is True
    assert not fsutil.world_can_read(path) and not fsutil.outside_group(path)


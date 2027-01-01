"""The recorded QC approval of a defaced export (0.25.0, findings F22, F24 and F35): a build waits beside its output
folder, --approve checks it against its manifest, puts it in place, writes the key and records who approved, and
--discard removes it. Defaced with test_export_deface.py's stand-in for FSL. Every code, date and value is made up."""
import json
from pathlib import Path
import shutil
import sys

import pytest

pytest.importorskip('numpy')
pytest.importorskip('nibabel')

from mri_dicom_pipeline import export, fsutil, runner  # noqa: E402
from mri_dicom_pipeline.export import labels, release  # noqa: E402
from test_export import write_key  # noqa: E402
from test_export_deface import published, report_rows, reports, root, standin  # noqa: E402
from test_export_hardening import ids, modes, posix  # noqa: E402
from test_selection import tree  # noqa: E402

__all__ = ['published', 'root', 'standin']  # fixtures
OLD = 'study_code,export_label\n7702,sub-001\n'


def call(tmp_path, *args):
    return runner.main('export', ['--project-root', str(tmp_path), *map(str, args)])


def build(tmp_path, root, *extra, output='out', mode='dua'):
    return call(tmp_path, '--mode', mode, '--bids-root', root, '--output', tmp_path / output, '--name', 'Test export',
                *(['--deface'] if mode == 'dua' else []), *extra)


def run_id(tmp_path, k=-1):
    return json.loads((reports(tmp_path)[k] / 'options.json').read_text())['run_id']


def record(tmp_path, k=-1, name='release.json'):
    return json.loads((reports(tmp_path)[k] / name).read_text())


@pytest.fixture
def waiting(root, tmp_path, standin, capsys):
    """A public export with an older key, built and waiting. Returns the waiting folder."""
    standin()
    write_key(tmp_path / 'key.csv', OLD)
    assert build(tmp_path, root, '--key', tmp_path / 'key.csv', mode='public') == 0
    return tmp_path / '.awaiting_qc_out'


def approve(tmp_path, *extra, by='A. Tester'):
    """The release; first, while the run waits, every contact sheet and flagged page approved (0.27.0,
    test_export_qc_sheets.py)."""
    report = reports(tmp_path)[-1]
    if record(tmp_path)['state'] == 'awaiting_qc' and (report / 'qc' / 'review.json').is_file():
        review = json.loads((report / 'qc' / 'review.json').read_text())
        for entry in review['sheets'] + review['pages']:
            kind, item = entry['item'].split(' ', 1)
            assert call(tmp_path, '--approve', run_id(tmp_path), f'--{kind}', item, f'--approved-by={by}') == 0
    return call(tmp_path, '--approve', run_id(tmp_path), f'--approved-by={by}', *extra)


def test_a_defaced_export_waits_and_is_released_by_its_approval(waiting, tmp_path, capsys):
    console = capsys.readouterr().out
    run, key, report = run_id(tmp_path), tmp_path / 'key.csv', reports(tmp_path)[0]
    assert waiting.is_dir() and not (tmp_path / 'out').exists() and key.read_text() == OLD
    assert record(tmp_path, name='options.json')['outcome'] == record(tmp_path)['state'] == 'awaiting_qc'
    assert f'Awaiting QC approval, not released: {waiting}' in console and str(report / 'qc') in console
    assert f'--approve {run} --approved-by NAME' in console and f'--discard {run}' in console
    assert 'the key would gain 1 row once approved' in console and 'Written:' not in console
    built = {f: (waiting / f).read_bytes() for f in tree(waiting)}
    assert [r['export'] for r in report_rows(report / 'manifest.csv')] == sorted(built)
    assert approve(tmp_path) == 0
    out = tmp_path / 'out'
    assert {f: (out / f).read_bytes() for f in tree(out)} == built and not waiting.exists()
    assert key.read_text() == OLD + '7701,sub-002\n'
    approval = record(tmp_path, name='approval.json')
    assert (approval['run_id'], approval['approved_by'], approval['qc_pages_drawn']) == (run, 'A. Tester', True)
    assert approval['manifest_sha256'] == fsutil.sha256(report / 'manifest.csv') and approval['approved']
    assert record(tmp_path)['state'] == 'approved'
    assert not (report / release.PENDING_KEY).exists() and not release.marker_path(key).exists()
    console = capsys.readouterr().out
    assert f'Released: {out}' in console and '7701' not in console.replace(str(tmp_path), '')
    assert approve(tmp_path) == 2 and 'is already approved' in capsys.readouterr().err
    assert call(tmp_path, '--discard', run) == 2 and out.is_dir()


def test_a_discarded_release_is_gone_and_its_key_rows_are_never_written(waiting, tmp_path, root, capsys):
    key = tmp_path / 'key.csv'
    assert call(tmp_path, '--discard', run_id(tmp_path)) == 0
    assert not waiting.exists() and not (tmp_path / 'out').exists() and key.read_text() == OLD
    assert record(tmp_path)['state'] == 'discarded' and not (reports(tmp_path)[0] / release.PENDING_KEY).exists()
    assert approve(tmp_path) == 2 and 'is already discarded' in capsys.readouterr().err
    assert build(tmp_path, root, '--key', key, mode='public') == 0  # the key is free again


def edit(folder):
    (folder / 'README').write_text('changed')


def same_size_edit(folder):
    path = next(folder.rglob('*_T1w.nii.gz'))
    raw = bytearray(path.read_bytes())
    raw[-20] ^= 1
    path.write_bytes(bytes(raw))


@pytest.mark.parametrize('change, said', [
    (edit, '1 changed'), (same_size_edit, '1 changed'), (lambda f: (f / 'notes.txt').write_text('x'), '1 added'),
    (lambda f: (f / 'sub-7701').mkdir(), '1 added'), (lambda f: next(f.rglob('*_FLAIR.nii.gz')).unlink(), '1 removed')])
def test_an_approval_refuses_a_waiting_folder_that_changed(waiting, tmp_path, capsys, change, said):
    change(waiting)
    assert approve(tmp_path) == 2
    err = capsys.readouterr().err
    assert 'is not what the final check passed' in err and said in err
    assert not (tmp_path / 'out').exists() and (tmp_path / 'key.csv').read_text() == OLD
    assert record(tmp_path)['state'] == 'awaiting_qc' and not (reports(tmp_path)[0] / 'approval.json').exists()
    assert call(tmp_path, '--discard', run_id(tmp_path)) == 0


def test_an_approval_refuses_a_changed_manifest_or_key(waiting, tmp_path, capsys):
    manifest, key = reports(tmp_path)[0] / 'manifest.csv', tmp_path / 'key.csv'
    good = manifest.read_bytes()
    manifest.write_bytes(good + b'notes.txt,table,1,x\r\n')
    assert approve(tmp_path) == 2 and 'manifest.csv is not the one' in capsys.readouterr().err
    manifest.write_bytes(good)
    write_key(key, OLD + '7799,sub-002\n')
    assert approve(tmp_path) == 2 and 'the --key file has changed since the export' in capsys.readouterr().err
    assert waiting.is_dir() and not (tmp_path / 'out').exists()
    write_key(key, OLD)
    assert approve(tmp_path) == 0


def test_one_waiting_release_per_key(waiting, tmp_path, root, capsys):
    """Another root, report folder or output makes no difference: the marker is beside the key."""
    key = tmp_path / 'key.csv'
    for extra in (['--output', tmp_path / 'other'], ['--output', tmp_path / 'other', '--dry-run'],
                  ['--output', tmp_path / 'other', '--report-root', tmp_path / 'OtherReports']):
        assert call(tmp_path, '--mode', 'dua', '--renumber', '--bids-root', root, '--name', 'x', '--key', key,
                    *extra) == 2
        err = capsys.readouterr().err
        assert f'run {run_id(tmp_path, 0)} built a release from this --key file' in err and '--discard' in err
    assert len(reports(tmp_path)) == 1 and not (tmp_path / 'other').exists()
    assert build(tmp_path, root, '--key', tmp_path / 'key2.csv', mode='public') == 2  # the same output folder
    assert 'waits for its QC approval' in capsys.readouterr().err
    assert approve(tmp_path) == 0
    assert build(tmp_path, root, '--key', key, output='next', mode='public') == 0


def test_a_failed_key_takes_an_approved_release_back(waiting, tmp_path, monkeypatch):
    def fails(path, data):
        raise OSError(28, 'No space left on device')
    with monkeypatch.context() as m:
        m.setattr(labels, 'write_key', fails)
        assert approve(tmp_path) == 2
    assert waiting.is_dir() and not (tmp_path / 'out').exists() and (tmp_path / 'key.csv').read_text() == OLD
    assert record(tmp_path)['state'] == 'awaiting_qc'
    assert approve(tmp_path) == 0


@pytest.mark.parametrize('key_written', [False, True])
def test_an_interrupted_approval_is_finished_by_running_it_again(waiting, tmp_path, capsys, key_written):
    """Killed after the rename, or after the key: --discard refuses, and --approve finishes."""
    waiting.rename(tmp_path / 'out')
    if key_written:
        labels.write_key(tmp_path / 'key.csv', (reports(tmp_path)[0] / release.PENDING_KEY).read_bytes())
    assert call(tmp_path, '--discard', run_id(tmp_path)) == 2
    assert 'run --approve again' in capsys.readouterr().err
    assert approve(tmp_path) == 0
    assert (tmp_path / 'key.csv').read_text() == OLD + '7701,sub-002\n' and record(tmp_path)['state'] == 'approved'


def test_the_runbooks_way_out_of_an_export_killed_after_it_recorded_its_release(root, tmp_path, standin, monkeypatch,
                                                                                capsys):
    """An export killed outright between its record of the release and the rename leaves its two unfinished folders and
    the key's marker. A discard frees the key while the report folder is there (0.33.4: the runbook says so); once the
    folder is deleted no command does, and the marker has to go by hand."""
    standin()
    key, kept = tmp_path / 'key.csv', tmp_path / 'kept'
    write_key(key, OLD)
    original = release.record_waiting

    def recorded(report, *args):
        """What a kill leaves is copied away here, before the clean-up of an ordinary interruption."""
        original(report, *args)
        shutil.copytree(report, kept / 'report')
        shutil.copytree(tmp_path / '.building_out', kept / 'copy')
        shutil.copy(release.marker_path(key), kept / 'marker')
        kept.joinpath('name').write_text(report.name)
        raise KeyboardInterrupt
    with monkeypatch.context() as patch:
        patch.setattr(release, 'record_waiting', recorded)
        try:
            build(tmp_path, root, '--key', key, mode='public')
        except KeyboardInterrupt:
            pass
    left = tmp_path / 'Reports/export' / kept.joinpath('name').read_text()
    assert left.name.startswith('.building_') and not release.marker_path(key).exists()

    def killed():
        shutil.rmtree(left, ignore_errors=True)
        shutil.copytree(kept / 'report', left)
        shutil.copytree(kept / 'copy', tmp_path / '.building_out')
        shutil.copy(kept / 'marker', release.marker_path(key))
        return json.loads((left / 'release.json').read_text())['run_id']

    def delete_both():
        shutil.rmtree(left)
        shutil.rmtree(tmp_path / '.building_out')
    # The runbook: the discard first, then the two folders.
    assert call(tmp_path, '--discard', killed()) == 0
    delete_both()
    assert not release.marker_path(key).exists() and key.read_text() == OLD
    assert build(tmp_path, root, '--key', key, mode='public') == 0
    assert call(tmp_path, '--discard', run_id(tmp_path)) == 0
    # The folders first: the key stays locked, and the discard finds no run.
    run = killed()
    delete_both()
    capsys.readouterr()
    assert build(tmp_path, root, '--key', key, mode='public') == 2 and call(tmp_path, '--discard', run) == 2
    assert 'waits for its QC approval' in (err := capsys.readouterr().err) and f'no run {run} with a release' in err
    release.marker_path(key).unlink()
    assert build(tmp_path, root, '--key', key, mode='public') == 0


def test_a_rename_that_fails_leaves_no_waiting_release(root, tmp_path, standin, monkeypatch):
    standin()
    key = tmp_path / 'key.csv'
    original = release.record_waiting

    def record_waiting(*args):
        original(*args)
        (tmp_path / '.awaiting_qc_out').mkdir()
        (tmp_path / '.awaiting_qc_out' / 'theirs.txt').write_text('x')
    monkeypatch.setattr(release, 'record_waiting', record_waiting)
    assert build(tmp_path, root, '--key', key, mode='public') == 2
    assert not key.exists() and not release.marker_path(key).exists() and not list(tmp_path.glob('.building_*'))
    assert not {'release.json', release.PENDING_KEY} & {p.name for p in reports(tmp_path)[0].iterdir()}


def test_approval_without_qc_pages_is_recorded_as_such(root, tmp_path, standin, monkeypatch, capsys):
    """0.25.0 released a build that drew no QC page on its approval alone. Since 0.27.0 its contact sheets must be
    made (--qc-sheets, where matplotlib is) and approved first; a flagged session's page is then drawn from the
    release, and the approval still records that the build drew no page."""
    standin()
    with monkeypatch.context() as m:
        m.setitem(sys.modules, 'matplotlib', None)
        assert build(tmp_path, root) == 0
        console = capsys.readouterr().out
        assert 'Contact sheets: not drawn (the contact sheets need matplotlib' in console
        assert f'--qc-sheets {run_id(tmp_path)}' in console
        assert call(tmp_path, '--approve', run_id(tmp_path), '--approved-by=A. Tester') == 2
        assert 'has no contact sheets yet' in capsys.readouterr().err and not (tmp_path / 'out').exists()
        assert call(tmp_path, '--qc-sheets', run_id(tmp_path)) == 2
        assert 'the contact sheets need matplotlib' in capsys.readouterr().err
    assert call(tmp_path, '--qc-sheets', run_id(tmp_path)) == 0
    qc = reports(tmp_path)[0] / 'qc'
    assert [p.name for p in (qc / 'flagged').iterdir()] == ['sub-7702_ses-02.png']  # drawn from the release
    assert approve(tmp_path) == 0
    approval = record(tmp_path, name='approval.json')
    assert approval['qc_pages_drawn'] is False and approval['qc'] == {'pages': 0, 'failed': 0, 'drawn': False}
    assert (approval['contact_sheets'], approval['flagged_pages'], len(approval['decisions'])) == (1, 1, 2)
    assert 'No QC page was drawn by the build' in capsys.readouterr().out and (tmp_path / 'out').is_dir()


def test_withheld_scans_are_the_same_subjects_after_the_labels_are_drawn_again(root, tmp_path, standin, capsys):
    """A discarded run writes no key, so the next build draws new labels. The names belong to the run they came from:
    without it, sub-001 could be the other subject, and the rejected scan would be released."""
    standin()
    key = tmp_path / 'key.csv'
    assert build(tmp_path, root, '--key', key, mode='public') == 0
    first = run_id(tmp_path)
    names = {r['source']: r['export'] for r in report_rows(reports(tmp_path)[0] / 'files.csv') if r['kind'] == 'data'}
    rejected = 'sub-7702/ses-20160415/dwi/sub-7702_ses-20160415_dwi.nii.gz'
    withheld = tmp_path / 'withheld.csv'
    withheld.write_text(f'export_name,why\n{names[rejected]},an ear\n')
    assert call(tmp_path, '--discard', first) == 0
    assert build(tmp_path, root, '--key', key, '--withhold', withheld, mode='public') == 2
    assert '--withhold and --withhold-run go together' in capsys.readouterr().err
    orders = set()
    for _ in range(12):  # the labels are random: until both orders were seen
        assert build(tmp_path, root, '--key', key, '--withhold', withheld, '--withhold-run', first, mode='public') == 0
        report = reports(tmp_path)[-1]
        omitted = {r['source']: r['reason'] for r in report_rows(report / 'omitted.csv')}
        assert omitted[rejected] == 'withheld_at_qc'
        assert [r for r in omitted.values()].count('withheld_at_qc') == 1
        fmap = 'sub-7702/ses-20160415/fmap/sub-7702_ses-20160415_acq-dwi_dir-j_epi.nii.gz'
        assert omitted[fmap] == 'target_not_exported'  # what goes with it
        assert rejected not in {r['source'] for r in report_rows(report / 'files.csv')}
        orders.add((report / release.PENDING_KEY).read_text())
        assert call(tmp_path, '--discard', run_id(tmp_path)) == 0
        if len(orders) == 2:
            break
    assert len(orders) == 2
    withheld.write_text(f'export_name\n{names[rejected]}x\n')
    capsys.readouterr()
    assert build(tmp_path, root, '--key', key, '--withhold', withheld, '--withhold-run', first, mode='public') == 2
    assert '1 name of the --withhold file is not a scan' in capsys.readouterr().err


@pytest.mark.parametrize('args, message', [
    (['--approve', 'x'], '--approve and --approved-by go together'),
    (['--approved-by', 'x'], '--approved-by needs --approve'),
    (['--approve', 'x', '--discard', 'x', '--approved-by', 'y'], 'give one of --approve, --reject, --discard,'),
    (['--approve', 'x', '--approved-by', ' '], '--approved-by: 1 to 100 printable characters'),
    (['--approve', 'x', '--approved-by', 'y', '--mode', 'dua'], '--approve takes no --mode'),
    (['--discard', 'x', '--dry-run'], '--discard takes no --dry-run'),
    (['--discard', 'x'], 'no run x with a release under'),
    (['--mode', 'dua'], 'export needs --bids-root, --output'),  # --name is optional since 0.27.0
    # 0.27.0: the decisions on one sheet or page, --qc-sheets and --qc-status.
    (['--sheet', '1'], '--sheet needs --approve or --reject'),
    (['--reason', 'x', '--page', 'sub-001/ses-01'], '--page, --reason need --approve or --reject'),
    (['--reject', 'x', '--sheet', '1'], '--reject needs --sheet or --page, and --reason'),
    (['--reject', 'x', '--reason', 'an ear'], '--reject needs --sheet or --page, and --reason'),
    (['--reject', 'x', '--sheet', '1', '--reason', 'y', '--approved-by', 'z'], '--approve and --approved-by go'),
    (['--approve', 'x', '--approved-by', 'y', '--reason', 'z'], '--approve takes no --reason'),
    (['--approve', 'x', '--approved-by', 'y', '--sheet', '1', '--page', 'sub-1/ses-1'], 'give --sheet or --page'),
    (['--approve', 'x', '--approved-by', 'y', '--sheet', '0'], "--sheet: a sheet's number, 1 or more"),
    (['--approve', 'x', '--approved-by', 'y', '--page', '7701_20160415'], "--page: a flagged session's export"),
    (['--reject', 'x', '--sheet', '1', '--reason', ' '], '--reason: 1 to 300 printable characters'),
    (['--qc-sheets', 'x', '--approved-by', 'y'], '--approve and --approved-by go together'),
    (['--qc-status', 'x', '--workers', '2'], '--qc-status takes no --workers'),
    (['--discard', 'x', '--sheet', '1'], '--discard takes no --sheet'),
    (['--qc-sheets', 'x', '--workers', '2'], 'no run x with a release under'),
    (['--qc-status', 'x'], 'no run x with a release under')])
def test_approval_option_refusals(tmp_path, capsys, args, message):
    assert call(tmp_path, *args) == 2
    assert message in capsys.readouterr().err and not (tmp_path / 'Reports').exists()


@posix
def test_the_waiting_release_and_its_report_are_owner_only(waiting, tmp_path):
    assert modes(waiting) == modes(tmp_path / 'Reports/export') == ({0o700}, {0o600})
    assert approve(tmp_path) == 0
    folders, files = modes(tmp_path / 'out')
    assert len(folders) == len(files) == 1 and folders != {0o700}
    assert modes(tmp_path / 'Reports/export') == ({0o700}, {0o600})
    assert modes(tmp_path / 'key.csv')[0] == set() and (tmp_path / 'key.csv').stat().st_mode & 0o777 == 0o640


def test_an_export_without_defacing_needs_no_approval(root, tmp_path, capsys):
    key = tmp_path / 'key.csv'
    assert call(tmp_path, '--mode', 'dua', '--renumber', '--key', key, '--bids-root', root, '--output',
                tmp_path / 'out', '--name', 'x', '--subjects', ids(tmp_path, '7701')) == 0
    assert (tmp_path / 'out').is_dir() and key.exists() and not (reports(tmp_path)[0] / 'release.json').exists()
    assert record(tmp_path, name='options.json')['outcome'] == 'ok' and not export.release.marker_path(key).exists()
    assert not (reports(tmp_path)[0] / release.PENDING_KEY).exists() and Path(tmp_path / 'out' / 'README').exists()

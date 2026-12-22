"""Four ways a release could say too much, or go wrong, found by the code review of 0.29.0 (0.29.1).

An age over 89 worked out from a measure's test days; a scan rejected at QC that comes back under a new name; a
discard that drops the pending key of a release already in place; and numeric study codes that match the export's own
fixed text. Defaced with test_export_deface.py's stand-in for FSL. Every code, date and value is made up.
"""
import csv
import hashlib
import json
import shutil

import pytest

pytest.importorskip('numpy')
pytest.importorskip('nibabel')

from mri_dicom_pipeline.export import leaks, release, tables  # noqa: E402
from test_export import DEMOGRAPHICS, report_rows, reports, run_export, table, write_key  # noqa: E402
from test_export_deface import published, root, standin  # noqa: E402
from test_export_hardening import one_subject_root  # noqa: E402
from test_export_release import OLD, approve, build, call, run_id  # noqa: E402

__all__ = ['published', 'root', 'standin']  # fixtures
VISIT = 'sub-7702/ses-20160415'


# ---- ages at test dates --------------------------------------------------------------------------------------------

def days(*pairs):
    """[(day number, value)] of tests on these days."""
    return [(day, value) for day, value in pairs]


def test_a_subject_who_reaches_90_at_a_test_has_every_age_written_as_90():
    """88.4 at the only session, and a test 1,460 days later: with the exact age, days_since_first_visit would give an
    age of 92 at the test."""
    birth, day = 700_000, 700_000 + round(88.45 * 365.25)
    people = {'A': {'sex': 'F', 'birth': birth, 'age': None}, 'B': {'sex': 'M', 'birth': birth, 'age': None}}
    visits = [{'code': c, 'session': 's', 'day': day} for c in 'AB']
    tests = {'A': days((day + 1460, '45')), 'B': days((day + 200, '45'))}  # B is 88.9 at the test
    text, counts = tables.ages(people, visits, True, tests)
    assert text == {('A', 's'): '90', ('B', 's'): '88.4'} and counts['capped'] == 1
    text, counts = tables.ages(people, visits, False, tests)  # a limited data set gives real ages
    assert text == {('A', 's'): '88.4', ('B', 's'): '88.4'} and counts['capped'] == 0
    text, _ = tables.ages({'A': {'sex': 'F', 'birth': None, 'age': (88, day)}}, visits[:1], True, tests)
    assert text == {('A', 's'): '90'}  # from a recorded age too


# ---- numeric study codes and the export's own text -----------------------------------------------------------------

def test_a_numeric_code_that_the_readme_holds_does_not_block_the_export(tmp_path, monkeypatch, capsys):
    """The README divides by 365.25: a study code 365 or 25 is no leak there."""
    source_root = one_subject_root(tmp_path, monkeypatch, '365')
    people = tmp_path / 'people.csv'
    people.write_text('subject_id,sex,birth_date\n365,F,1980-06-01\n')
    options = ['--renumber', '--key', tmp_path / 'key.csv', '--demographics', people, '--sex-column', 'sex',
               '--birth-date-column', 'birth_date']
    assert run_export(tmp_path, source_root, *options) == 0, capsys.readouterr().out
    assert '365.25' in (tmp_path / 'out/README').read_text()
    # The dataset's name comes from the user: a code in it is found.
    assert run_export(tmp_path, source_root, *options, output=tmp_path / 'named', name='Subject 365') == 1
    assert 'hold a study code' in capsys.readouterr().out.replace('holds', 'hold')
    assert not (tmp_path / 'named').exists()


def test_a_numeric_code_in_the_studys_own_text_is_still_found(tmp_path):
    """Only the text the export writes itself is exempt, and only its plain numbers."""
    facts = leaks.facts('dua', ['365', 'S001', '1'], ['01'], [], [], [])
    sidecar = 'sub-002/ses-01/anat/sub-002_ses-01_run-1_T1w.json'
    for rel, text, found in (
            ('README', 'divided by 365.25', 0), ('README', 'subject S001', 1),
            ('participants.json', json.dumps({'a': '365 or older'}), 0),
            ('participants.json', json.dumps({'a': 'S001'}), 1),
            (sidecar, json.dumps({'SeriesDescription': 'subject 365'}), 1),
            (sidecar, json.dumps({'IntendedFor': 'bids::sub-002/ses-01/dwi/sub-002_ses-01_run-1_dwi.nii.gz'}), 0)):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        hits = sum(n for file, check, n in leaks.check(tmp_path, {rel}, facts, {'README', 'participants.json'})
                   if check == 'study_code' and file == rel)
        assert hits == found, (rel, text)
        path.unlink()


# ---- a defaced release ---------------------------------------------------------------------------------------------

def rename_scan(root, visit, old, new):
    """Rename one scan of a published visit, as select does when a second scan makes the name gain run-1."""
    folder = root / visit
    prefix = visit.replace('/', '_')
    pairs = [(f'anat/{prefix}_{old}{ext}', f'anat/{prefix}_{new}{ext}') for ext in ('.nii.gz', '.json')]
    for a, b in pairs:
        (folder / a).rename(folder / b)
    text = {a: b for a, b in pairs}
    manifest = json.loads((folder / '.selection.json').read_text())
    for f in manifest['files']:
        f['path'] = text.get(f['path'], f['path'])
    raw = json.dumps(manifest).encode()
    (folder / '.selection.json').write_bytes(raw)
    inventory = json.loads((folder / '.inventory.json').read_text())
    for f in inventory['files']:
        f['name'] = text.get(f['name'], f['name'])
        if f['name'] == '.selection.json':
            f.update(size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
    (folder / '.inventory.json').write_text(json.dumps(inventory))
    receipt = json.loads((folder / '.pipeline_complete.json').read_text())
    receipt['selection_sha256'] = hashlib.sha256(raw).hexdigest()
    (folder / '.pipeline_complete.json').write_text(json.dumps(receipt))
    return manifest


VISIT = 'sub-7702/ses-20160415'


def rejected_then_renamed(root, tmp_path):
    """A build, its T1w rejected and the run discarded; then select renames that scan: (the run, the withhold file)."""
    assert build(tmp_path, root, '--key', tmp_path / 'key.csv', mode='public') == 0
    run = run_id(tmp_path)
    [name] = [r['export'] for r in report_rows(reports(tmp_path)[0] / 'files.csv')
              if r['source'] == f'{VISIT}/anat/sub-7702_ses-20160415_T1w.nii.gz']
    withheld = tmp_path / 'withheld.csv'
    withheld.write_text(f'export_name\n{name}\n')
    assert call(tmp_path, '--discard', run) == 0
    rename_scan(root, VISIT, 'T1w', 'run-1_T1w')
    return run, withheld


def test_a_rejected_scan_that_select_renamed_stays_out(root, tmp_path, standin, capsys):
    standin()
    run, withheld = rejected_then_renamed(root, tmp_path)
    assert build(tmp_path, root, '--key', tmp_path / 'key.csv', '--withhold', withheld, '--withhold-run', run,
                         mode='public') == 0, capsys.readouterr().err
    report = reports(tmp_path)[-1]
    renamed = f'{VISIT}/anat/sub-7702_ses-20160415_run-1_T1w.nii.gz'
    assert {r['source']: r['reason'] for r in report_rows(report / 'omitted.csv')}.get(renamed) == 'withheld_at_qc'
    assert renamed not in {r['source'] for r in report_rows(report / 'files.csv')}


def test_an_older_runs_withheld_scan_that_is_not_found_refuses_the_export(root, tmp_path, standin, monkeypatch, capsys):
    """A run before 0.29.1 did not record its scans' contents, so a renamed scan can't be told from one that is gone."""
    standin()
    run, withheld = rejected_then_renamed(root, tmp_path)
    path = reports(tmp_path)[0] / 'files.csv'
    kept = [{k: v for k, v in r.items() if k != 'source_sha256'} for r in report_rows(path)]
    with path.open('w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=list(kept[0]))
        writer.writeheader()
        writer.writerows(kept)
    capsys.readouterr()
    assert build(tmp_path, root, '--key', tmp_path / 'key.csv', '--withhold', withheld, '--withhold-run', run,
                         mode='public') == 2
    err = capsys.readouterr().err
    assert '1 scan of the --withhold file' in err and '7702' not in err.replace(str(tmp_path), '')


def test_a_discard_after_the_release_is_in_place_keeps_the_pending_key(root, tmp_path, standin, monkeypatch, capsys):
    """An approval killed between the rename and the key, then a stray file in the output folder: the key's new rows
    are only in key_pending.csv, so the discard must not drop them."""
    standin()
    key = tmp_path / 'key.csv'
    write_key(key, OLD)
    assert build(tmp_path, root, '--key', key, mode='public') == 0

    def killed(*args):
        raise KeyboardInterrupt
    with monkeypatch.context() as patch:
        patch.setattr(release, 'write_key_last', killed)
        with pytest.raises(KeyboardInterrupt):
            approve(tmp_path)
    out, pending = tmp_path / 'out', reports(tmp_path)[0] / release.PENDING_KEY
    assert out.is_dir() and pending.exists() and key.read_text() == OLD
    (out / '.DS_Store').write_bytes(b'x')
    run = run_id(tmp_path)
    capsys.readouterr()
    assert call(tmp_path, '--discard', run) == 2
    err = capsys.readouterr().err
    assert 'already in place' in err and pending.exists() and out.is_dir()
    assert approve(tmp_path) == 2
    err = capsys.readouterr().err
    assert 'discard the run' not in err and '1 added' in err  # it says what to do instead
    (out / '.DS_Store').unlink()
    assert approve(tmp_path) == 0 and key.read_text() == OLD + '7701,sub-002\n'


def test_a_discard_works_once_the_released_folder_is_deleted_or_is_another_release(root, tmp_path, standin, capsys):
    standin()
    key = tmp_path / 'key.csv'
    assert build(tmp_path, root, '--key', key, mode='public') == 0
    shutil.rmtree(tmp_path / '.awaiting_qc_out')
    (tmp_path / 'out').mkdir()
    (tmp_path / 'out/notes.txt').write_text('something else')
    assert call(tmp_path, '--discard', run_id(tmp_path)) == 0
    assert (tmp_path / 'out/notes.txt').exists() and not key.exists()


def test_the_public_files_say_how_the_90_rule_counts_test_days(root, tmp_path, standin, capsys):
    standin()
    people, scores = tmp_path / 'people.csv', tmp_path / 'scores.csv'
    people.write_text(DEMOGRAPHICS.replace('1980-01-15', '1928-06-01'))  # 7702 is 89.6 at the last session
    scores.write_text('subject_id,date,score\n7702,2019-01-01,45\n')
    assert build(tmp_path, root, '--key', tmp_path / 'key.csv', '--demographics', people, '--sex-column',
                         'sex', '--birth-date-column', 'birth_date', '--measure', scores, '--measure-column', 'score',
                         '--measure-name', 'SDMT', mode='public') == 0, capsys.readouterr().err
    waiting = tmp_path / '.awaiting_qc_out'
    ages = sorted({row['age'] for row in table(path)} for path in waiting.glob('sub-*/*_sessions.tsv'))
    assert {'90'} in ages and {'88.7', '89.8'} in ages  # 7702 is 90 at the test only; 7701 is never 90
    assert 'or at a test' in (waiting / 'README').read_text()
    described = json.loads(next(waiting.glob('sub-*/*_sessions.json')).read_text())['age']['Description']
    assert 'or at a test' in described

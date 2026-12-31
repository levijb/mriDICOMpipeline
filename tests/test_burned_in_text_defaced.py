"""Burned-in text and defacing (0.32.0): a picture never reaches a defaced export either.

Defacing blanks the face region of a scan and nothing else, so a screenshot that went through it would still show its
text. Until 0.32.0 a picture on a grid of its own, registered rigidly to the visit's reference, passed as a scan with
no face in view and was released with the others. The exams are those of test_burned_in_text.py, with head-sized
voxels, and FSL is replaced by test_export_deface.py's stand-in (a rigid registration is the identity), so what real
flirt makes of a one-slice picture is not tested here. Every code and date is made up.
"""
import json

import pytest

pytest.importorskip('numpy')
pytest.importorskip('nibabel')

from pydicom.uid import MRImageStorage, generate_uid  # noqa: E402

from support import fake_converter_script  # noqa: E402
from test_burned_in_text import (COLOUR, DAY, LONG_AGO, SINCE, as_prepared_before,  # noqa: E402
                                 as_reported_before_0_29_1, mr_images, new_project, picture, published_at,
                                 realdata_tool, scans, unmarked)
from test_export_deface import report_rows, reports, run_export, standin  # noqa: E402, F401
from test_selection import SWI, convert_sessions, select  # noqa: E402

PICTURES = ('_ADC.nii.gz', '_swi.nii.gz')  # how the exported pictures' names end; no scan here has such a name


def build(tmp_path, monkeypatch, before):
    """7841: a T1, a DWI and a secondary capture named ADC. 7842: a T1, an MR image object named ADC that only
    BurnedInAnnotation marks, a screen save named SWI, and a secondary capture named as a TOF MRA projection.
    before: prepared, converted and published as the releases before 0.32.0 did, which marked nothing."""
    for name in ('FAKE_CONVERTER_DIMS', 'FAKE_CONVERTER_SCANNER', 'FAKE_CONVERTER_PATTERN'):
        monkeypatch.setenv(name, '1')
    monkeypatch.setenv('FAKE_CONVERTER_GEOMETRY', '20')
    built = {}
    study, frame = generate_uid(), generate_uid()
    built['7841'] = scans(tmp_path, study, frame, dwi=True) + picture(tmp_path, study, 90, 'ADC')
    study, frame = generate_uid(), generate_uid()
    built['7842'] = (scans(tmp_path, study, frame)
                     + picture(tmp_path, study, 90, 'ADC', sop_class=MRImageStorage, size=18,
                               image_type=('DERIVED', 'PRIMARY', 'ADC'), BurnedInAnnotation='YES')
                     + picture(tmp_path, study, 91, 'SWI', size=20)
                     + picture(tmp_path, study, 92, 'TOF MRA', size=22, image_type=('DERIVED', 'SECONDARY', 'MIP')))
    project = new_project(tmp_path, built)
    with unmarked() if before else pytest.MonkeyPatch.context():
        convert_sessions(project, tmp_path, fake_converter_script(tmp_path / 'fake_converter.py'),
                         {f'{code}_{DAY}.zip': objects for code, objects in built.items()})
        assert select(project, tmp_path, '--bids', '--publish') == 0
    return project


def exported(tmp_path):
    return sorted(p.name.split('_', 2)[2] for p in (tmp_path / 'out').rglob('*.nii.gz'))


def pictures(tmp_path):
    return sorted(p.name.split('_', 2)[2] for p in (tmp_path / 'out').rglob('*.nii.gz') if p.name.endswith(PICTURES))


@pytest.mark.parametrize('mode', ['dua', 'public'])
def test_a_defaced_export_made_before_held_pictures_and_the_check_finds_them(tmp_path, monkeypatch, capsys, standin,
                                                                             mode):
    """Before 0.32.0: the three pictures on a grid of their own went through defacing with nothing removed, counted
    as scans with no face in view, and were released; the projection was left out as every projection is. The
    read-only check of past exports finds them in the defaced export's report."""
    project = build(tmp_path, monkeypatch, before=True)
    standin()
    with unmarked():
        capsys.readouterr()
        extra = ['--deface'] if mode == 'dua' else ['--key', tmp_path / 'key.csv']
        assert run_export(tmp_path, project / 'BIDS', *extra, mode=mode) == 0
    console = capsys.readouterr().out
    assert 'Defaced: 6 scans (ADC 2, T1w 2, dwi 1, swi 1); 3 had no face in view' in console
    assert 'Left out: 1 scan (projection_not_defaceable 1)' in console
    assert pictures(tmp_path) == ['ADC.nii.gz', 'acq-swiUnlinked_swi.nii.gz', 'acq-unlinked_ADC.nii.gz']
    report = reports(tmp_path)[0]
    passed = [r for r in report_rows(report / 'defacing.csv') if r['export'].endswith(PICTURES)]
    assert [(r['method'], r['outcome'], r['removed_percent'], r['no_face_in_view']) for r in passed] == [
        ('rigid', 'defaced', '0', 'true')] * 3
    # Each of the two sessions waited for a person's approval of its full QC page, flagged for this.
    assert sorted(r['reasons'] for r in report_rows(report / 'qc/flagged.csv')) == [
        'ADC: no face in view', 'acq-swiUnlinked_swi: no face in view; acq-unlinked_ADC: no face in view']

    for code in ('7841', '7842'):
        as_prepared_before(project, code)
    tool, private = realdata_tool('burned_in_check'), tmp_path / 'private'
    arguments = ['--project-root', str(project), '--private', str(private), '--report', str(report)]
    assert tool.main(arguments) == 3
    out = capsys.readouterr().out
    assert f'{report.name} (approved): 6 image files, 2 from a marked volume, 4 not checked' in out
    assert tool.main([*arguments, '--read-headers']) == 3
    assert 'Exported files that came from a marked volume: 3' in capsys.readouterr().out
    found = report_rows(private / 'burned_in_exported.csv')
    assert {(r['release'], r['defaced']) for r in found} == {('approved', 'true')}
    assert sorted(r['reasons'] for r in found) == ['burned_in_annotation', 'secondary_capture;screen_save',
                                                   'secondary_capture;screen_save']
    assert all(r['export'].endswith(PICTURES) for r in found)

    # The same report as 0.18.0 to 0.29.0 wrote it, without source hashes (0.33.2). As long as the BIDS root is the one
    # that was exported, it says which scan each file was made from.
    as_reported_before_0_29_1(report)
    for code in ('7841', '7842'):
        published_at(project, code, LONG_AGO)
    capsys.readouterr()
    assert tool.main([*arguments, '--read-headers']) == 3
    assert f'{report.name} (approved): 6 image files, 3 from a marked volume, 0 not checked' in capsys.readouterr().out
    again = report_rows(private / 'burned_in_exported.csv')
    assert [(r['export'], r['matched_by']) for r in again] == [(r['export'], 'bids_root') for r in found]
    # Published again since: nothing was removed from the pictures, so their own hashes still find them. A scan whose
    # face was removed can't be told from a picture by a hash: it is listed as not checked, and never passed over.
    for code in ('7841', '7842'):
        published_at(project, code, SINCE)
    assert tool.main([*arguments, '--read-headers']) == 3
    out = capsys.readouterr().out
    assert f'{report.name} (approved): 6 image files, 3 from a marked volume, ' in out and 'NOT COMPLETE' in out
    again = report_rows(private / 'burned_in_exported.csv')
    assert [r['export'] for r in again] == [r['export'] for r in found]
    assert {r['matched_by'] for r in again} == {'copy_hash'}
    left = report_rows(private / 'burned_in_unchecked.csv')
    assert left and {r['why'] for r in left} == {'not_traced;visit_has_marked_scan'}
    assert not any(r['export'].endswith(PICTURES) for r in left)


@pytest.mark.parametrize('mode', ['dua', 'public'])
def test_a_defaced_export_holds_no_picture(tmp_path, monkeypatch, capsys, standin, mode):
    """0.32.0: the BIDS root holds none of the four pictures, so none is defaced, counted or released, and the check
    of past exports finds nothing in the report."""
    project = build(tmp_path, monkeypatch, before=False)
    standin()
    capsys.readouterr()
    extra = ['--deface'] if mode == 'dua' else ['--key', tmp_path / 'key.csv']
    assert run_export(tmp_path, project / 'BIDS', *extra, mode=mode) == 0
    console = capsys.readouterr().out
    assert 'Not exported: 4 scans that may hold burned-in text' in console
    assert 'Defaced: 3 scans (T1w 2, dwi 1)' in console and 'no face in view' not in console
    assert exported(tmp_path) == ['T1w.nii.gz', 'T1w.nii.gz', 'dwi.nii.gz'] and pictures(tmp_path) == []
    report = reports(tmp_path)[0]
    assert len(report_rows(report / 'burned_in.csv')) == 4
    tool = realdata_tool('burned_in_check')
    assert tool.main(['--project-root', str(project), '--private', str(tmp_path / 'private'),
                      '--report', str(report)]) == 0
    assert f'{report.name} (approved): 3 image files, 0 from a marked volume' in capsys.readouterr().out


def test_a_defaced_export_lists_the_images_to_look_at(tmp_path, monkeypatch, capsys, standin):
    """0.33.3: an image with one sign of a capture is defaced and exported, and text outside the face stays in it. It is
    listed before the export waits for its approval. One that defacing leaves out is not in the copy, so not listed."""
    for name in ('FAKE_CONVERTER_DIMS', 'FAKE_CONVERTER_SCANNER', 'FAKE_CONVERTER_PATTERN'):
        monkeypatch.setenv(name, '1')
    monkeypatch.setenv('FAKE_CONVERTER_GEOMETRY', '20')
    study, frame = generate_uid(), generate_uid()
    map_fields = dict(SWI, **COLOUR)
    project = new_project(tmp_path, ['7843'])
    convert_sessions(project, tmp_path, fake_converter_script(tmp_path / 'fake_converter.py'), {
        f'7843_{DAY}.zip': scans(tmp_path, study, frame, dwi=True)
        + mr_images(tmp_path, study, frame, 90, 'ADC', dict(map_fields, ImageType=['DERIVED', 'SECONDARY', 'OTHER']))
        + mr_images(tmp_path, study, frame, 91, 'TOF MRA',
                    dict(map_fields, ImageType=['DERIVED', 'SECONDARY', 'MIP']))})
    assert select(project, tmp_path, '--bids', '--publish') in (0, 2)
    standin()
    capsys.readouterr()
    assert run_export(tmp_path, project / 'BIDS', '--deface') == 0
    console = capsys.readouterr().out
    assert ('Look at before sharing: 1 exported scan has a sign of a screenshot or another capture in its header'
            ) in console
    assert console.index('Look at before sharing') < console.index('Awaiting QC approval')
    report = reports(tmp_path)[0]
    assert [r['reason'] for r in report_rows(report / 'omitted.csv')] == ['projection_not_defaceable']
    (row,) = report_rows(report / 'burned_in.csv')
    assert (row['outcome'], row['reasons']) == ('look_at', 'display_pixels')
    assert row['export'] in {r['export'] for r in report_rows(report / 'files.csv')}


def test_a_listed_image_that_defacing_fails_on_is_not_listed(tmp_path, monkeypatch, capsys, standin):
    """The list names what is in the copy. Which images defacing drops is only known at its end: one with a sign of a
    capture that no registration fits is in omitted.csv, and its row leaves burned_in.csv, the console's count and
    options.json."""
    for name in ('FAKE_CONVERTER_DIMS', 'FAKE_CONVERTER_SCANNER', 'FAKE_CONVERTER_PATTERN'):
        monkeypatch.setenv(name, '1')
    monkeypatch.setenv('FAKE_CONVERTER_GEOMETRY', '20,9:24,90:22,91:26')
    study, frame = generate_uid(), generate_uid()
    fields = dict(SWI, ImageType=['DERIVED', 'SECONDARY', 'OTHER'])
    project = new_project(tmp_path, ['7844'])
    convert_sessions(project, tmp_path, fake_converter_script(tmp_path / 'fake_converter.py'), {
        f'7844_{DAY}.zip': scans(tmp_path, study, frame, dwi=True)
        + mr_images(tmp_path, study, frame, 90, 'ADC', dict(fields, **COLOUR))
        + mr_images(tmp_path, study, frame, 91, 'SWI', dict(fields, ConversionType='WSD'))})
    assert select(project, tmp_path, '--bids', '--publish') in (0, 2)
    assert run_export(tmp_path, project / 'BIDS', '--dry-run') == 0
    assert 'Look at before sharing: 2 exported scans have a sign' in capsys.readouterr().out
    standin({('template', '_swi'): 'tool', ('rigid', '_swi'): 'tool'})
    assert run_export(tmp_path, project / 'BIDS', '--deface') == 0
    assert 'Look at before sharing: 1 exported scan has a sign' in capsys.readouterr().out
    report = reports(tmp_path)[0]
    (lost,) = report_rows(report / 'omitted.csv')
    assert lost['reason'] == 'deface_tool_failed' and lost['export'].endswith('_swi.nii.gz')
    assert [(r['export'].rsplit('_', 1)[1], r['reasons']) for r in report_rows(report / 'burned_in.csv')] == [
        ('ADC.nii.gz', 'display_pixels')]
    assert json.loads((report / 'options.json').read_text())['counts']['look_at'] == 1

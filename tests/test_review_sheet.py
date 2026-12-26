"""The review command end to end with the fake converter: the sheet, and --apply (0.7.0)."""
import csv
import hashlib
from html.parser import HTMLParser
import io
import json
from pathlib import Path
import re
import signal
import subprocess
import sys

import pydicom
from pydicom.uid import generate_uid
import pytest

from mri_dicom_pipeline import __version__, locks, runner
from mri_dicom_pipeline.review import apply as review_apply, images, pages, sheet as review_sheet, wording
from mri_dicom_pipeline.selection import command as selection
from support import archive_objects, call, child_env
from test_selection import (FLAIR, LOCALIZER, T1, convert_sessions, digest, exam, exam_export, first_study, roles, rows,
                            second_study, select, series)

KEY = ('S001', '20260725')
REPEAT = [(11, 'SAG 3D T1 BRAVO', '103000', T1)]
DESCRIPTION = 'SAG 3D T1 BRAVO SYNTHETICLABEL'


@pytest.fixture(autouse=True)
def realistic_converter(monkeypatch):
    monkeypatch.setenv('FAKE_CONVERTER_DIMS', '1')
    monkeypatch.setenv('FAKE_CONVERTER_PATTERN', '1')


def review(project, *extra):
    return runner.main('review', ['--project-root', str(project), *map(str, extra)])


def apply(path, *extra):
    return runner.main('review', ['--apply', str(path), *map(str, extra)])


def sheets(project, root=None):
    root = Path(root or project / 'Reports/review')
    return sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []


def only_sheet(project, root=None):
    found = sheets(project, root)
    assert len(found) == 1 and not found[0].name.startswith('.'), found
    return found[0]


def decisions(folder):
    with (folder / 'decisions.csv').open(newline='', encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))


def write_decisions(folder, lines, encoding='utf-8-sig', newline='\r\n'):
    buffer = io.StringIO(newline='')
    writer = csv.DictWriter(buffer, fieldnames=review_sheet.DECISION_FIELDS, lineterminator=newline)
    writer.writeheader()
    writer.writerows(lines)
    (folder / 'decisions.csv').write_bytes(buffer.getvalue().encode(encoding))


def fill(folder, **changes):
    """Fill the one line of a sheet's decisions.csv with the given values."""
    [line] = decisions(folder)
    write_decisions(folder, [dict(line, **changes)])
    return line


def repeat_sheet(project, tmp_path, converter, *extra):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path, extra=REPEAT)})
    assert select(project, tmp_path) == 2
    assert review(project, *extra) == 0
    return only_sheet(project)


def t1_ids(project):
    """{series number: acquisition ID} of the T1 acquisitions."""
    return {v['series_number']: v['acquisition_id'] for v in rows(project / 'Selected/selection_volumes.csv')
            if v['role'] == 'T1' and v['kind'] == 'native'}


def page_links(folder):
    """Every page of a sheet, with each relative link and image it names resolved."""
    found = {}
    for page in [folder / 'index.html', *sorted((folder / 'rows').glob('*.html'))]:
        text = page.read_text(encoding='utf-8')
        found[page] = (text, [(page.parent / link).resolve() for link in re.findall(r'(?:href|src)="([^"]+)"', text)])
    return found


def overrides_rows(path):
    with Path(path).open(newline='', encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))


def tree_digest(root, skip=()):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(Path(root).rglob('*')) if p.is_file() and not any(s in p.parts for s in skip)}


class Tables(HTMLParser):
    """The tables of a page: {'attrs', 'rows'}, each row a list of cells {'tag', 'attrs', 'text', 'imgs'}."""
    def __init__(self, page):
        super().__init__(convert_charrefs=True)
        self.tables, self.cell = [], None
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'table':
            self.tables.append({'attrs': attrs, 'rows': []})
        elif tag == 'tr':
            self.tables[-1]['rows'].append([])
        elif tag in ('td', 'th'):
            self.cell = {'tag': tag, 'attrs': attrs, 'text': '', 'imgs': []}
            self.tables[-1]['rows'][-1].append(self.cell)
        elif tag == 'img':
            self.imgs = getattr(self, 'imgs', []) + [attrs]
            if self.cell is not None:
                self.cell['imgs'].append(attrs)

    def handle_endtag(self, tag):
        if tag in ('td', 'th'):
            self.cell = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell['text'] += data.replace('\u200b', '')  # the zero-width spaces pages.soft adds


def compare_tables(page):
    return [table for table in Tables(page).tables if 'compare' in table['attrs'].get('class', '')]


def candidates_sheet(project, tmp_path, converter, n):
    """A sheet whose one row has n T1 candidates: series 3 and n - 1 later repeats."""
    extra = REPEAT + [(11 + i, DESCRIPTION, f'1{i + 3:02d}000', T1) for i in range(1, n - 1)]
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path, extra=extra)})
    assert select(project, tmp_path) == 2
    assert review(project) == 0
    return only_sheet(project)


# ---- the sheet ----------------------------------------------------------------------------------------------------

def test_sheet_for_a_repeat_review(project, tmp_path, converter, capsys):
    folder = repeat_sheet(project, tmp_path, converter)
    ids = t1_ids(project)
    assert {p.name for p in folder.iterdir()} == {'index.html', 'rows', 'img', 'decisions.csv', 'sheet.json',
                                                  'review.log'}
    [line] = decisions(folder)
    # Letters follow acquisition order: series 3, then the later repeat, series 11, which the rule recommends.
    assert (line['review_row'], line['role'], line['action'], line['candidate_id'], line['recommended']) == \
        ('R001', 'T1', '', 'B', 'B')
    assert line['candidates'] == f"A={ids['3']} B={ids['11']}" and line['sheet'] == folder.name
    assert (line['subject_id'], line['session'], line['page'], line['reasons']) == \
        (*KEY, 'rows/R001.html', 'repeat_needs_review')
    record = json.loads((folder / 'sheet.json').read_text())
    assert record['rows']['R001']['letters'] == {'A': ids['3'], 'B': ids['11']}
    assert record['overrides'] == str((project / 'selection_overrides.csv').resolve())
    linked = page_links(folder)
    page = linked[folder / 'rows/R001.html'][0]
    assert 'SAG 3D T1 BRAVO' in page and 'repeat_needs_review' in page and pages.PRIVATE in page
    assert 'two or more scans of one protocol' in page  # the runbook's words
    for text, links in linked.values():
        assert all(link.exists() for link in links), [str(link) for link in links if not link.exists()]
        assert str(tmp_path) not in text and str(project) not in text and 'http' not in text
        assert '<script' not in text
    pngs = sorted((folder / 'img').glob('*.png'))
    assert len(pngs) == 6 and all(p.read_bytes().startswith(b'\x89PNG') for p in pngs)
    for private in (DESCRIPTION, 'BRAVO'):
        assert private not in (folder / 'sheet.json').read_text()
        assert private not in (folder / 'decisions.csv').read_text(encoding='utf-8-sig')
    log = (folder / 'review.log').read_text()
    assert 'rows: 1 (choice 1, spot-check 0)' in log and 'images written: 6' in log


@pytest.mark.parametrize(("series_name", "protocol", "expected"), [
    ("Sidecar name <example>", "Lower priority protocol", "Sidecar name &lt;example&gt;"),
    ("   ", "Sidecar fallback protocol", "Sidecar fallback protocol"),
    (None, None, "(words only)"),
])
def test_review_uses_sidecar_names(project, tmp_path, converter, monkeypatch, series_name, protocol, expected):
    repeat = [(11, DESCRIPTION, '103000', T1)]
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path, extra=repeat)})
    assert select(project, tmp_path) == 2
    [source] = [v['source'] for v in rows(project / 'Selected/selection_volumes.csv')
                if v['role'] == 'T1' and v['series_number'] == '11']
    path = project / 'Niftis' / (source[:-7] + '.json')
    raw = json.loads(path.read_text())
    for field, value in (('SeriesDescription', series_name), ('ProtocolName', protocol)):
        if value is None:
            raw.pop(field, None)
        else:
            raw[field] = value
    path.write_text(json.dumps(raw), encoding='utf-8')
    monkeypatch.setattr(pydicom, "dcmread", lambda *a, **kw: pytest.fail("review sampled a DICOM header"))
    assert review(project) == 0
    page = (only_sheet(project) / 'rows/R001.html').read_text(encoding='utf-8')
    assert expected in page and DESCRIPTION not in page and 'Lower priority protocol' not in page
    if series_name is None:
        assert re.search(r'\(words only\)[^<]*BRAVO', page)


def contrast_exam(tmp_path):
    """A T1 (series 30) acquired before a post-contrast T1 (series 4) but numbered after it: timing contradicts
    itself, so the T1 goes to review as contrast_unknown."""
    study, frame = generate_uid(), generate_uid()
    objects = series(tmp_path, study, frame, 2, '3-pl Localizer', '100000',
                     {'ImageType': ['ORIGINAL', 'PRIMARY', 'LOCALIZER']}, slices=3)
    objects += series(tmp_path, study, frame, 30, DESCRIPTION, '100500', T1)
    objects += series(tmp_path, study, frame, 3, 'SAG 3D FLAIR', '101000', FLAIR)
    objects += series(tmp_path, study, frame, 4, 'AX T1 POST GAD', '101500', T1)
    return objects


def timeline_rows(page):
    table = page[page.index('Exam timeline'):]
    return [re.sub(r'<[^>]+>', '|', row) for row in re.findall(r'<tr[^>]*>(.*?)</tr>', table)[1:]]


def test_contrast_row_shows_the_timeline_in_minutes(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': contrast_exam(tmp_path)})
    assert select(project, tmp_path) == 2
    t1 = roles(project)[(*KEY, 'T1')]
    assert (t1['outcome'], t1['reasons']) == ('review_required', 'contrast_unknown')
    assert review(project) == 0
    folder = only_sheet(project)
    page = (folder / 'rows/R001.html').read_text(encoding='utf-8')
    lines = timeline_rows(page)
    assert [re.findall(r'\|(\d+\.\d)\|', line)[0] for line in lines] == ['0.0', '5.0', '10.0', '15.0']
    post = next(line for line in lines if '|4|' in line)
    assert 'AX T1 POST GAD' in post and 'post: description' in post and 'first acquired post series' in post
    assert sum('first acquired post series' in line for line in lines) == 1
    assert len(re.findall(r'<tr class="marker">', page)) == 1
    assert pages.MARKED in page and pages.UNMARKED not in page
    # LibreOffice ignores the CSS that tints the row: each of its cells carries the colour itself.
    [timeline] = [x for x in Tables(page).tables if 'compare' not in x['attrs']['class']]
    assert timeline['attrs']['border'] == '1'
    for row in timeline['rows'][1:]:
        marked = 'first acquired post series' in row[-1]['text']
        assert all(cell['attrs'].get('bgcolor') == (pages.MARKER_COLOUR if marked else None) for cell in row)
    t1_line = next(line for line in lines if '|30|' in line)
    assert DESCRIPTION in t1_line and 'T1 A' in t1_line and 'post' not in t1_line
    # Minutes, never clock times. The page names its sheet, whose folder name holds the time the sheet was made, so
    # that name is left out of the search for the series' acquisition time.
    assert '100500' not in page.replace(folder.name, '') and not re.search(r'\b\d{1,2}:\d{2}\b', page)
    assert 'the T1 may be postcontrast' in page


def test_two_session_visit_timeline_restarts_per_session(project, tmp_path, converter):
    post = [(2, 'SAG 3D T1 BRAVO', '140000', dict(T1, ContrastBolusAgent='GADAVIST'))]
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': first_study(tmp_path),
                                                    'S001_20260725_2.zip': second_study(tmp_path, post)})
    assert select(project, tmp_path) == 0
    assert 'contrast_by_timing' in roles(project)[(*KEY, 'T1')]['warnings']
    assert review(project, '--warnings', 'contrast_by_timing', '--roles', 't1') == 0
    folder = only_sheet(project)
    [line] = decisions(folder)
    assert (line['role'], line['candidate_id'], line['selected']) == ('T1', 'A', 'A')
    page = (folder / 'rows/R001.html').read_text(encoding='utf-8')
    assert 'spot-check' in page and 'precontrast or postcontrast by timing' in page
    lines = timeline_rows(page)
    first = lines.index(next(x for x in lines if 'session 20260725:' in x))
    second = lines.index(next(x for x in lines if 'session 20260725_2:' in x))
    minutes = [re.findall(r'\|(\d+\.\d)\|', x) for x in lines]
    assert [m[0] for m in minutes[first + 1:second]] == ['0.0', '5.0']
    assert [m[0] for m in minutes[second + 1:]] == ['0.0', '5.0', '10.0']
    assert 'post: agent tag' in lines[second + 1] and 'first acquired post series' in lines[second + 1]


def test_one_sitting_in_two_sessions_has_one_clock_and_the_scanners_numbers(project, tmp_path, converter):
    """Two exports of one exam (0.19.0): the post T1 alone in the first-named ZIP, the rest of the exam in _2. One
    heading names both sessions; minutes run from the sitting's first series, and each number is the scanner's."""
    post = exam_export(tmp_path, [(8, 'SAG 3D T1 BRAVO', '103000', dict(T1, ContrastBolusAgent='GADAVIST'))])
    rest = exam_export(tmp_path, [(2, '3-pl Localizer', '100000', LOCALIZER), (3, DESCRIPTION, '100500', T1),
                                  (5, 'SAG 3D FLAIR', '101000', FLAIR)])
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': post, 'S001_20260725_2.zip': rest})
    assert select(project, tmp_path) == 0
    assert 'contrast_by_timing' in roles(project)[(*KEY, 'T1')]['warnings']
    assert review(project, '--warnings', 'contrast_by_timing', '--roles', 't1') == 0
    page = (only_sheet(project) / 'rows/R001.html').read_text(encoding='utf-8')
    [timeline] = [x for x in Tables(page).tables if 'compare' not in x['attrs']['class']]
    heading, *lines = timeline['rows'][1:]
    assert [cell['text'] for cell in heading] == \
        ['sessions 20260725 and 20260725_2, one sitting: minutes from its first series']
    assert [(row[0]['text'], row[1]['text']) for row in lines] == \
        [('0.0', '2'), ('5.0', '3'), ('10.0', '5'), ('30.0', '8')]
    assert 'post: agent tag' in lines[-1][5]['text'] and 'first acquired post series' in lines[-1][-1]['text']


def test_warnings_add_spot_checks_and_roles_and_sessions_filter(project, tmp_path, converter, capsys):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path, extra=REPEAT)})
    assert select(project, tmp_path) == 2
    presumed = sorted(role for (_, _, role), r in roles(project).items()
                      if r['outcome'].startswith('selected') and 'contrast_presumed_pre' in r['warnings'])
    assert 'FLAIR' in presumed
    review_root = tmp_path / 'sheets'
    assert review(project, '--review-root', review_root) == 0
    assert [d['role'] for d in decisions(only_sheet(project, review_root))] == ['T1']
    assert review(project, '--review-root', tmp_path / 'spot', '--warnings', 'contrast_presumed_pre') == 0
    spot = only_sheet(project, tmp_path / 'spot')
    found = decisions(spot)
    assert [d['role'] for d in found] == ['T1'] + [r for r in selection.rules.REPORT_ROLES if r in presumed]
    assert all(d['candidate_id'] == d['selected'] != '' for d in found[1:])
    assert review(project, '--review-root', tmp_path / 'flair', '--warnings', 'contrast_presumed_pre',
                  '--roles', 'FLAIR') == 0
    assert [d['role'] for d in decisions(only_sheet(project, tmp_path / 'flair'))] == ['FLAIR']
    capsys.readouterr()
    assert review(project, '--review-root', tmp_path / 'none', '--session', 'S002/20260725') == 0
    assert 'Nothing to review' in capsys.readouterr().out and not (tmp_path / 'none').exists()
    # A row an override decided is not a spot-check, whatever its warnings.
    ids = t1_ids(project)
    (project / 'selection_overrides.csv').write_text(f'subject_id,session,role,action,candidate_id\n'
                                                     f'S001,20260725,T1,choose,{ids["3"]}\n')
    assert select(project, tmp_path) == 0
    assert 'override_applied' in roles(project)[(*KEY, 'T1')]['warnings']
    assert review(project, '--review-root', tmp_path / 'after', '--warnings', 'override_applied') == 0
    assert 'Nothing to review' in capsys.readouterr().out
    assert review(project, '--dry-run', '--warnings', 'contrast_presumed_pre') == 0
    out = capsys.readouterr().out
    assert 'Dry run:' in out and 'spot-checks by warning: contrast_presumed_pre' in out


def test_session_rows_are_listed_without_a_decision_line(project, tmp_path, converter):
    study, frame = generate_uid(), generate_uid()
    unknown = {'MagneticFieldStrength': None}
    objects = series(tmp_path, study, frame, 2, '3-pl Localizer', '100000',
                     dict(unknown, ImageType=['ORIGINAL', 'PRIMARY', 'LOCALIZER']), slices=3)
    objects += series(tmp_path, study, frame, 3, DESCRIPTION, '100500', dict(T1, **unknown))
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': objects})
    assert select(project, tmp_path, '--field-strength', '3') == 2
    assert roles(project)[(*KEY, 'T1')]['reasons'] == 'field_strength_unknown'
    assert review(project) == 0
    folder = only_sheet(project)
    assert decisions(folder) == [] and not list((folder / 'rows').iterdir())
    index = (folder / 'index.html').read_text(encoding='utf-8')
    assert 'Cannot be decided on this sheet' in index and 'field_strength_unknown' in index
    assert 'check the scanner and run without that option for the session' in index


def test_review_is_read_only_and_takes_no_lock(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': contrast_exam(tmp_path)})
    assert select(project, tmp_path) == 2
    before = tree_digest(project)
    roots = [project / name for name in ('DicomExtracted', 'Niftis', 'Reports', 'Selected')]
    with locks.RootLocks(roots, 'select', 'TEST-RUN'):  # a running select blocks nothing here
        assert review(project) == 0
    after = tree_digest(project, skip=('review',))
    assert after == before
    assert [p.name for p in (project / 'Reports').iterdir() if p.name == 'review']


def test_review_prints_no_identifying_values(project, tmp_path, converter, capsys):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': contrast_exam(tmp_path)})
    assert select(project, tmp_path) == 2
    capsys.readouterr()
    assert review(project) == 0
    folder = only_sheet(project)
    out = capsys.readouterr()
    for text in (out.out, out.err, (folder / 'review.log').read_text()):
        for private in ('S001', '20260725', 'BRAVO', 'POST GAD', 'FAKE_PRIVATE'):
            assert private not in text
    assert DESCRIPTION in (folder / 'rows/R001.html').read_text(encoding='utf-8')
    assert DESCRIPTION not in (folder / 'sheet.json').read_text()
    assert DESCRIPTION not in (folder / 'decisions.csv').read_text(encoding='utf-8-sig')


def test_changed_files_mark_the_row_out_of_date(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': contrast_exam(tmp_path)})
    assert select(project, tmp_path) == 2
    cache = project / 'Reports/.selection_cache'
    saved = tmp_path / 'cache'
    cache.rename(saved)
    assert review(project, '--review-root', tmp_path / 'nocache') == 0
    folder = only_sheet(project, tmp_path / 'nocache')
    page = (folder / 'rows/R001.html').read_text(encoding='utf-8')
    assert 'No timeline' in page and 'Exam timeline' not in page and DESCRIPTION in page
    assert len(decisions(folder)) == 1
    saved.rename(cache)
    t1 = roles(project)[(*KEY, 'T1')]
    source = project / 'Niftis' / t1_source(project, t1['rule_recommendation'])
    data = source.read_bytes()
    source.write_bytes(data[:30] + bytes([data[30] ^ 0xFF]) + data[31:])
    assert review(project, '--review-root', tmp_path / 'changed') == 0
    folder = only_sheet(project, tmp_path / 'changed')
    assert decisions(folder) == []
    page = (folder / 'rows/R001.html').read_text(encoding='utf-8')
    assert 'changed since select ran' in page and 'file changed' in page
    [table] = compare_tables(page)
    missing = [row[1] for row in table['rows'] if 'file changed' in row[1]['text']]
    assert len(missing) == len(images.PLANES)  # one grey cell per plane, in place of the image
    assert all(c['attrs']['class'] == 'missing' and c['attrs']['bgcolor'] == pages.MISSING_COLOUR
               and int(c['attrs']['height']) > 0 and not c['imgs'] for c in missing)
    assert json.loads((folder / 'sheet.json').read_text())['rows']['R001']['flags'] == ['out_of_date']


def t1_source(project, candidate):
    return next(v['source'] for v in rows(project / 'Selected/selection_volumes.csv') if v['candidate_id'] == candidate)


def test_reports_rewritten_during_review_are_refused(project, tmp_path, converter, monkeypatch, capsys):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path, extra=REPEAT)})
    assert select(project, tmp_path) == 2
    calls = iter(range(1000))
    monkeypatch.setattr(review_sheet.fsutil, 'signature', lambda path: [next(calls), 0])
    assert review(project) == 2
    assert 'select is writing its reports' in capsys.readouterr().err
    assert not (project / 'Reports/review').exists() or not sheets(project)


def test_review_root_inside_a_pipeline_folder_is_refused(project, tmp_path, converter, capsys):
    for inside in ('Selected/review', 'Niftis', 'Reports/.selection_cache/x'):
        assert review(project, '--review-root', project / inside) == 2
        assert 'overlaps' in capsys.readouterr().err
    assert review(project, '--roles', 'T3') == 2
    assert review(project, '--apply', project / 'decisions.csv', '--roles', 'T1') == 2
    assert '--apply takes only --overrides and --dry-run' in capsys.readouterr().err


def test_stop_removes_the_unfinished_sheet(project, tmp_path, converter, monkeypatch):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path, extra=REPEAT)})
    assert select(project, tmp_path) == 2
    real = review_sheet.images.render

    def render_then_stop(path):
        signal.raise_signal(signal.SIGINT)
        return real(path)

    monkeypatch.setattr(review_sheet.images, 'render', render_then_stop)
    assert review(project) == 130
    assert sheets(project) == []


def test_review_needs_no_numpy(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path, extra=REPEAT)})
    assert select(project, tmp_path) == 2
    code = ("import sys; sys.modules['numpy'] = None; sys.modules['nibabel'] = None; "
            "from mri_dicom_pipeline import runner; sys.exit(runner.main('review', sys.argv[1:]))")
    result = subprocess.run([sys.executable, '-c', code, '--project-root', str(project)], env=child_env(),
                            capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(list((only_sheet(project) / 'img').glob('*.png'))) == 6
    text = Path(__file__).resolve().parents[1].joinpath('pyproject.toml').read_text()
    assert 'dependencies = ["pydicom>=3.0.2,<4"]' in text


def test_timeline_without_a_marked_row_says_so():
    line = {'part': 0, 'label': 'x', 'phase': '', 'evidence': '', 'tokens': '', 'description': '',
            'became': ['T1 A'], 'marker': False, 'minutes': 0.0, 'mixed': False, 'number': 2, 'mr_acq': '3D',
            'image_type': '', 'acquired': True, 'usable': True}
    page = pages._timeline({'timeline': [line], 'sessions': ['x']})
    assert pages.UNMARKED in page and pages.MARKED not in page and 'class="marker"' not in page


def test_page_wording_is_the_runbooks():
    runbook = ' '.join(Path(__file__).resolve().parents[1].joinpath('docs/runbook.md').read_text().split())
    texts = list(wording.REASONS.values()) + [t for texts in wording.WARNINGS.values() for t in texts]
    for text in texts:
        assert ' '.join(text.split()) in runbook, text
    # Every reason rules.py gives has the runbook's words or is shown as a bare code.
    source = Path(selection.rules.__file__).read_text()
    given = set(re.findall(r'(?:reasons|checks)\.append\("([a-z_0-9]+)"\)', source))
    given |= {code for group in re.findall(r'reasons=\[([^\]]*)\]', source)
              for code in re.findall(r'"([a-z_0-9]+)"', group)}
    given |= set(re.findall(r'return "(?:review_required|session_excluded)", "([a-z_0-9]+)"', source))
    given |= set(re.findall(r'return "([a-z_0-9]+)"$', source, re.M)) - {'ok'}
    given |= {code for group in re.findall(r'for r in \(([^)]*)\)', source) for code in re.findall(r'"([a-z_]+)"', group)}
    given |= set(re.findall(r'^\s*"([a-z_]+)"\)\)', source, re.M))
    assert {'unresolved_tie', 'not_isotropic', 'contrast_unknown', 'too_coarse'} <= given
    assert given - set(wording.REASONS) - wording.CODE_ONLY == set()


def test_candidates_stand_side_by_side_in_columns(project, tmp_path, converter):
    """One comparison table: a label column, then the candidates in letter order; the same fact on one row and
    the same plane side by side. Only the recommended candidate's column is tinted."""
    folder = candidates_sheet(project, tmp_path, converter, 3)
    [line] = decisions(folder)
    page = (folder / 'rows/R001.html').read_text(encoding='utf-8')
    [table] = compare_tables(page)
    head = table['rows'][0]
    assert [c['text'].split()[0] for c in head[1:]] == ['A', 'B', 'C'] and line['recommended'] == 'C'
    for row in table['rows']:
        assert len(row) == 4
        assert [c['attrs'].get('bgcolor') for c in row[1:]] == [None, None, pages.REC_COLOUR]
    labels = [row[0]['text'] for row in table['rows'][1:]]
    assert labels[:3] == ['Series', 'ID', 'Members'] and 'Image type' in labels
    assert all(x.startswith(images.PLANE_NAMES[p]) for x, p in zip(labels[-3:], images.PLANES))
    assert 'recommended' in head[3]['text'] and 'recommended' not in head[1]['text'] + head[2]['text']


def test_candidate_groups_split_many_candidates_evenly():
    assert [pages.candidate_groups(n) for n in range(8)] == [[], [1], [2], [3], [2, 2], [3, 2], [3, 3], [3, 2, 2]]


@pytest.mark.parametrize('n', [4, 5])
def test_more_candidates_take_more_tables_with_aligned_columns(project, tmp_path, converter, n):
    folder = candidates_sheet(project, tmp_path, converter, n)
    page = (folder / 'rows/R001.html').read_text(encoding='utf-8')
    tables = compare_tables(page)
    letters = [[c['text'].split()[0] for c in table['rows'][0][1:]] for table in tables]
    assert letters == ([['A', 'B'], ['C', 'D']] if n == 4 else [['A', 'B', 'C'], ['D', 'E']])
    assert 'Candidates A–B' in page or 'Candidates A–C' in page
    for table in tables:  # equal candidate column widths in every table keep the tables aligned
        widths = [c['attrs']['width'] for c in table['rows'][0]]
        assert widths == [f'{pages.LABEL_PERCENT}%'] + [f'{pages.COLUMN_PERCENT}%'] * (len(widths) - 1)
        assert int(table['attrs']['width'][:-1]) <= 100


def test_pages_lay_out_without_css(project, tmp_path, converter):
    """LibreOffice Writer ignores flex, grid and CSS cell borders: tables and attributes do the layout."""
    assert not re.search(r'display:\s*(flex|grid)', pages.STYLE)
    folder = candidates_sheet(project, tmp_path, converter, 3)
    for text, _ in page_links(folder).values():
        found = Tables(text)
        for img in getattr(found, 'imgs', []):
            assert int(img['width']) > 0 and int(img['height']) > 0, img
        for table in found.tables:
            assert table['attrs'].get('border') == '1' and table['attrs']['width'].endswith('%'), table['attrs']
    [table] = compare_tables((folder / 'rows/R001.html').read_text(encoding='utf-8'))
    planes = table['rows'][-len(images.PLANES):]
    for plane, row in zip(images.PLANES, planes):
        top, bottom, left, right = images.PLANE_LABELS[plane]
        # images.py draws a plane in one orientation for every candidate: its letters are in the label cell.
        assert row[0]['text'] == (f'{images.PLANE_NAMES[plane]}{top} top, {bottom} bottom{left} left, {right} '
                                  'right')
        assert all(len(cell['imgs']) == 1 for cell in row[1:])
    for row in table['rows'][1:-len(images.PLANES)]:
        assert not any(cell['imgs'] for cell in row)  # facts: one label cell and one text cell per candidate


def test_row_pages_link_to_their_neighbours_and_the_index(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path, extra=REPEAT)})
    assert select(project, tmp_path) == 2
    assert review(project, '--warnings', 'contrast_presumed_pre') == 0
    folder = only_sheet(project)
    tokens = [d['review_row'] for d in decisions(folder)]
    assert len(tokens) > 2
    for i, token in enumerate(tokens):
        page = (folder / 'rows' / f'{token}.html').read_text(encoding='utf-8')
        nav = re.search(r'<p class="nav">(.*?)</p>', page).group(1)
        expected = ([f'{tokens[i - 1]}.html'] if i else []) + ['../index.html'] + \
            ([f'{tokens[i + 1]}.html'] if i + 1 < len(tokens) else [])
        assert re.findall(r'href="([^"]+)"', nav) == expected
        assert all((folder / 'rows' / link).resolve().exists() for link in expected)
        assert ('← first' in nav) == (i == 0) and ('last →' in nav) == (i + 1 == len(tokens))


# ---- --apply --------------------------------------------------------------------------------------------------

def test_apply_then_select_uses_the_choice(project, tmp_path, converter, capsys):
    folder = repeat_sheet(project, tmp_path, converter)
    ids = t1_ids(project)
    fill(folder, action='choose', candidate_id='A', note='less motion')
    capsys.readouterr()
    assert apply(folder / 'decisions.csv') == 0
    assert 'Appended 1 row (choose 1, exclude 0, none 0)' in capsys.readouterr().out
    overrides = project / 'selection_overrides.csv'
    shown = ' '.join(sorted(ids.values()))  # seen_candidates (0.21.0): the IDs the row showed
    assert overrides.read_text() == ('subject_id,session,role,action,candidate_id,note,seen_candidates\n'
                                     f'S001,20260725,T1,choose,{ids["3"]},less motion,{shown}\n')
    assert not list(project.glob('selection_overrides.backup-*'))  # there was nothing to back up
    assert 'appended 1 row' in (folder / 'applied.log').read_text()
    assert select(project, tmp_path) == 0
    t1 = roles(project)[(*KEY, 'T1')]
    assert (t1['outcome'], t1['decided_by'], t1['candidate_id']) == ('selected', 'override', ids['3'])


EXISTING = ('﻿note,subject_id,session,role,action,candidate_id,reviewer\r\n'
            '"motion, severe",S002,20260801,FLAIR,exclude,abcdefabcdef,first reader\r\n'
            '"said ""check""",S002,20260801,DWI,none,,second')


def test_apply_never_drops_a_row(project, tmp_path, converter):
    """An overrides file written before 0.21.0 gets the seen_candidates column once: its header gains it, each old
    row an empty cell, in the file's own line ending and with its byte order mark; every value is kept."""
    folder = repeat_sheet(project, tmp_path, converter)
    overrides = project / 'selection_overrides.csv'
    original = EXISTING.encode('utf-8')
    overrides.write_bytes(original)
    fill(folder, action='exclude')  # the pre-filled letter: the recommendation
    assert apply(folder / 'decisions.csv') == 0
    data = overrides.read_bytes()
    rewritten = ('\ufeffnote,subject_id,session,role,action,candidate_id,reviewer,seen_candidates\r\n'
                 '"motion, severe",S002,20260801,FLAIR,exclude,abcdefabcdef,first reader,\r\n'
                 '"said ""check""",S002,20260801,DWI,none,,second,\r\n').encode('utf-8')
    assert data.startswith(rewritten)
    added = data[len(rewritten):]
    assert added.count(b'\r\n') == 1 and added.endswith(b'\r\n') and b'\n' not in added.replace(b'\r\n', b'')
    parsed = overrides_rows(overrides)
    assert [r['action'] for r in parsed] == ['exclude', 'none', 'exclude']
    assert parsed[0]['note'] == 'motion, severe' and parsed[1]['note'] == 'said "check"'
    assert [r['seen_candidates'] for r in parsed] == ['', '', '']  # an exclude row records none
    assert parsed[2] == {'note': f'review sheet {folder.name} R001', 'subject_id': 'S001', 'session': '20260725',
                         'role': 'T1', 'action': 'exclude', 'candidate_id': t1_ids(project)['11'], 'reviewer': '',
                         'seen_candidates': ''}
    [backup] = project.glob('selection_overrides.backup-*.csv')
    assert backup.read_bytes() == original
    assert review_apply.count(selection.load_overrides(overrides)) == 3


def test_apply_writes_the_candidates_a_none_row_saw(project, tmp_path, converter):
    """A none row records the IDs its sheet row showed (0.21.0), and select applies it while no candidate is new."""
    folder = repeat_sheet(project, tmp_path, converter)
    fill(folder, action='none', candidate_id='')
    assert apply(folder / 'decisions.csv') == 0
    [row] = overrides_rows(project / 'selection_overrides.csv')
    assert (row['action'], row['seen_candidates']) == ('none', ' '.join(sorted(t1_ids(project).values())))
    assert select(project, tmp_path) == 0
    t1 = roles(project)[(*KEY, 'T1')]
    assert (t1['outcome'], t1['decided_by']) == ('no_eligible_candidate', 'override')


def test_apply_refuses_a_conflict_and_changes_nothing(project, tmp_path, converter, capsys):
    folder = repeat_sheet(project, tmp_path, converter)
    ids = t1_ids(project)
    overrides = project / 'selection_overrides.csv'
    for existing, wanted in ((f'choose,{ids["11"]}', 'A'), (f'exclude,{ids["3"]}', 'A')):
        overrides.write_text(f'subject_id,session,role,action,candidate_id\nS001,20260725,T1,{existing}\n')
        before = overrides.read_bytes()
        fill(folder, action='choose', candidate_id=wanted)
        capsys.readouterr()
        assert apply(folder / 'decisions.csv') == 2
        out = capsys.readouterr().out
        assert 'Refused: 1 problem; nothing was written.' in out and 'line 2 (R001)' in out
        assert 'S001' not in out and '20260725' not in out
        assert overrides.read_bytes() == before and not list(project.glob('selection_overrides.backup-*'))


def test_apply_refuses_bad_lines(project, tmp_path, converter, capsys):
    folder = repeat_sheet(project, tmp_path, converter)
    [line] = decisions(folder)
    bad = [dict(line, review_row='R999', action='choose'),
           dict(line, subject_id='S002', action='choose'),
           dict(line, action='choose', candidate_id='1.23E+50'),
           dict(line, action='none'),  # candidate_id still holds the pre-filled letter
           dict(line, action='choose', candidate_id='A'), dict(line, action='choose', candidate_id='B'),
           dict(line, action='pick')]
    write_decisions(folder, bad)
    capsys.readouterr()
    assert apply(folder / 'decisions.csv') == 2
    out = capsys.readouterr().out
    assert 'Refused: 6 problems' in out
    for expected in ('line 2 (R999): review_row is not a row', 'line 3 (R001): subject_id, session or role differ',
                     "line 4 (R001): candidate_id '1.23E+50' is not a letter", 'line 5 (R001): clear candidate_id',
                     'R001: lines 6, 7 give it two choose or none decisions',
                     'line 8 (R001): action must be choose, exclude or none'):
        assert expected in out, out
    assert not (project / 'selection_overrides.csv').exists()


def test_a_stale_override_row_has_no_line_and_cannot_be_applied(project, tmp_path, converter, capsys):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path, extra=REPEAT)})
    overrides = project / 'selection_overrides.csv'
    overrides.write_text('subject_id,session,role,action,candidate_id\nS001,20260725,T1,choose,abcdefabcdef\n')
    assert select(project, tmp_path) == 2
    assert roles(project)[(*KEY, 'T1')]['reasons'] == 'override_stale'
    assert review(project) == 0
    folder = only_sheet(project)
    assert decisions(folder) == []
    assert 'edit selection_overrides.csv by hand' in (folder / 'rows/R001.html').read_text(encoding='utf-8')
    write_decisions(folder, [{'review_row': 'R001', 'subject_id': 'S001', 'session': '20260725', 'role': 'T1',
                              'action': 'choose', 'candidate_id': 'A', 'sheet': folder.name}])
    before = overrides.read_bytes()
    capsys.readouterr()
    assert apply(folder / 'decisions.csv') == 2
    assert "this row can't be decided on the sheet (stale)" in capsys.readouterr().out
    assert overrides.read_bytes() == before


def test_apply_rechecks_ids_after_select_ran_again(project, tmp_path, converter, capsys):
    folder = repeat_sheet(project, tmp_path, converter)
    ids = t1_ids(project)
    volumes = project / 'Selected/selection_volumes.csv'
    volumes.write_text(volumes.read_text().replace(ids['3'], '0123456789ab'))  # as if its files had changed
    fill(folder, action='choose', candidate_id='A')
    capsys.readouterr()
    assert apply(folder / 'decisions.csv') == 2
    assert 'select has run since the sheet was made' in capsys.readouterr().out
    fill(folder, action='choose', candidate_id='B')  # still a candidate
    assert apply(folder / 'decisions.csv') == 0


def test_apply_is_idempotent(project, tmp_path, converter, capsys):
    folder = repeat_sheet(project, tmp_path, converter)
    fill(folder, action='choose')
    assert apply(folder / 'decisions.csv') == 0
    overrides = project / 'selection_overrides.csv'
    first = overrides.read_bytes()
    capsys.readouterr()
    assert apply(folder / 'decisions.csv') == 0
    assert 'Nothing to append: 0 lines undecided, 1 already recorded' in capsys.readouterr().out
    assert overrides.read_bytes() == first and not list(project.glob('selection_overrides.backup-*'))


def test_apply_refuses_a_concurrent_edit(project, tmp_path, converter, monkeypatch, capsys):
    folder = repeat_sheet(project, tmp_path, converter)
    overrides = project / 'selection_overrides.csv'
    overrides.write_text('subject_id,session,role,action,candidate_id\n')
    real = review_apply._backup

    def backup_then_someone_edits(target, original):
        path = real(target, original)
        with target.open('a') as f:
            f.write('S002,20260801,DWI,none,\n')
        return path

    monkeypatch.setattr(review_apply, '_backup', backup_then_someone_edits)
    fill(folder, action='choose')
    capsys.readouterr()
    assert apply(folder / 'decisions.csv') == 2
    assert 'changed while --apply ran' in capsys.readouterr().out
    assert overrides.read_text().endswith('S002,20260801,DWI,none,\n')  # the other edit is kept
    assert not list(project.glob('.tmp_review_*'))


def test_apply_failed_replace_keeps_the_original(project, tmp_path, converter, monkeypatch, capsys):
    folder = repeat_sheet(project, tmp_path, converter)
    overrides = project / 'selection_overrides.csv'
    overrides.write_text('subject_id,session,role,action,candidate_id\n')
    before = overrides.read_bytes()

    def failing_replace(src, dst):
        raise OSError('simulated failure')

    monkeypatch.setattr(review_apply.os, 'replace', failing_replace)
    fill(folder, action='choose')
    assert apply(folder / 'decisions.csv') == 2
    assert 'could not replace' in capsys.readouterr().err
    assert overrides.read_bytes() == before
    [backup] = project.glob('selection_overrides.backup-*.csv')
    assert backup.read_bytes() == before and not list(project.glob('.tmp_review_*'))


def test_apply_dry_run_writes_nothing(project, tmp_path, converter, capsys):
    folder = repeat_sheet(project, tmp_path, converter)
    fill(folder, action='choose')
    capsys.readouterr()
    assert apply(folder / 'decisions.csv', '--dry-run') == 0
    assert 'Dry run: would append 1 row (choose 1, exclude 0, none 0)' in capsys.readouterr().out
    assert not (project / 'selection_overrides.csv').exists() and not (folder / 'applied.log').exists()


def test_apply_reads_what_excel_saves(project, tmp_path, converter, capsys):
    """Windows-1252, CRLF, a subject ID that lost its leading zero and a session written as a number apply; the same
    file beside another sheet is refused."""
    with (project / 'sessions.csv').open('a', newline='') as f:
        csv.writer(f).writerow(['0042', '7/25/2026'])
    convert_sessions(project, tmp_path, converter, {'0042_20260725.zip': exam(tmp_path, extra=REPEAT)})
    assert select(project, tmp_path) == 2
    scratch = tmp_path / 'scratch'
    scratch.mkdir()
    overrides = scratch / 'selection_overrides.csv'
    assert review(project, '--review-root', tmp_path / 'sheets', '--overrides', overrides) == 0
    assert review(project, '--review-root', tmp_path / 'sheets', '--overrides', overrides) == 0
    first, second = sheets(project, tmp_path / 'sheets')
    [line] = decisions(first)
    assert line['subject_id'] == '0042'
    excel = dict(line, subject_id='42', session='2.0260725E+7', action='Choose', candidate_id='a', note='vérifié')
    write_decisions(first, [excel], encoding='cp1252', newline='\r\n')
    assert b'v\xe9rifi\xe9' in (first / 'decisions.csv').read_bytes()
    (second / 'decisions.csv').write_bytes((first / 'decisions.csv').read_bytes())
    capsys.readouterr()
    assert apply(second / 'decisions.csv') == 2
    assert 'the sheet column names another sheet' in capsys.readouterr().out and not overrides.exists()
    assert apply(first / 'decisions.csv') == 0
    [row] = overrides_rows(overrides)
    assert (row['subject_id'], row['session'], row['action'], row['note']) == ('0042', '20260725', 'choose', 'vérifié')
    assert not (project / 'selection_overrides.csv').exists()
    # Excel in some locales separates cells with semicolons: the same line is then already recorded.
    text = (first / 'decisions.csv').read_bytes().decode('cp1252')
    (first / 'decisions.csv').write_bytes(text.replace(',', ';').encode('cp1252'))
    capsys.readouterr()
    assert apply(first / 'decisions.csv') == 0
    assert '1 already recorded' in capsys.readouterr().out


def test_apply_reads_what_calc_saves(project, tmp_path, converter, capsys):
    """A file as Calc 26 wrote it after keeping the CSV format, comma separated: UTF-8 with no byte order mark,
    quotes around every text cell, numbers such as the session bare, CRLF."""
    folder = repeat_sheet(project, tmp_path, converter)
    [line] = decisions(folder)
    line = dict(line, action='choose', candidate_id='A', note='vérifié, motion')
    cells = [value if name == 'session' or value == '' and name not in ('note',) else
             '"' + value.replace('"', '""') + '"' for name, value in line.items()]
    header = ','.join(f'"{name}"' for name in line)
    (folder / 'decisions.csv').write_bytes(f'{header}\r\n{",".join(cells)}\r\n'.encode('utf-8'))
    assert not (folder / 'decisions.csv').read_bytes().startswith(b'\xef\xbb\xbf')
    capsys.readouterr()
    assert apply(folder / 'decisions.csv') == 0
    assert 'Appended 1 row (choose 1, exclude 0, none 0)' in capsys.readouterr().out
    [row] = overrides_rows(project / 'selection_overrides.csv')
    assert (row['session'], row['action'], row['candidate_id'], row['note']) == \
        ('20260725', 'choose', t1_ids(project)['3'], 'vérifié, motion')


def test_review_leaves_every_published_visit_unchanged(project, tmp_path, converter, capsys):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path, extra=REPEAT)})
    assert select(project, tmp_path, '--publish') == 2
    published = digest(project / 'Selected/Subjects')
    assert review(project) == 0
    folder = only_sheet(project)
    assert apply(folder / 'decisions.csv') == 0  # nothing decided: nothing appended
    assert not (project / 'selection_overrides.csv').exists()
    capsys.readouterr()
    assert select(project, tmp_path, '--publish') == 2
    assert 'unchanged=1' in capsys.readouterr().out
    assert digest(project / 'Selected/Subjects') == published
    receipt = json.loads((project / 'Selected/Subjects/S001/20260725/.pipeline_complete.json').read_text())
    assert receipt['provenance']['selector_version'] == f'{selection.SELECTION_RELEASE}+rules13'


def test_review_reads_the_select_folder_named_by_selection_root(project, tmp_path, converter, capsys):
    """After select --output-root, review needs --selection-root; its answers are checked against that folder."""
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path, extra=REPEAT)})
    other = tmp_path / 'other_selection'
    assert select(project, tmp_path, '--output-root', str(other)) == 2
    capsys.readouterr()
    assert review(project) == 2 and not sheets(project)
    assert '--selection-root' in capsys.readouterr().err
    assert review(project, '--selection-root', other) == 0
    folder = only_sheet(project)
    assert [d['role'] for d in decisions(folder)] == ['T1']
    fill(folder, action='choose', candidate_id='A')
    assert apply(folder / 'decisions.csv') == 0
    assert select(project, tmp_path, '--output-root', str(other)) == 0

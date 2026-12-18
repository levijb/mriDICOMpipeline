"""export's defacing with FSL's flirt and pydeface's template and face mask (0.25.0, finding F32): CI job fsl, or a
cluster node with FSL loaded and the deface extra installed. Skipped without them; CI turns a skip into a failure
(MRI_PIPELINE_NO_SKIPS).

Every head is pydeface's own template, an average of many people that shows nobody's face, moved by a known amount and
read onto the scans' grids. One export of one subject holds the cases of finding F22:
- 7701 ses-01: a T1; a post-contrast T1 on the T1's grid with the head nodded and moved; a FLAIR on a grid of its own;
  a DWI with one high b-value volume moved, and its field map;
- 7701 ses-02: a T1 and an SWI magnitude and phase pair on its grid, whose head moved.
Where the face is, is known from the move: pydeface's face mask carried through it.
"""
import shutil

import pytest

np = pytest.importorskip('numpy')
nib = pytest.importorskip('nibabel')

from mri_dicom_pipeline.export import deface, fsl  # noqa: E402
from test_export_deface import published, report_rows, reports, run_export  # noqa: E402
from test_export_evidence import noisy, rows_of, sha_into_inventory  # noqa: E402

__all__ = ['published']  # fixture
pytestmark = pytest.mark.real_fsl
T1_GRID, FLAIR_GRID, DWI_GRID = (1.8, (100, 128, 128)), (2.2, (82, 104, 104)), (3.0, (64, 76, 62))


def grid(side, shape):
    affine = np.diag([side, side, side, 1.0])
    affine[:3, 3] = [-(n - 1) / 2 * side for n in shape]
    return affine


def move(nod=0.0, shift=(0.0, 0.0, 0.0)):
    """A nod about the x axis, in degrees, then a shift, in world millimetres."""
    a, out = np.radians(nod), np.eye(4)
    out[1:3, 1:3] = [[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]]
    out[:3, 3] = shift
    return out


STILL, SMALL = move(), move(2, (1, -3, 2))
NODDED, BACK = move(4, (0, -9, 0)), move(0, (0, -17, 0))


class Template:
    """pydeface's two files, read at world positions by the nearest voxel."""
    def __init__(self):
        image, mask = (nib.load(str(p)) for p in fsl.pydeface_data())
        self.image = image.get_fdata(dtype=np.float32).reshape(image.shape[:3])
        self.image /= np.percentile(self.image, 99)
        self.mask = mask.get_fdata(dtype=np.float32).reshape(mask.shape[:3]) > 0.5
        self.affine = image.affine

    def on(self, spacing, moved, what):
        side, shape = spacing
        data = self.image if what == 'head' else self.mask
        to = np.linalg.inv(self.affine) @ np.linalg.inv(moved) @ grid(side, shape)
        ijk = np.indices(shape).reshape(3, -1)
        uvw = np.rint(to[:3, :3] @ ijk + to[:3, 3:]).astype(int)
        inside = np.all((uvw >= 0) & (uvw < np.array(data.shape)[:, None]), axis=0)
        out = np.zeros(ijk.shape[1], dtype=np.float32) if what == 'head' else np.ones(ijk.shape[1], dtype=bool)
        out[inside] = data[tuple(uvw[:, inside])]
        return out.reshape(shape)


@pytest.fixture(scope='module')
def release(published, tmp_path_factory):
    """The export, defaced by real FSL and approved: (its folder, the report folder, the template)."""
    lacking = deface.missing()
    if lacking:
        pytest.skip(lacking)
    tmp = tmp_path_factory.mktemp('real_fsl')
    root, template = tmp / 'BIDS', Template()
    shutil.copytree(published, root)
    for image in sorted((root / 'sub-7701').rglob('*.nii.gz')):
        name = image.name
        spacing = FLAIR_GRID if '_FLAIR' in name else DWI_GRID if '_dwi' in name or '_epi' in name else T1_GRID
        moved = (SMALL if '_FLAIR' in name else NODDED if '_ce-' in name else BACK if '_part-mag_' in name else STILL)
        head = template.on(spacing, moved, 'head')
        if name.endswith('_dwi.nii.gz'):
            late = template.on(spacing, BACK, 'head')
            data = np.stack([noisy(head, 0.02)] + [noisy((late if k == 4 else head) * 0.4, 0.02, k)
                                                  for k in range(1, 7)], axis=-1)
        elif '_part-phase_' in name:
            data = np.random.default_rng(3).uniform(0, 4, spacing[1])
        else:
            data = noisy(head, 0.02, len(name))
        img = nib.Nifti1Image(np.round(data * 1000).astype(np.int16), grid(*spacing))
        img.set_sform(grid(*spacing), code=1)
        img.set_qform(grid(*spacing), code=1)
        nib.save(img, str(image))
        sha_into_inventory(image)
    (tmp / 'ids.csv').write_text('subject_id\n7701\n')
    assert run_export(tmp, root, '--deface', '--subjects', tmp / 'ids.csv', '--workers', '2') == 0
    return tmp / 'out', reports(tmp)[0], template


def face_left(release, name, spacing, moved):
    """The share of the head under the true face mask that the released scan still shows."""
    out, _, template = release
    data = np.asanyarray(nib.load(str(out / name)).dataobj)
    face = ~template.on(spacing, moved, 'mask') & (template.on(spacing, moved, 'head') > 0.1)
    assert face.sum() > 1000
    return float((data[face] != 0).mean())


def test_the_reference_and_a_rigid_grid_lose_the_face(release):
    rows = rows_of(release[1])
    assert (rows['T1w']['method'], rows['T1w']['outcome']) == ('template', 'defaced')
    assert (rows['FLAIR']['method'], rows['FLAIR']['outcome'], rows['FLAIR']['first_try']) == ('rigid', 'defaced', '')
    assert face_left(release, 'sub-7701/ses-01/anat/sub-7701_ses-01_T1w.nii.gz', T1_GRID, STILL) < 0.1
    assert face_left(release, 'sub-7701/ses-01/anat/sub-7701_ses-01_FLAIR.nii.gz', FLAIR_GRID, SMALL) < 0.1


def test_a_repositioned_head_on_a_shared_grid_is_registered_alone(release):
    rows = rows_of(release[1])
    post = rows['ce-gadolinium_T1w']
    assert post['first_try'].startswith('shared: head_moved') and post['group'] != rows['T1w']['group']
    assert post['outcome'] == 'defaced' and 8 < float(post['displacement_mm']) <= 20
    assert face_left(release, 'sub-7701/ses-01/anat/sub-7701_ses-01_ce-gadolinium_T1w.nii.gz', T1_GRID, NODDED) < 0.1


def test_a_dwi_with_one_moved_volume_is_left_out_with_its_field_map(release):
    out, report, _ = release
    row = rows_of(report)['dwi']
    assert (row['outcome'], row['volumes'], row['worst_volume']) == ('volume_check_failed', '7', '4')
    reasons = {r['export'].split('/')[-1]: r['reason'] for r in report_rows(report / 'omitted.csv')}
    assert reasons['sub-7701_ses-01_acq-dwi_dir-j_epi.nii.gz'] == 'target_not_exported'
    assert not list((out / 'sub-7701/ses-01').rglob('*_dwi*'))


def test_a_phase_image_follows_its_moved_magnitude(release):
    rows = rows_of(release[1], 'ses-02')
    mag, phase = rows['acq-swi_part-mag_T2starw'], rows['acq-swi_part-phase_T2starw']
    assert mag['first_try'].startswith('shared: head_moved')
    assert mag['outcome'] == phase['outcome'] == 'defaced' and mag['group'] == phase['group']
    for part in ('mag', 'phase'):
        name = f'sub-7701/ses-02/anat/sub-7701_ses-02_acq-swi_part-{part}_T2starw.nii.gz'
        assert face_left(release, name, T1_GRID, BACK) < 0.1


def face_on_sheet(scans, template, folder):
    """Each scan's side view on a contact sheet (0.27.0), beside pydeface's undefaced template on the same grid:
    [(the mean of the released scan's side view where the face lies, the same of the undefaced head)]. The face's
    place is pydeface's face mask, carried through the scan's move, seen from the side and kept 3 pixels in from its
    edge. scans: [(path, spacing, move)]."""
    from mri_dicom_pipeline.export import sheets
    tiles, out = [], []
    for k, (path, spacing, moved) in enumerate(scans):
        affine = grid(*spacing)
        undefaced = folder / f'undefaced_{k}.nii.gz'
        nib.save(nib.Nifti1Image(np.round(template.on(spacing, moved, 'head') * 1000).astype(np.int16), affine),
                 str(undefaced))
        face = ~template.on(spacing, moved, 'mask') & (template.on(spacing, moved, 'head') > 0.1)
        nib.save(nib.Nifti1Image(face.astype(np.uint8), affine), str(folder / f'face_{k}.nii.gz'))
        region = sheets.views(folder / f'face_{k}.nii.gz')[1] > 0.5
        for _ in range(3):
            region = region & np.roll(region, 1, 0) & np.roll(region, -1, 0) & np.roll(region, 1, 1) \
                & np.roll(region, -1, 1)
        assert region.sum() > 20
        released, plain = sheets.views(path), sheets.views(undefaced)
        out.append((float(released[1][region].mean()), float(plain[1][region].mean())))
        tiles += [(f'sub-001/ses-0{k + 1}', [('released', *released), ('undefaced', *plain)])]
    sheets.draw_sheet(folder / 'sheet.png', 'Contact sheet 1 of 1', tiles)
    assert (folder / 'sheet.png').read_bytes()[:4] == b'\x89PNG'
    return out


def test_a_contact_sheet_shows_no_face_on_the_defaced_heads(release, tmp_path):
    """Every scan of the export is flagged here (a head moved on a shared grid, a DWI left out): each session keeps
    its full page and no sheet is drawn. So the scans go on a sheet of their own, beside the undefaced template."""
    out, report, template = release
    import json
    review = json.loads((report / 'qc' / 'review.json').read_text())
    assert (len(review['sheets']), len(review['pages'])) == (0, 2) and all(p['file'] for p in review['pages'])
    scans = [(out / 'sub-7701/ses-01/anat/sub-7701_ses-01_T1w.nii.gz', T1_GRID, STILL),
             (out / 'sub-7701/ses-01/anat/sub-7701_ses-01_FLAIR.nii.gz', FLAIR_GRID, SMALL),
             (out / 'sub-7701/ses-01/anat/sub-7701_ses-01_ce-gadolinium_T1w.nii.gz', T1_GRID, NODDED)]
    for released, undefaced in face_on_sheet(scans, template, tmp_path):
        assert undefaced > 0.15 and released < 0.3 * undefaced, (released, undefaced)


def test_the_run_records_real_tools(release):
    import json
    options = json.loads((release[1] / 'options.json').read_text())
    assert options['outcome'] == 'awaiting_qc' and options['defacing']['pydeface'] == '2.1.0'
    assert 'unknown' not in (options['defacing']['flirt'], options['defacing']['template_sha256'])

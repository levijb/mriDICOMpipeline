"""export's defacing evidence per file and per volume (0.25.0, finding F22), on a synthetic head, without FSL.

The audit's case: two acquisitions on one voxel grid share a mask, and the head moved between them, so the second
keeps its face while the report says it was checked; or it moved within a 4D series. The head here is made of shapes (a
skull, a brain, a nose) in 3 mm voxels, and the stand-in registration either knows how each image was moved (Seeing)
or says that nothing moved (Blind), as a registration that failed quietly does. Nothing here is a person's scan. The
same cases run through real FSL in test_real_fsl.py (CI job fsl).
"""
import csv
import gzip
import hashlib
import json
import math
from pathlib import Path
import shutil

import pytest

np = pytest.importorskip('numpy')
nib = pytest.importorskip('nibabel')

from mri_dicom_pipeline.export import deface  # noqa: E402
from test_export_deface import published, report_rows, reports, root, run_export  # noqa: E402
from test_export_deface import ZeroBlock  # noqa: E402

__all__ = ['published', 'root']  # fixtures
SIDE, SHAPE = 3.0, (64, 80, 60)
AFFINE = np.diag([SIDE, SIDE, SIDE, 1.0])
AFFINE[:3, 3] = [-(n - 1) / 2 * SIDE for n in SHAPE]
X, Y, Z = (np.indices(SHAPE).reshape(3, -1) * SIDE + AFFINE[:3, 3:4]).reshape((3, *SHAPE))


def ball(centre, radii):
    return sum(((axis - c) / r) ** 2 for axis, c, r in zip((X, Y, Z), centre, radii)) <= 1


def nodded(degrees):
    """The voxels' world positions seen from a head nodded about the x axis: (y, z)."""
    a = np.radians(degrees)
    return np.cos(a) * Y + np.sin(a) * Z, np.cos(a) * Z - np.sin(a) * Y


def nod_of(data_of, degrees):
    """data_of() as a head nodded by some degrees shows it."""
    global Y, Z
    before = Y, Z
    Y, Z = nodded(degrees)
    try:
        return data_of()
    finally:
        Y, Z = before


def head(move=(0, 0, 0), skin=0.45, brain=1.0):
    """The head, moved by a vector in world millimetres: skin and skull, a brain, and a face at the lower front."""
    x, y, z = move
    data = np.zeros(SHAPE, dtype=np.float32)
    data[ball((x, y, z), (72, 90, 78))] = skin
    data[ball((x, y + 84, z - 30), (18, 22, 24))] = skin  # the nose and mouth
    data[ball((x, y - 4, z + 10), (60, 74, 60))] = brain
    return data


def face(move=(0, 0, 0)):
    """What must not be left of a head moved so: its front, below the brow."""
    return (Y - move[1] >= 62) & (Z - move[2] < 2)


def noisy(data, level, seed=1):
    """Rician noise, as a magnitude image has."""
    rng = np.random.default_rng(seed)
    return np.hypot(data + rng.normal(0, level, data.shape), rng.normal(0, level, data.shape)).astype(np.float32)


def write(path, data):
    img = nib.Nifti1Image(np.round(np.asarray(data) * 1000).astype(np.int16), AFFINE)
    img.set_sform(AFFINE, code=1)
    img.set_qform(AFFINE, code=1)
    nib.save(img, str(path))
    return Path(path)


def dwi(path, volumes, bvals):
    write(path, np.stack(volumes, axis=-1))
    Path(str(path)[:-7] + '.bval').write_text(' '.join(map(str, bvals)))
    return {'export': f'dwi/{path.name}', 'data': {'role': 'DWI'}}, path


KEEP = ~face()


# ---- one file's facts ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('move, shift', [((0, 0, 0), 0), ((0, -30, 0), 30), ((0, 0, 21), 21), ((15, 0, 0), 15)])
def test_the_head_box_moves_with_the_head(tmp_path, move, shift):
    f = {'export': 'anat/a_T1w.nii.gz', 'data': {'role': 'T1'}}
    base = deface.check_file(f, write(tmp_path / 'a.nii.gz', noisy(head(), 0.02)), KEEP)['reference']
    own = deface.check_file(f, write(tmp_path / 'b.nii.gz', noisy(head(move), 0.02, 2)), KEEP)['reference']
    assert max(abs(d) for pair in deface.shifts(own, base) for d in pair) == pytest.approx(shift, abs=2)
    assert (deface.difference(own, base) <= 1) == (shift == 0)


@pytest.mark.parametrize('degrees', [-9, 9])
def test_a_nod_moves_the_outline_and_only_its_own_registration_explains_it(tmp_path, degrees):
    """A nod about the head's middle hardly moves its box. It is found in the outline, slice by slice; the rigid
    registration that undoes it is confirmed, and one that says nothing moved is not."""
    f = {'export': 'anat/a_T1w.nii.gz', 'data': {'role': 'T1'}}
    path = write(tmp_path / 'b.nii.gz', noisy(nod_of(head, degrees), 0.02, 2))
    base = deface.check_file(f, write(tmp_path / 'a.nii.gz', noisy(head(), 0.02)), KEEP)['reference']
    own = deface.check_file(f, path, KEEP)['reference']
    assert max(abs(d) for pair in deface.shifts(own, base) for d in pair) < deface.SHIFT_MM
    assert deface.difference(own, base) > 1
    world, a = np.eye(4), np.radians(degrees)
    world[1:3, 1:3] = [[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]]
    grid = deface.nifti_grid(path)
    assert deface.confirmed(own, base, world, grid)
    assert not deface.confirmed(own, base, np.eye(4), grid)
    assert not deface.confirmed(own, base, np.linalg.inv(world), grid)


def test_a_map_of_the_brain_alone_is_confirmed_where_it_lies(tmp_path):
    """An ADC map without its scalp differs from the b0 in extent, not in place: registered alone, it passes unmoved,
    and not when the registration says it moved."""
    f = {'export': 'dwi/a_ADC.nii.gz', 'data': {'role': 'ADC'}}
    base = deface.check_file(f, write(tmp_path / 'a.nii.gz', noisy(head(), 0.02)), KEEP)['reference']
    path = write(tmp_path / 'b.nii.gz', head(skin=0.0))
    own = deface.check_file(f, path, KEEP)['reference']
    assert deface.difference(own, base) > 1
    moved = np.eye(4)
    moved[1, 3] = -15.0
    assert deface.confirmed(own, base, np.eye(4), deface.nifti_grid(path))
    assert not deface.confirmed(own, base, moved @ moved, deface.nifti_grid(path))


@pytest.mark.parametrize('level', [0.01, 0.03, 0.05, 0.08])
@pytest.mark.parametrize('skin', [0.0, 0.05, 0.15])
def test_high_b_volumes_pass_when_the_head_stayed(tmp_path, level, skin):
    """A high b-value leaves little of the face, and the noise of a real series: the file still passes."""
    volumes = [noisy(head(), level)] + [noisy(head(skin=skin, brain=0.35), level, k) for k in range(2, 8)] + [
        noisy(head(), level, 9)]
    own = deface.check_file(*dwi(tmp_path / 'a_dwi.nii.gz', volumes, [0] + [1000] * 6 + [5]), KEEP)
    assert own['passed'] and own['volumes'] == 8


@pytest.mark.parametrize('moved, at', [(4, 4), (7, 7)])
def test_one_moved_volume_fails_the_file(tmp_path, moved, at):
    """A high b-value volume (4) and a late b0 (7), each moved 18 mm back, out from under the mask."""
    bvals = [0] + [1000] * 6 + [0]
    volumes = []
    for k, b in enumerate(bvals):
        strength = {} if b == 0 else {'skin': 0.05, 'brain': 0.35}
        volumes.append(noisy(head((0, -18, 0) if k == moved else (0, 0, 0), **strength), 0.03, k))
    own = deface.check_file(*dwi(tmp_path / 'a_dwi.nii.gz', volumes, bvals), KEEP)
    assert not own['passed'] and own['worst_volume'] == at
    assert own['worst_shift_mm'] >= 15


def test_a_whole_shell_that_left_the_b0s_head_fails(tmp_path):
    volumes = [noisy(head(), 0.03)] + [noisy(head((0, -30, 0), skin=0.05, brain=0.35), 0.03, k) for k in range(2, 8)]
    assert not deface.check_file(*dwi(tmp_path / 'a_dwi.nii.gz', volumes, [0] + [1000] * 6), KEEP)['passed']


def test_a_volume_that_cannot_be_measured_fails_the_file(tmp_path):
    """Only noise, or nothing at all: no evidence, so no release."""
    for empty in (noisy(np.zeros(SHAPE), 0.05), np.zeros(SHAPE)):
        volumes = [noisy(head(), 0.03), noisy(head(skin=0.05, brain=0.35), 0.03, 2), empty]
        own = deface.check_file(*dwi(tmp_path / 'a_dwi.nii.gz', volumes, [0, 1000, 1000]), KEEP)
        assert not own['passed'] and own['worst_volume'] == 2


def test_without_a_b_value_per_volume_every_volume_is_compared_strictly(tmp_path):
    volumes = [noisy(head(), 0.02), noisy(head(skin=0.0, brain=0.35), 0.02, 2)]
    f, path = dwi(tmp_path / 'a_dwi.nii.gz', volumes, [0, 1000])
    assert deface.check_file(f, path, KEEP)['passed']
    (tmp_path / 'a_dwi.bval').write_text('0')
    assert not deface.check_file(f, path, KEEP)['passed']


# ---- through the export ----------------------------------------------------------------------------------------------

def replace(root, path, data):
    """A published image replaced by another, with the visit's inventory following it."""
    sha_into_inventory(write(root / path, data))


def sha_into_inventory(target):
    folder = target.parents[1]
    inventory = json.loads((folder / '.inventory.json').read_text())
    for item in inventory['files']:
        if item['name'] == f'{target.parent.name}/{target.name}':
            raw = target.read_bytes()
            item.update(size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
    (folder / '.inventory.json').write_text(json.dumps(inventory))


class Seeing(ZeroBlock):
    """A registration that knows how each image was moved: {text in the image's name: the move}."""
    def __init__(self, moves):
        super().__init__()
        self.moves = moves

    def move(self, image):
        return next((m for text, m in self.moves.items() if text in Path(image).name), (0, 0, 0))

    def _mask(self, image, work):
        out = Path(work) / 'seeing_mask.nii.gz'
        nib.save(nib.Nifti1Image((~face(self.move(image))).astype(np.uint8), nib.load(str(image)).affine), str(out))
        return out

    def template_mask(self, image, work):
        self.calls.append(('template', Path(image).name))
        return {'mask': self._mask(image, work), 'matrix': None}

    def rigid_mask(self, reference, registered, image, work):
        self.calls.append(('rigid', Path(image).name))
        world = np.eye(4)
        world[:3, 3] = np.subtract(self.move(image), self.move(reference))
        return self._mask(image, work), world


class Blind(Seeing):
    """One that says nothing moved, whatever did."""
    def __init__(self):
        super().__init__({})


@pytest.fixture
def heads(root, tmp_path, monkeypatch):
    """One subject's full visit (or susceptibility visit) with every image a head on one grid, some of them moved: a
    function (visit, {text in the name: move}, tools) that exports it defaced and returns the report folder."""
    monkeypatch.setattr(deface, 'missing', lambda: None)

    def export(visit, moves, tools, volumes=None):
        listing = tmp_path / 'ids.csv'
        listing.write_text('subject_id\n7701\n')
        for other in (root / 'sub-7701').glob('ses-*'):
            for image in sorted(other.rglob('*.nii.gz')):
                rel = image.relative_to(root).as_posix()
                move = next((m for text, m in moves.items() if text in image.name), (0, 0, 0))
                if image.name.endswith('_dwi.nii.gz'):
                    shown = volumes or [(0, 0, 0)] * 7
                    data = np.stack([noisy(head(m, *(() if k == 0 else (0.05, 0.35))), 0.02, k)
                                     for k, m in enumerate(shown)], axis=-1)
                elif '_part-phase_' in image.name:
                    data = np.random.default_rng(3).uniform(0, 4, SHAPE)  # no anatomy
                else:
                    data = noisy(head(move if visit in image.name else (0, 0, 0)), 0.02, len(image.name))
                replace(root, rel, data)
        monkeypatch.setattr(deface, 'tools', lambda stop, work: tools)
        assert run_export(tmp_path, root, '--deface', '--subjects', listing) == 0
        return reports(tmp_path)[0]
    return export


def rows_of(report, visit='ses-01'):
    return {r['export'].split('/')[-1].split(f'{visit}_')[1][:-7]: r for r in report_rows(report / 'defacing.csv')
            if f'/{visit}/' in r['export']}


def left_in(tmp_path, name):
    img = nib.load(str(tmp_path / 'out' / name))
    return np.asanyarray(img.dataobj)


BACK = (0, -15, 0)


def test_a_repositioned_head_on_a_shared_grid_gets_its_own_registration(heads, tmp_path, capsys):
    """The audit's fixture: the post-contrast T1 shares the T1's grid, and the head moved 15 mm back between them."""
    tools = Seeing({'ce-gadolinium_T1w': BACK})
    report = heads('20150310', {'ce-gadolinium_T1w': BACK}, tools)
    rows = rows_of(report)
    post, t1, flair = rows['ce-gadolinium_T1w'], rows['T1w'], rows['FLAIR']
    assert (t1['method'], t1['outcome'], t1['first_try']) == ('template', 'defaced', '')
    assert (flair['method'], flair['outcome'], flair['group']) == ('reference', 'defaced', t1['group'])
    assert (post['method'], post['outcome']) == ('rigid', 'defaced') and post['group'] != t1['group']
    assert post['first_try'].startswith('shared: head_moved (1') and post['image'] == post['export']
    assert post['displacement_mm'] == '15'
    data = left_in(tmp_path, 'sub-7701/ses-01/anat/sub-7701_ses-01_ce-gadolinium_T1w.nii.gz')
    assert not data[face(BACK)].any() and data[~face(BACK)].any()
    assert '1 registered alone, as the head had moved on a shared grid' in capsys.readouterr().out


def test_a_moved_head_never_passes_on_the_groups_mask(heads, tmp_path):
    """The registration says nothing moved: its mask is the group's again, the evidence says otherwise, and the file
    is left out. The others are released."""
    report = heads('20150310', {'ce-gadolinium_T1w': BACK}, Blind())
    rows = rows_of(report)
    post = rows['ce-gadolinium_T1w']
    assert post['outcome'] == 'registration_not_confirmed'
    assert post['first_try'].startswith('shared: head_moved')
    assert 'rigid: registration_not_confirmed' in post['first_try']
    assert not list((tmp_path / 'out').rglob('*ses-01_ce-gadolinium_T1w*'))
    assert rows['T1w']['outcome'] == rows['FLAIR']['outcome'] == 'defaced'


def test_a_4d_file_with_one_moved_volume_is_left_out_whole(heads, tmp_path):
    volumes = [(0, 0, 0)] * 7
    volumes[4] = (0, -18, 0)
    report = heads('20150310', {}, Seeing({}), volumes)
    row = rows_of(report)['dwi']
    assert (row['outcome'], row['volumes'], row['worst_volume']) == ('volume_check_failed', '7', '4')
    assert float(row['worst_shift_mm']) > 15
    assert not list((tmp_path / 'out').rglob('*ses-01_dwi*'))
    omitted = {r['export'].split('/')[-1]: r['reason'] for r in report_rows(report / 'omitted.csv')}
    assert omitted['sub-7701_ses-01_dwi.nii.gz'] == 'volume_check_failed'
    assert omitted['sub-7701_ses-01_acq-dwi_dir-j_epi.nii.gz'] == 'target_not_exported'
    other = rows_of(report, 'ses-01')['T1w']
    assert (other['outcome'], other['volumes'], other['worst_volume'], other['worst_shift_mm']) == ('defaced', '1',
                                                                                                  '0', '0')


@pytest.mark.parametrize('seeing', [True, False])
def test_a_phase_image_shares_its_magnitudes_mask_and_verdict(heads, tmp_path, seeing):
    tools = Seeing({'part-mag_T2starw': BACK}) if seeing else Blind()
    report = heads('20160415', {'part-mag_T2starw': BACK}, tools)
    rows = rows_of(report, 'ses-02')
    mag, phase = rows['acq-swi_part-mag_T2starw'], rows['acq-swi_part-phase_T2starw']
    assert mag['first_try'].startswith('shared: head_moved') and phase['group'] == mag['group']
    if seeing:
        assert mag['outcome'] == phase['outcome'] == 'defaced' and mag['method'] == phase['method'] == 'rigid'
        data = left_in(tmp_path, 'sub-7701/ses-02/anat/sub-7701_ses-02_acq-swi_part-phase_T2starw.nii.gz')
        assert not data[face(BACK)].any() and data[~face(BACK)].any()
    else:
        assert (mag['outcome'], phase['outcome']) == ('registration_not_confirmed', 'set_member_left_out')
        assert not list((tmp_path / 'out').rglob('*part-*'))


def test_a_phase_image_without_its_magnitude_on_the_grid_is_left_out(tmp_path):
    folder = tmp_path / 'visit'
    names = ['anat/a_T1w.nii.gz', 'anat/a_acq-swi_part-phase_T2starw.nii.gz']
    (folder / 'anat').mkdir(parents=True)
    files = []
    for name, role in zip(names, ('T1', 'SWI_PHASE')):
        write(folder / name, noisy(head(), 0.02))
        files.append({'export': name, 'data': {'path': name, 'role': role}, 'sidecar': {}})
    planned = {'visit': {'folder': folder}, 'folder': 'sub-001/ses-01/', 'files': files}
    groups, left = deface.plan(planned)
    assert not left
    import threading
    done, left, rows = deface.run_visit(planned, groups, Blind(), tmp_path / 'work', threading.Event())
    assert left == {names[1]: 'no_magnitude_partner'} and list(done) == [names[0]]


def test_the_checks_are_recorded():
    assert {k: v for k, v in deface.CHECKS.items() if k.startswith('own_')} == {
        'own_block_mm': 6.0, 'own_box_tail': 0.01, 'own_slice_tail': 0.03, 'own_shift_mm': 8.0, 'own_shell_mm': 5.0,
        'own_confirm_mm': 3.6, 'own_inside_mm': 5.0, 'own_front_mm': 5.0, 'own_min_signal_sd': 8.0}
    assert math.isclose(deface.CHECKS['max_displacement_mm'], 20.0)  # the registration checks are 0.18.0's

"""The image check of 0.31.0 (summarize.image_check): four numbers measured on each scan's image (noise, signal in
the air, the head at the image's edge, a dark slice), each scan compared with the scans of its type, 2D or 3D, and
field strength, and data/flagged_scans.csv, the sheet of the unusual ones for someone to look at. A flag is a warning
only: nothing else reads it.

Every image here is computed: a head (scalp, skull, brain, ventricles and a neck) in noisy air, with a fault added
where a test needs one. The measuring tests need numpy and skip without it; the tests of what summarize writes
without numpy run everywhere.
"""
import csv
import gzip
import json
import math
from pathlib import Path
import struct
import threading
import types

from pydicom.uid import generate_uid
import pytest

from mri_dicom_pipeline import config, runner
from mri_dicom_pipeline.summarize import image_check
from support import archive_objects, call, mr_series

from test_selection import COMMON, FLAIR, T1


@pytest.fixture(autouse=True)
def realistic_converter(monkeypatch):
    monkeypatch.setenv('FAKE_CONVERTER_DIMS', '1')


# ---- computed images -------------------------------------------------------------------------------------------------

CODES = {'u1': 2, 'i2': 4, 'i4': 8, 'f4': 16, 'f8': 64, 'u2': 512}


def write_volume(path, volume, voxel=(1.0, 1.0, 1.0), datatype='i2', endian='<', slope=0.0, inter=0.0, flip=(),
                 orientation=True, code=None, bitpix=None, cut=None):
    """A gzipped single-file NIfTI-1 image of a numpy array of three or four axes. The first three axes are R, A
    and S (an axis in flip runs the other way, as its sform says), the volume centred on 0; orientation False writes
    no sform and no qform (the voxel sizes alone). code and bitpix: another data type code and bit depth in the
    header; cut: write only this many bytes of the voxel data."""
    np = pytest.importorskip('numpy')
    for axis in flip:
        volume = np.flip(volume, axis)
    shape = volume.shape
    h = bytearray(352)
    struct.pack_into(endian + 'i', h, 0, 348)
    struct.pack_into(endian + '8h', h, 40, len(shape), *shape, *([1] * (7 - len(shape))))
    kind = np.dtype(datatype)
    struct.pack_into(endian + 'h', h, 70, CODES[datatype] if code is None else code)
    struct.pack_into(endian + 'h', h, 72, 8 * kind.itemsize if bitpix is None else bitpix)
    struct.pack_into(endian + '8f', h, 76, 1, *voxel, 1, 1, 1, 1)
    struct.pack_into(endian + 'f', h, 108, 352)
    struct.pack_into(endian + '2f', h, 112, slope, inter)
    h[123] = 2  # millimetres
    if orientation:
        struct.pack_into(endian + 'h', h, 254, 1)  # sform_code
        for axis in range(3):
            sign = -1 if axis in flip else 1
            row = [0.0, 0.0, 0.0, -sign * (shape[axis] - 1) / 2 * voxel[axis]]
            row[axis] = sign * voxel[axis]
            struct.pack_into(endian + '4f', h, 280 + 16 * axis, *row)
    h[344:348] = b'n+1\0'
    data = np.asarray(volume).astype(kind.newbyteorder(endian)).tobytes(order='F')
    with gzip.GzipFile(path, 'wb', mtime=0) as f:
        f.write(bytes(h) + (data if cut is None else data[:cut]))
    return path


def head(shape=(44, 56, 48), voxel=(4.0, 4.0, 4.0), up=0.0, forward=0.0):
    """A head on R, A, S axes, in mm around the image's middle: scalp (900), skull (80), brain (500, white matter 700),
    ventricles (150) and a neck that leaves through the inferior face (450). up and forward move it."""
    np = pytest.importorskip('numpy')
    x, y, z = np.meshgrid(*[(np.arange(n) - (n - 1) / 2) * v for n, v in zip(shape, voxel)], indexing='ij')
    y, z = y - forward, z - up
    r = np.sqrt((x / 70) ** 2 + (y / 88) ** 2 + (z / 80) ** 2)
    volume = np.zeros(shape, 'f4')
    volume[r < 1.0] = 900
    volume[r < 0.93] = 80
    volume[r < 0.87] = 500
    volume[np.sqrt((x / 45) ** 2 + (y / 60) ** 2 + (z / 50) ** 2) < 1] = 700
    volume[np.sqrt(((np.abs(x) - 12) / 8) ** 2 + (y / 25) ** 2 + ((z - 10) / 10) ** 2) < 1] = 150
    neck = (np.sqrt((x / 45) ** 2 + ((y + 15) / 50) ** 2) < 1) & (z < -55)
    volume[neck & (volume == 0)] = 450
    return volume


def noisy(volume, sigma=10.0, seed=1):
    """A magnitude image: the signal with Gaussian noise of sigma on its two channels."""
    np = pytest.importorskip('numpy')
    rng = np.random.default_rng(seed)
    return np.hypot(volume + rng.normal(0, sigma, volume.shape), rng.normal(0, sigma, volume.shape))


def numbers(tmp_path, volume, name='x.nii.gz', **how):
    return image_check.measure(write_volume(tmp_path / name, volume, **how))


# ---- the four numbers ------------------------------------------------------------------------------------------------

def test_a_clean_head_has_its_noise_no_signal_in_the_air_no_head_at_an_edge_and_no_dark_slice(tmp_path):
    """The numbers of a clean head: its signal over the air's noise (the head's mean, about 570, over sigma 10),
    about no signal in the air beyond noise, the head at no face but the inferior one, which is left out, and no
    slice much darker than its neighbours."""
    found = numbers(tmp_path, noisy(head()))
    assert found['not_measured'] == ''
    assert 45 < found['snr'] < 70
    assert abs(found['air_signal_pct']) < 0.1
    assert (found['edge_pct'], found['edge_side']) == (0.0, '')
    assert found['dark_slice_pct'] > 90


def test_more_noise_is_a_lower_snr_in_proportion(tmp_path):
    found = [numbers(tmp_path, noisy(head(), sigma))['snr'] for sigma in (5, 10, 20, 40)]
    assert found == sorted(found, reverse=True)
    for less, more in zip(found, found[1:]):
        assert 1.8 < less / more < 2.2  # twice the noise, half the number


def test_a_ghost_or_motion_puts_signal_in_the_air_and_leaves_the_noise_about_alone(tmp_path):
    """A ghost (a faint copy half the image away along the phase direction) and motion (phase errors on some of the
    lines of k-space) both raise the signal in the air, the more the stronger; the clean image stays at about 0."""
    np = pytest.importorskip('numpy')
    clean = head()
    ghosts = [numbers(tmp_path, noisy(clean + amp * np.roll(clean, clean.shape[1] // 2, axis=1)))['air_signal_pct']
              for amp in (0.0, 0.05, 0.1, 0.2)]
    assert abs(ghosts[0]) < 0.1 and ghosts == sorted(ghosts) and ghosts[2] > 1 and ghosts[3] > 3
    rng = np.random.default_rng(3)
    moved = []
    for strength in (0.0, 0.5, 1.0):
        k = np.fft.fft(clean, axis=1)
        phase = np.where(rng.random(clean.shape[1]) < 0.3, rng.normal(0, 1, clean.shape[1]), 0) * strength
        moved.append(numbers(tmp_path, noisy(np.abs(np.fft.ifft(k * np.exp(1j * phase)[None, :, None], axis=1))))
                     ['air_signal_pct'])
    assert abs(moved[0]) < 0.1 and moved[1] > 0.5 and moved[2] > moved[1]


def test_a_head_cut_off_by_the_edge_is_named_by_its_face_and_the_neck_is_not(tmp_path):
    """The head moved up until the image cuts it: the superior face's share grows. Moved forward: the anterior face.
    The neck always crosses the inferior face, which never counts, however the file stores its axes."""
    shares = [numbers(tmp_path, noisy(head(up=up))) for up in (0, 20, 40, 60)]
    assert [f['edge_side'] for f in shares] == ['', 'S', 'S', 'S']
    assert [f['edge_pct'] for f in shares] == sorted(f['edge_pct'] for f in shares) and shares[-1]['edge_pct'] > 30
    assert numbers(tmp_path, noisy(head(forward=40)))['edge_side'] == 'A'
    for flip in ((0,), (1,), (2,), (0, 1, 2)):  # the file's axes run the other way: the faces keep their names
        assert numbers(tmp_path, noisy(head(up=40)), flip=flip)['edge_side'] == 'S', flip
        assert numbers(tmp_path, noisy(head()), flip=flip)['edge_pct'] == 0.0, flip


def test_without_an_orientation_every_face_counts_and_is_named_by_its_axis(tmp_path):
    found = numbers(tmp_path, noisy(head()), orientation=False)
    assert found['edge_side'] == 'z-' and found['edge_pct'] > 5  # the neck's face: nothing says it is inferior


def test_a_dark_slice_is_found_with_its_number_and_a_falling_profile_is_not_one(tmp_path):
    """Slices run along the axis with the largest voxels. One slice at 40%: 40% of its neighbour, named from 1. The
    slices toward the top of the head get darker one after the other, and none is a dark slice."""
    volume = noisy(head((56, 56, 30), (3.0, 3.0, 5.0)))
    assert numbers(tmp_path, volume, voxel=(3.0, 3.0, 5.0))['dark_slice_pct'] > 90
    for factor in (0.7, 0.4, 0.0):
        dark = volume.copy()
        dark[:, :, 17] *= factor
        found = numbers(tmp_path, dark, voxel=(3.0, 3.0, 5.0))
        assert found['dark_slice'] == '18' and abs(found['dark_slice_pct'] - 100 * factor) < 5, factor
    sagittal = noisy(head((30, 56, 56), (5.0, 3.0, 3.0)))  # the slices along the first axis
    sagittal[11] *= 0.5
    found = numbers(tmp_path, sagittal, voxel=(5.0, 3.0, 3.0))
    assert found['dark_slice'] == '12' and 45 < found['dark_slice_pct'] < 55


def test_every_volume_of_a_4d_scan_is_read_for_dark_slices_and_the_first_for_the_rest(tmp_path):
    """A diffusion scan loses slices in its weighted volumes: the dark slice of the third volume is found and named
    volume:slice; the other numbers are the first volume's."""
    np = pytest.importorskip('numpy')
    first = noisy(head((56, 56, 30), (3.0, 3.0, 5.0)))
    series = np.stack([first, 0.3 * first, 0.3 * first, 0.3 * first], axis=3)
    series[:, :, 9, 2] *= 0.25
    found = numbers(tmp_path, series, voxel=(3.0, 3.0, 5.0))
    alone = numbers(tmp_path, first, voxel=(3.0, 3.0, 5.0))
    assert found['dark_slice'] == '3:10' and 20 < found['dark_slice_pct'] < 30
    assert all(found[name] == alone[name] for name in ('snr', 'air_signal_pct', 'edge_pct', 'edge_side'))


def test_an_image_whose_air_the_scanner_blanked_has_no_snr_and_the_other_numbers(tmp_path):
    np = pytest.importorskip('numpy')
    clean = head()
    found = numbers(tmp_path, np.where(clean > 0, noisy(clean), 0))
    assert found['snr'] is None and found['not_measured'] == ''
    assert found['air_signal_pct'] == 0.0 and found['edge_pct'] == 0.0 and found['dark_slice_pct'] > 90


@pytest.mark.parametrize('how', [dict(datatype='u2'), dict(datatype='f4'), dict(datatype='f8'),
                                 dict(endian='>'), dict(datatype='i4', endian='>'), dict(slope=2.0, inter=0.0)])
def test_the_numbers_do_not_depend_on_how_the_file_stores_its_voxels(tmp_path, how):
    """The same image as unsigned or floating point voxels, big-endian, or scaled by the header's slope: the same
    numbers as int16 (floating point voxels are not rounded, so they agree closely)."""
    volume = noisy(head()).round()
    plain = numbers(tmp_path, volume)
    found = numbers(tmp_path, volume, name='other.nii.gz', **how)
    for name in ('snr', 'air_signal_pct', 'edge_pct', 'dark_slice_pct'):
        assert found[name] == pytest.approx(plain[name], rel=1e-3, abs=1e-3), name


def test_the_headers_intercept_is_applied(tmp_path):
    """Voxels stored 1000 above their values, with scl_inter -1000: the numbers of the plain image."""
    volume = noisy(head()).round()
    plain = numbers(tmp_path, volume)
    found = numbers(tmp_path, volume + 1000, name='other.nii.gz', slope=1.0, inter=-1000.0)
    assert found == plain


@pytest.mark.parametrize('volume, how, reason', [
    ((10, 10, 10), {}, 'too_small'), ((64, 64, 2), {}, 'too_small'), ((64, 8, 8), {}, 'too_small'),
    ((32, 32, 8), dict(code=128, bitpix=24), 'not_an_intensity_image'),
    ((32, 32, 8), dict(code=32, bitpix=64), 'not_an_intensity_image'),
    ((32, 32, 8), dict(cut=1000), 'unreadable'), ((32, 32, 8), {}, 'blank')])
def test_a_scan_that_cant_be_measured_says_why_and_has_no_number(tmp_path, volume, how, reason):
    np = pytest.importorskip('numpy')
    found = numbers(tmp_path, np.zeros(volume, 'f4'), **how)
    assert found == {'snr': None, 'air_signal_pct': None, 'edge_pct': None, 'edge_side': '', 'dark_slice_pct': None,
                     'dark_slice': '', 'not_measured': reason}


def test_a_missing_file_and_a_file_that_is_no_nifti_are_not_measured(tmp_path):
    pytest.importorskip('numpy')
    assert image_check.measure(tmp_path / 'gone.nii.gz')['not_measured'] == 'missing'
    (tmp_path / 'text.nii.gz').write_text('no image')
    assert image_check.measure(tmp_path / 'text.nii.gz')['not_measured'] == 'unreadable'


# ---- what is unusual in its group --------------------------------------------------------------------------------

def scan(group='T1 3D 3 T', n=0, **values):
    found = {'subject': f'S{n:03d}', 'session': '20200101', 'day': 737425 + n, 'scan_type': group.split()[0],
             'mr_acq': '3D', 'field': 3.0, 'group': group, 'relpath': f'S{n:03d}/20200101/T1/x.nii.gz',
             'sha256': f'{n:064x}', 'snr': 50.0, 'air_signal_pct': 0.0, 'edge_pct': 0.0, 'edge_side': '',
             'dark_slice_pct': 98.0, 'dark_slice': '7', 'not_measured': ''}
    return dict(found, **values)


def group(n=20, **spread):
    """n scans of one group whose numbers differ a little, as a study's do."""
    return [scan(n=k, snr=50.0 + (k % 5), air_signal_pct=0.02 * (k % 4), edge_pct=float(k % 3),
                 dark_slice_pct=96.0 + (k % 4), **spread) for k in range(n)]


def test_a_scan_is_flagged_on_its_bad_side_only_and_says_why():
    """One scan with each fault among 20: flagged with the flag's name and a reason with its number and the group's
    typical one. The same distance on the good side (a higher snr, less signal in the air) flags nothing."""
    scans = group() + [scan(n=30, snr=12.0), scan(n=31, air_signal_pct=2.5), scan(n=32, edge_pct=35.0, edge_side='S'),
                       scan(n=33, dark_slice_pct=41.0, dark_slice='3:14'),
                       scan(n=34, snr=200.0, air_signal_pct=-2.5, dark_slice_pct=100.0)]
    sizes = image_check.flag(scans)
    assert sizes == {'T1 3D 3 T': 25}
    flagged = {s['subject']: (s['flags'], s['why']) for s in scans if s['flags']}
    assert flagged == {
        'S030': (['noise'], ['signal to noise 12.0 (typical 52.0)']),
        'S031': (['ghosting_or_motion'], ["signal in the air 2.5% of the head's (typical 0.0%)"]),
        'S032': (['head_at_edge'], ['head covers 35% of the S face (typical 1%)']),
        'S033': (['dark_slice'], ['slice 3:14 at 41% of its neighbour (typical 98%)'])}
    assert all(s['compared'] and s['group_scans'] == 25 for s in scans)
    worst = {s['subject']: s['most_unusual'] for s in scans}
    assert worst['S030'] > 3.5 and worst['S034'] < 0 and max(worst, key=worst.get) in flagged
    assert all(distance < 3.5 for subject, distance in worst.items() if subject not in flagged)


def test_a_scan_with_two_faults_has_both_flags_in_the_measures_order():
    scans = group() + [scan(n=30, dark_slice_pct=30.0, snr=10.0)]
    image_check.flag(scans)
    assert scans[-1]['flags'] == ['noise', 'dark_slice'] and len(scans[-1]['why']) == 2


def test_scans_are_compared_within_their_group_only():
    """A 2D group with a third of the 3D group's snr: none of its scans is flagged, though each would be among the
    3D scans; and a scan is flagged in its own group for a number that is ordinary in the other."""
    low = [dict(s, group='T1 2D 3 T', mr_acq='2D', snr=s['snr'] / 3) for s in group()]
    scans = group() + low + [scan(n=40, snr=17.0)]
    image_check.flag(scans)
    assert [s['subject'] for s in scans if s['flags']] == ['S040']
    assert image_check.group_of('T1', '3D', 3.0) == 'T1 3D 3 T'
    assert image_check.group_of('T2', '2D', 1.5) == 'T2 2D 1.5 T'
    assert image_check.group_of('DWI', '', None) == 'DWI unknown unknown field'
    assert image_check.group_of('T1', '3D', 2.89) == 'T1 3D 3 T'  # the field as summarize labels it


def test_a_group_of_fewer_than_ten_measured_scans_is_listed_and_never_flagged():
    scans = group(8) + [scan(n=30, snr=5.0, dark_slice_pct=10.0)]
    scans += [scan(n=40 + k, not_measured='too_small', snr=None, air_signal_pct=None, edge_pct=None,
                   dark_slice_pct=None) for k in range(5)]  # not measured: they don't fill the group
    sizes = image_check.flag(scans)
    assert sizes == {'T1 3D 3 T': 9}
    assert not any(s['flags'] or s['compared'] for s in scans) and all(s['most_unusual'] is None for s in scans)
    image_check.flag(scans + [scan(n=50)])
    assert scans[8]['flags'] == ['noise', 'dark_slice'] and scans[8]['compared']  # the tenth scan: compared


def test_a_small_difference_is_not_flagged_however_alike_the_group_is():
    """A group whose scans all have the same numbers: a scan a little off is many robust standard deviations away,
    and still not flagged below the measure's least difference; past the least difference it is."""
    same = [scan(n=k) for k in range(20)]
    near = [scan(n=30, snr=40.0), scan(n=31, air_signal_pct=0.25), scan(n=32, edge_pct=9.0, edge_side='S'),
            scan(n=33, dark_slice_pct=89.0)]
    image_check.flag(same + near)
    assert not any(s['flags'] for s in same + near) and all(2.5 < s['most_unusual'] < 3.5 for s in near)
    far = [scan(n=30, snr=37.0), scan(n=31, air_signal_pct=0.35), scan(n=32, edge_pct=11.0, edge_side='S'),
           scan(n=33, dark_slice_pct=87.0)]
    image_check.flag(same + far)
    assert [s['flags'] for s in far] == [['noise'], ['ghosting_or_motion'], ['head_at_edge'], ['dark_slice']]


def test_a_group_whose_numbers_vary_widely_flags_only_what_is_far_outside_it():
    """The limit is in the group's own spread: in a group whose snr runs from 20 to 78, a scan at 18 is ordinary and
    one at 4 is not."""
    wide = [scan(n=k, snr=20.0 + 2 * k) for k in range(30)]
    scans = wide + [scan(n=40, snr=18.0), scan(n=41, snr=4.0)]
    image_check.flag(scans)
    assert [s['subject'] for s in scans if s['flags']] == ['S041']


def test_a_number_a_scan_lacks_is_not_compared_and_the_others_are():
    """A scan with blanked air has no snr: it is compared on its other numbers."""
    scans = group() + [scan(n=30, snr=None, dark_slice_pct=30.0)]
    image_check.flag(scans)
    assert scans[-1]['flags'] == ['dark_slice']


def test_the_limits_are_the_ones_the_guide_states():
    assert (image_check.MIN_GROUP, image_check.Z_LIMIT) == (10, 3.5)
    assert image_check.LEAST == {'snr': 0.25, 'air_signal_pct': 0.3, 'edge_pct': 10.0, 'dark_slice_pct': 10.0}
    assert image_check.MEASURED == ('T1', 'T1_POST', 'T2', 'FLAIR', 'DWI', 'SWI', 'GRE')
    assert image_check.FLAGS == ('noise', 'ghosting_or_motion', 'head_at_edge', 'dark_slice')


# ---- the pass over a study and its cache -----------------------------------------------------------------------------

def visit(subject, day, units):
    return {'subject': subject, 'session': '20200101', 'day': day, 'modalities': units}


def study_folder(tmp_path, n=12):
    """A NIfTI root with n subjects' 3D T1 at 3 T, the last one four times as noisy, a QSM map and a localizer:
    (config, visits)."""
    niftis = tmp_path / 'Niftis'
    visits = []
    for k in range(n):
        folder = niftis / f'S{k:03d}/20200101/T1'
        folder.mkdir(parents=True)
        write_volume(folder / 'a.nii.gz', noisy(head(), 40.0 if k == n - 1 else 10.0, seed=k))
        unit = {'acq': '3D', 'field': 3.0, 'relpath': f'S{k:03d}/20200101/T1/a.nii.gz', 'sha256': f'{k:064x}'}
        other = {'acq': '3D', 'field': 3.0, 'relpath': f'S{k:03d}/20200101/QSM/q.nii.gz', 'sha256': 'f' * 64}
        visits.append(visit(f'S{k:03d}', 737425 + k, {'T1': [unit], 'QSM': [other], 'LOCALIZER': [other]}))
    cfg = types.SimpleNamespace(niftis=niftis, reports=tmp_path / 'Reports', workers=2, dry_run=False,
                                image_check=True)
    return cfg, visits


def test_a_study_is_measured_once_and_read_from_the_cache_after(tmp_path, monkeypatch):
    """The first run measures every T1 (the QSM maps and localizers are not checked) and flags the noisy one; the
    second measures nothing and gives the same result; a scan whose SHA-256 changed is measured again, alone; a cache
    of another revision is not used; the cache holds numbers only, a file per upload."""
    pytest.importorskip('numpy')
    cfg, visits = study_folder(tmp_path)
    first = image_check.run(cfg, visits)
    assert first['skip'] == '' and first['fresh'] == 12 and len(first['scans']) == 12
    assert [s['subject'] for s in first['scans'] if s['flags']] == ['S011']
    assert first['counts'] == {'scans': 12, 'measured': 12, 'flagged': 1, 'groups': 1, 'small_groups': 0,
                               'small_scans': 0, 'not_measured': {},
                               'flags': {'noise': 1, 'ghosting_or_motion': 0, 'head_at_edge': 0, 'dark_slice': 0}}
    files = sorted(p.relative_to(cfg.reports).as_posix() for p in cfg.reports.rglob('*') if p.is_file())
    assert files == [f'.image_check_cache/S{k:03d}/20200101.json' for k in range(12)]
    cached = json.loads((cfg.reports / files[0]).read_text())
    assert cached == {'revision': image_check.REVISION, 'scans': {'S000/20200101/T1/a.nii.gz': {
        'sha256': '0' * 64, 'not_measured': '', **{k: first['scans'][0][k] for k in image_check.NUMBERS}}}}

    measured = []
    real = image_check.measure
    monkeypatch.setattr(image_check, 'measure', lambda path: measured.append(Path(path).parts[-4]) or real(path))
    second = image_check.run(cfg, visits)
    assert measured == [] and second['fresh'] == 0
    assert second['scans'] == first['scans'] and second['counts'] == first['counts']

    visits[3]['modalities']['T1'][0]['sha256'] = 'a' * 64  # a new conversion of this scan
    assert image_check.run(cfg, visits)['fresh'] == 1 and measured == ['S003']
    monkeypatch.setattr(image_check, 'REVISION', image_check.REVISION + 1)
    assert image_check.run(cfg, visits)['fresh'] == 12


def test_the_cache_has_a_file_per_upload_also_for_a_scan_in_partial_coverage(tmp_path):
    reports = tmp_path / 'Reports'
    here = reports / '.image_check_cache/S001/20200101_2.json'
    assert image_check._cache_path(reports, 'Subjects/S001/20200101_2/T1/a.nii.gz') == here
    assert image_check._cache_path(reports, 'Subjects/S001/20200101_2/partial_coverage/T2/b.nii.gz') == here
    assert image_check._cache_path(reports, 'S001/20200101_2/T1/a.nii.gz') == here
    for other in ('a.nii.gz', 'T1/a.nii.gz', 'S001/T1/a.nii.gz', '../S001/T1/a.nii.gz', 'S001/../T1/a.nii.gz'):
        assert image_check._cache_path(reports, other) is None, other


def test_a_scan_that_is_missing_now_is_not_kept_in_the_cache(tmp_path):
    """A file that is missing is listed as not measured and counted; once it is there, the next run measures it."""
    pytest.importorskip('numpy')
    cfg, visits = study_folder(tmp_path)
    path = cfg.niftis / 'S002/20200101/T1/a.nii.gz'
    data = path.read_bytes()
    path.unlink()
    found = image_check.run(cfg, visits)
    assert found['counts']['not_measured'] == {'missing': 1} and found['counts']['measured'] == 11
    assert not (cfg.reports / '.image_check_cache/S002/20200101.json').exists()
    path.write_bytes(data)
    again = image_check.run(cfg, visits)
    assert again['fresh'] == 1 and again['counts']['measured'] == 12


def test_a_stop_measures_no_further_scan_and_keeps_what_was_measured(tmp_path, monkeypatch):
    pytest.importorskip('numpy')
    cfg, visits = study_folder(tmp_path)
    cfg.workers = 1
    stop = threading.Event()
    real = image_check.measure
    done = []

    def measure(path):
        done.append(path)
        if len(done) == 3:
            stop.set()
        return real(path)

    monkeypatch.setattr(image_check, 'measure', measure)
    found = image_check.run(cfg, visits, stop)
    assert found['skip'] == 'stopped' and found['scans'] == [] and len(done) == 3
    assert len(list((cfg.reports / '.image_check_cache').rglob('*.json'))) == 3
    monkeypatch.setattr(image_check, 'measure', real)
    assert image_check.run(cfg, visits)['fresh'] == 9


def test_the_check_is_skipped_on_a_dry_run_when_switched_off_and_without_numpy(tmp_path, monkeypatch):
    """Each skip reads nothing and writes nothing, and says why."""
    cfg = types.SimpleNamespace(niftis=tmp_path / 'Niftis', reports=tmp_path / 'Reports', workers=1, dry_run=True,
                                image_check=True)
    visits = [visit('S001', 737425, {'T1': [{'acq': '3D', 'field': 3.0, 'relpath': 'S001/20200101/T1/a.nii.gz',
                                             'sha256': '0' * 64}]})]
    assert image_check.run(cfg, visits) == {'skip': 'dry run', 'scans': [], 'counts': None, 'fresh': 0}
    cfg.dry_run, cfg.image_check = False, False
    assert image_check.run(cfg, visits)['skip'] == '--no-image-check'
    cfg.image_check = True
    monkeypatch.setattr(image_check, 'available', lambda: False)
    assert image_check.run(cfg, visits)['skip'] == \
        'numpy is not installed: install mri-dicom-pipeline[image-check]'
    assert not (tmp_path / 'Reports').exists()
    lines = image_check.summary_lines(image_check.run(cfg, visits), lambda label, text: [f'{label}|{text}'])
    assert lines == ['', 'Image check: not run (numpy is not installed: install mri-dicom-pipeline[image-check])']


# ---- summarize, from the uploads to the sheet ------------------------------------------------------------------------

FAULTS = {'S003': 'noisy', 'S005': 'ghost', 'S007': 'top', 'S009': 'dark_slice'}
SUBJECTS = [f'S{k:03d}' for k in range(1, 13)]
BLOCK = """
Image check, 14 scans measured
  flagged         4 scans to look at: noise 1, ghosting or motion 1, head at the image edge 1, dark slice 1; a flag is
                  a warning only: nothing is chosen or left out
  compared        1 group of scan type, 2D or 3D and field strength; 2 scans in 1 group of fewer than 10 not compared
  not measured    1 scan: 1 too small
  files           the flagged scans in data/flagged_scans.csv, every scan's numbers in data/image_measures.csv
"""


def checked_project(tmp_path, converter, monkeypatch):
    """Twelve subjects with a session each: a 3D T1 of 32 x 32 x 20 voxels of 6 mm, a ball in noisy air
    (FAKE_CONVERTER_HEAD), four of them with a fault (FAULTS); S001 and S002 also a 3D FLAIR (a group of two); S001 a
    T1 of 10 x 10 x 10 voxels, too small to measure, on another date."""
    monkeypatch.setenv('FAKE_CONVERTER_HEAD', '1')
    monkeypatch.setenv('FAKE_CONVERTER_GEOMETRY', '6')
    project = tmp_path / 'checked'
    project.mkdir()
    (project / 'sessions.csv').write_text('subject_id,scan_date\n' + ''.join(
        f'{s},{k + 1:02d}/15/2020\n' for k, s in enumerate(SUBJECTS)) + 'S001,01/15/2021\n')

    def series(study, number, description, fields, day, size=32, slices=20, fault=''):
        f = dict(COMMON, AcquisitionMatrix=[0, size, size, 0], FrameOfReferenceUID=generate_uid(),
                 AcquisitionTime='100500', SeriesTime='100500', StudyDate=day, **fields)
        if fault:
            f['ImageComments'] = json.dumps({'image': fault})
        return mr_series(tmp_path, slices=slices, study=study, fields=f, description=description,
                         series_number=number, rows=size, columns=size)[1]

    for k, subject in enumerate(SUBJECTS):
        study, day = generate_uid(), f'2020{k + 1:02d}15'
        objects = series(study, 3, 'SAG 3D T1 BRAVO', T1, day, fault=FAULTS.get(subject, ''))
        if subject in ('S001', 'S002'):
            objects += series(study, 5, 'SAG 3D FLAIR', FLAIR, day)
        archive_objects(project, f'{subject}_{day}.zip', objects)
    archive_objects(project, 'S001_20210115.zip', series(generate_uid(), 3, 'SAG 3D T1 BRAVO', T1, '20210115',
                                                         size=10, slices=10))
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0
    return project


def read_csv(path):
    with Path(path).open(newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f))


def test_summarize_writes_the_sheet_of_flagged_scans_and_every_scans_numbers(tmp_path, converter, monkeypatch,
                                                                             capsys):
    """summarize on the master data: data/flagged_scans.csv lists exactly the four T1 scans with a fault, each with
    its flag, the reason in words and its NIfTI path; data/image_measures.csv every checked scan with its numbers;
    summary.txt and the console the Image check block, counts only (no subject ID, date or path); criteria.json the
    limits. Nothing else changes: the flagged scans are counted like the others. The second run measures nothing."""
    pytest.importorskip('numpy')
    project = checked_project(tmp_path, converter, monkeypatch)
    capsys.readouterr()
    assert runner.main('summarize', ['--project-root', str(project), '--no-plots']) == 0
    out = capsys.readouterr().out
    folder, = (project / 'Reports/summary').iterdir()
    flagged = read_csv(folder / 'data/flagged_scans.csv')
    assert list(flagged[0]) == image_check.FLAGGED_FIELDS
    assert [(r['subject_id'], r['session'], r['date'], r['scan_type'], r['flags'], r['group'], r['group_scans'])
            for r in flagged] == [
        ('S003', '20200315', '2020-03-15', 'T1', 'noise', 'T1 3D 3 T', '12'),
        ('S005', '20200515', '2020-05-15', 'T1', 'ghosting_or_motion', 'T1 3D 3 T', '12'),
        ('S007', '20200715', '2020-07-15', 'T1', 'head_at_edge', 'T1 3D 3 T', '12'),
        ('S009', '20200915', '2020-09-15', 'T1', 'dark_slice', 'T1 3D 3 T', '12')]
    why = [r['why'] for r in flagged]
    assert why[0].startswith('signal to noise ') and why[1].startswith('signal in the air ')
    assert why[2].startswith('head covers ') and ' of the S face ' in why[2]
    assert why[3].startswith('slice 11 at ')
    assert all(float(r['most_unusual']) > 3.5 for r in flagged)
    for r in flagged:  # the path leads to the image
        assert (project / 'Niftis' / r['source']).is_file() and r['source'].startswith(f"Subjects/{r['subject_id']}/")

    measures = read_csv(folder / 'data/image_measures.csv')
    assert list(measures[0]) == image_check.MEASURE_FIELDS
    assert [(r['subject_id'], r['session'], r['scan_type'], r['group'], r['group_scans'], r['compared'],
             r['not_measured']) for r in measures] == sorted(
        [(s, f'2020{k + 1:02d}15', 'T1', 'T1 3D 3 T', '12', 'true', '') for k, s in enumerate(SUBJECTS)]
        + [(s, f'2020{k + 1:02d}15', 'FLAIR', 'FLAIR 3D 3 T', '2', 'false', '') for k, s in enumerate(SUBJECTS[:2])]
        + [('S001', '20210115', 'T1', 'T1 3D 3 T', '12', 'false', 'too_small')])
    t1 = {r['subject_id']: r for r in measures if r['scan_type'] == 'T1' and not r['not_measured']}
    assert {s: r['flags'] for s, r in t1.items() if r['flags']} == {
        'S003': 'noise', 'S005': 'ghosting_or_motion', 'S007': 'head_at_edge', 'S009': 'dark_slice'}
    clean = [r for s, r in t1.items() if s not in FAULTS]
    assert all(40 < float(r['snr']) < 60 and abs(float(r['air_signal_pct'])) < 0.2 and r['edge_pct'] == '0.0'
               and r['edge_side'] == '' and float(r['dark_slice_pct']) > 90 for r in clean)
    assert float(t1['S003']['snr']) < 15 and float(t1['S005']['air_signal_pct']) > 1
    assert t1['S007']['edge_side'] == 'S' and float(t1['S007']['edge_pct']) > 10
    assert t1['S009']['dark_slice'] == '11' and float(t1['S009']['dark_slice_pct']) < 40
    assert all(r['mr_acq'] == '3D' and r['field_t'] == '3' for r in measures)
    small, = [r for r in measures if r['not_measured']]
    assert all(small[name] == '' for name in (*image_check.NUMBERS, 'flags', 'most_unusual'))

    text = (folder / 'summary.txt').read_text(encoding='utf-8')
    assert BLOCK in text and BLOCK in out
    for where in (text, out, (folder / 'criteria.json').read_text()):  # counts only outside data/
        assert not [s for s in SUBJECTS if s in where] and 'nii.gz' not in where and '2020-0' not in where
    criteria = json.loads((folder / 'criteria.json').read_text())
    assert criteria['image_check'] == dict(image_check.criteria(), ran=True, not_run='')
    assert {'data/flagged_scans.csv', 'data/image_measures.csv'} <= set(criteria['data']['files'])
    # a warning only: every session and every T1 is counted as before
    assert '\nSessions, 13 of 12 subjects\n' in text and '\nT1, 13 sessions (100%)\n' in text
    scans = read_csv(folder / 'data/scans.csv')
    assert all(r['counted'] == 'true' for r in scans) and len(scans) == 15

    cache = sorted(p.relative_to(project / 'Reports/.image_check_cache').as_posix()
                   for p in (project / 'Reports/.image_check_cache').rglob('*.json'))
    assert cache == sorted([f'{s}/2020{k + 1:02d}15.json' for k, s in enumerate(SUBJECTS)] + ['S001/20210115.json'])
    monkeypatch.setattr(image_check, 'measure', lambda path: pytest.fail('measured again'))
    assert runner.main('summarize', ['--project-root', str(project), '--no-plots']) == 0
    second = sorted((project / 'Reports/summary').iterdir())[-1]
    for name in ('flagged_scans.csv', 'image_measures.csv'):
        assert (second / 'data' / name).read_bytes() == (folder / 'data' / name).read_bytes()


def test_summarize_without_the_check_writes_the_two_headers_and_says_why(tmp_path, converter, monkeypatch, capsys):
    """--no-image-check, a dry run and a machine without numpy: no image is read and no cache is written; the two
    files have their header only (a dry run writes no file), and the block says why the check did not run."""
    project = checked_project(tmp_path, converter, monkeypatch)
    monkeypatch.setattr(image_check, 'measure', lambda path: pytest.fail('an image was read'))
    capsys.readouterr()
    assert runner.main('summarize', ['--project-root', str(project), '--no-plots', '--no-image-check']) == 0
    assert '\nImage check: not run (--no-image-check)\n' in capsys.readouterr().out
    folder, = (project / 'Reports/summary').iterdir()
    assert (folder / 'data/flagged_scans.csv').read_text() == ','.join(image_check.FLAGGED_FIELDS) + '\n'
    assert (folder / 'data/image_measures.csv').read_text() == ','.join(image_check.MEASURE_FIELDS) + '\n'
    criteria = json.loads((folder / 'criteria.json').read_text())
    assert (criteria['image_check']['ran'], criteria['image_check']['not_run']) == (False, '--no-image-check')

    assert runner.main('summarize', ['--project-root', str(project), '--no-plots', '--dry-run']) == 0
    assert '\nImage check: not run (dry run)\n' in capsys.readouterr().out

    monkeypatch.setattr(image_check, 'available', lambda: False)
    assert runner.main('summarize', ['--project-root', str(project), '--no-plots']) == 0
    assert '\nImage check: not run (numpy is not installed: install mri-dicom-pipeline[image-check])\n' in \
        capsys.readouterr().out
    assert len(list((project / 'Reports/summary').iterdir())) == 2
    assert not (project / 'Reports/.image_check_cache').exists()


def test_the_options_of_the_check(tmp_path, monkeypatch):
    """--workers: min(4, SLURM_CPUS_PER_TASK), or 1 outside Slurm, at least 1 and no more than Slurm allocated; a
    select folder is not checked, so --no-image-check and --workers are refused with --output-root; the summary root
    can't be the check's cache."""
    def configured(*argv):
        return config.configure(config.config_parser('summarize').parse_args(
            ['--project-root', str(tmp_path), *argv]), 'summarize')

    monkeypatch.delenv('SLURM_CPUS_PER_TASK', raising=False)
    assert (configured().workers, configured().image_check) == (1, True)
    assert configured('--workers', '3', '--no-image-check').workers == 3
    assert configured('--no-image-check').image_check is False
    monkeypatch.setenv('SLURM_CPUS_PER_TASK', '8')
    assert configured().workers == 4
    with pytest.raises(ValueError, match='--workers exceeds SLURM_CPUS_PER_TASK'):
        configured('--workers', '9')
    with pytest.raises(ValueError, match='--workers must be 1 or more'):
        configured('--workers', '0')
    for option in (['--no-image-check'], ['--workers', '2']):
        with pytest.raises(ValueError, match=f'{option[0]} is for the master data'):
            configured('--output-root', str(tmp_path / 'Selected'), *option)
    with pytest.raises(ValueError, match='overlaps'):
        configured('--summary-root', str(tmp_path / 'Reports/.image_check_cache/x'))


def test_the_sizes_of_a_typical_scan_are_measured_in_about_a_second(tmp_path):
    """A 1 mm 3D scan of 176 x 256 x 256 voxels: one pass, well under ten seconds on any machine (about half a second
    on a laptop), so a first run on a study takes minutes per hundred sessions, not hours."""
    import time
    np = pytest.importorskip('numpy')
    volume = np.repeat(np.repeat(np.repeat(noisy(head()), 4, axis=0), 4, axis=1), 4, axis=2)[:, :224, :192]
    path = write_volume(tmp_path / 'big.nii.gz', volume, voxel=(1.0, 1.0, 1.0))
    started = time.monotonic()
    found = image_check.measure(path)
    assert time.monotonic() - started < 10 and found['not_measured'] == '' and found['snr'] > 20
    assert math.isfinite(found['air_signal_pct'])

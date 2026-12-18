"""Brain coverage at conversion (0.29.0): scans that don't cover the whole brain go to partial_coverage/<TYPE>/.

Synthetic headers and synthetic exams only; every code, date and description is made up. The end-to-end tests run the
fake converter with FAKE_CONVERTER_AFFINE, so each NIfTI's grid is its DICOM series' grid: a whole-brain 3D T1
(256 x 256 x 120 mm), a whole-brain axial T2 (240 x 240 x 120 mm), a localizer and a coronal orbit T1 FS of 18
slices of 3 mm (160 x 54 x 160 mm) with an _Eq_ copy.
"""
import csv
import io
import json
import math
from pathlib import Path
import struct

from pydicom.uid import generate_uid
import pytest

from mri_dicom_pipeline import convert, coverage, fsutil, nifti, receipts, runner, scan_info
from mri_dicom_pipeline.export import source as export_source
from support import archive_objects, call, dicom_bytes, write_nifti
from test_export import run_export
from test_selection import COMMON, T1, T2, digest, old_release, rows, run_release

FOLDER = Path('Niftis/Subjects/S001/20260725')
RELEASE_0_28_0 = 'c28896e'  # main after PR #37, merged with a merge commit
OWNERS_ASSESSED = {'T1', 'T1_POST', 'FLAIR', 'T2', 'DWI', 'SWI', 'SWI_PHASE', 'ADC', 'EADC', 'QSM', 'GRE'}
NEVER_ASSESSED = ['LOCALIZER', 'MRA', 'MRV', 'PERFUSION', 'SWI_MINIP', 'OTHER', '', 'PD']
ORBIT_T1 = {'MRAcquisitionType': '2D', 'ScanningSequence': ['SE'], 'RepetitionTime': 500.0, 'EchoTime': 10.0,
            'FlipAngle': 90.0}
AXIAL = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0))
CORONAL = ((1.0, 0.0, 0.0), (0.0, 0.0, -1.0))  # rows along x, columns down the head: slices along +y
ORBIT_BLOCK = {'revision': 1, 'grid': 'sform', 'coverage_mm': [160.0, 54.0, 160.0], 'slice_plane': 'coronal',
               'obliquity_deg': 0.0, 'fov_mm': [160.0, 160.0], 'reference_fraction': [1.0, 0.32, 1.0],
               'partial': True, 'reasons': ['AP 54 mm < 120', 'AP 32% of T1 < 60%'],
               'clues': ['fat_sat_name', 'orbit_name', 'small_fov']}
ORBIT_CELLS = {'coverage_mm': '160 × 54 × 160', 'slice_plane': 'coronal', 'fov_mm': '160 × 160',
               't1_fraction': '1.00 × 0.32 × 1.00', 'partial_coverage': 'AP 54 mm < 120; AP 32% of T1 < 60%',
               'coverage_clues': 'fat_sat_name; orbit_name; small_fov'}


# ---- synthetic headers ---------------------------------------------------------------------------------------------

def header(sizes, columns, origin=(0.0, 0.0, 0.0), *, form='sform', pixdim=None, units=2, quatern=(0.0, 0.0, 0.0),
           extra_dims=()):
    """A NIfTI-1 header as nifti.read_header returns it. columns: each voxel axis's step in world space (RAS, mm)."""
    dims = (*sizes, *extra_dims)
    h = bytearray(352)
    struct.pack_into('<i', h, 0, 348)
    struct.pack_into('<8h', h, 40, len(dims), *dims, *([1] * (7 - len(dims))))
    struct.pack_into('<hh', h, 70, 4, 16)
    zooms = pixdim if pixdim is not None else [math.sqrt(sum(x * x for x in c)) for c in columns]
    struct.pack_into('<8f', h, 76, 1.0, *zooms, 1, 1, 1, 1)
    struct.pack_into('<f', h, 108, 352)
    h[123] = units
    if form == 'sform':
        struct.pack_into('<h', h, 254, 1)
        for r in range(3):
            struct.pack_into('<4f', h, 280 + 16 * r, *(columns[c][r] for c in range(3)), origin[r])
    elif form == 'qform':
        struct.pack_into('<h', h, 252, 1)
        struct.pack_into('<6f', h, 256, *quatern, *origin)
    h[344:348] = b'n+1\0'
    return nifti.read_header(io.BytesIO(bytes(h)))


def box(lr, ap, si, voxel=(1.0, 1.0, 1.0), centre=(0.0, 0.0, 0.0), extra_dims=()):
    """An axis-aligned volume of the given lengths (mm), its box centred on centre."""
    sizes = [round(length / v) for length, v in zip((lr, ap, si), voxel)]
    origin = [c - n * v / 2 + v / 2 for c, n, v in zip(centre, sizes, voxel)]
    return header(sizes, [[voxel[c] if r == c else 0.0 for r in range(3)] for c in range(3)], origin,
                  extra_dims=extra_dims)


def volume(head, scan_type='T2', **sidecar):
    return {'header': head, 'scan_type': scan_type, 'sidecar': sidecar}


def t1_3d(head):
    return volume(head, 'T1', MRAcquisitionType='3D')


def one(head, scan_type='T2', **sidecar):
    return coverage.assess({'x': volume(head, scan_type, **sidecar)})['x']


# ---- measuring -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('sizes, columns, lengths, plane, fov', [
    ((200, 220, 30), [[-1, 0, 0], [0, -1, 0], [0, 0, 4]], [200, 220, 120], 'axial', [200, 220]),
    ((160, 160, 18), [[1, 0, 0], [0, 0, 1], [0, 3, 0]], [160, 54, 160], 'coronal', [160, 160]),
    ((256, 256, 150), [[0, 1, 0], [0, 0, 1], [1.2, 0, 0]], [180, 256, 256], 'sagittal', [256, 256]),
    ((176, 240, 256), [[0, 0, 1], [0, -1, 0], [1, 0, 0]], [256, 240, 176], 'sagittal', [240, 176]),
], ids=['axial', 'coronal', 'sagittal', 'isotropic_3d'])
def test_each_plane_is_measured_along_its_own_axes(sizes, columns, lengths, plane, fov):
    m = coverage.measure(header(sizes, columns))
    assert [m['coverage_mm'][w] for w in coverage.AXES] == lengths
    assert (m['slice_plane'], m['fov_mm'], m['obliquity_deg'], m['grid']) == (plane, fov, 0.0, 'sform')


def test_an_oblique_slab_is_measured_across_its_own_thickness():
    def slab(degrees):
        a = math.radians(degrees)
        return header((200, 200, 10),
                      [[1, 0, 0], [0, math.cos(a), math.sin(a)], [0, -3 * math.sin(a), 3 * math.cos(a)]])
    m = coverage.measure(slab(20))
    # Across its own thickness (30 mm), not its height in the scanner (about 96 mm).
    assert m['coverage_mm'] == {'LR': 200.0, 'AP': 200.0, 'SI': 30.0}
    assert (m['slice_plane'], m['obliquity_deg']) == ('axial', 20.0)
    block = one(slab(20))
    assert block['reasons'] == ['SI 30 mm < 90'] and block['partial'] is True
    assert coverage.cells(block)['slice_plane'] == 'axial oblique 20°'
    assert coverage.cells(one(slab(9)))['slice_plane'] == 'axial'


def test_qform_pixdim_4d_and_units():
    half = math.sqrt(0.5)  # 90 degrees about LR: j points up the head, k to the back
    q = coverage.measure(header((160, 160, 18), None, form='qform', pixdim=(1, 1, 3), quatern=(half, 0, 0)))
    assert (q['coverage_mm'], q['slice_plane'], q['grid']) == ({'LR': 160.0, 'AP': 54.0, 'SI': 160.0}, 'coronal',
                                                                'qform')
    p = coverage.measure(header((180, 200, 80), None, form=None, pixdim=(1, 1, 1.5)))
    assert (p['coverage_mm'], p['slice_plane'], p['grid']) == ({'LR': 180.0, 'AP': 200.0, 'SI': 120.0}, 'unknown',
                                                                'pixdim')
    assert coverage.cells(one(header((180, 200, 80), None, form=None, pixdim=(1, 1, 1.5))))['slice_plane'] == 'unknown'
    four = coverage.measure(box(220, 220, 125, voxel=(2, 2, 5), extra_dims=(31,)))
    assert four['coverage_mm'] == {'LR': 220.0, 'AP': 220.0, 'SI': 125.0}
    metres = coverage.measure(header((200, 200, 30), [[0.001, 0, 0], [0, 0.001, 0], [0, 0, 0.004]], units=1))
    micrometres = coverage.measure(header((200, 200, 30), [[1000, 0, 0], [0, 1000, 0], [0, 0, 4000]], units=3))
    assert metres['coverage_mm'] == micrometres['coverage_mm'] == {'LR': 200.0, 'AP': 200.0, 'SI': 120.0}


def test_an_isotropic_3d_scan_takes_its_plane_from_the_dicom_slice_normal():
    """dcm2niix rotates a sagittal 3D acquisition so its slices lie along the first axis: with 1 mm voxels every axis
    ties, and only the sidecar's ImageOrientationPatientDICOM tells the plane (and which two lengths are in-plane)."""
    rotated = box(176, 256, 256)
    assert coverage.measure(rotated)['slice_plane'] == 'axial'  # a tie with no normal: the third axis
    sagittal = one(rotated, 'T1', MRAcquisitionType='3D', ImageOrientationPatientDICOM=[0, 1, 0, 0, 0, -1])
    assert (sagittal['slice_plane'], sagittal['fov_mm'], sagittal['clues']) == ('sagittal', [256.0, 256.0], [])
    assert one(rotated, 'T1', ImageOrientationPatientDICOM=[0, 1, 0, 0, 0, -1])['coverage_mm'] == [176.0, 256.0, 256.0]
    turned = [0, math.cos(0.3), math.sin(0.3), 0, math.sin(0.3), -math.cos(0.3)]  # turned within the sagittal plane
    assert (one(rotated, 'T1', ImageOrientationPatientDICOM=turned)['slice_plane'],
            one(rotated, 'T1', ImageOrientationPatientDICOM=turned)['obliquity_deg']) == ('sagittal', 0.0)
    oblique = [0, 1, 0, math.sin(0.35), 0, -math.cos(0.35)]  # the normal turned 20 degrees towards SI
    assert one(rotated, 'T1', ImageOrientationPatientDICOM=oblique)['obliquity_deg'] == 20.1
    # An anisotropic grid keeps the largest voxel's axis, whatever the normal says.
    assert one(box(200, 200, 120, voxel=(1, 1, 4)), 'T2', ImageOrientationPatientDICOM=[0, 1, 0, 0, 0, -1])[
        'slice_plane'] == 'axial'
    assert coverage.dicom_normal({'ImageOrientationPatientDICOM': 'x'}) is None
    assert coverage.dicom_normal({'ImageOrientationPatientDICOM': [1, 0, 0, 1, 0, 0]}) is None


def test_a_header_without_geometry_is_not_measured_and_gets_no_verdict(tmp_path):
    with write_nifti(tmp_path / 'fake.nii').open('rb') as f:  # what the fake converter writes: every voxel size 0
        fake = nifti.read_header(f)
    nan = header((200, 200, 30), [[math.nan, 0, 0], [0, 1, 0], [0, 0, 4]])
    zero = header((200, 200, 30), None, form=None, pixdim=(1, 0, 4))
    for head in (fake, nan, zero):
        assert coverage.measure(head) is None
        block = one(head, 'T1', SeriesDescription='COR T1 FS ORBITS')
        assert block['partial'] is None and block['coverage_mm'] is None and block['reasons'] == []
        assert block['clues'] == ['fat_sat_name', 'orbit_name']
        assert {k: v for k, v in coverage.cells(block).items() if k != 'coverage_clues'} == dict.fromkeys(
            ['coverage_mm', 'slice_plane', 'fov_mm', 't1_fraction', 'partial_coverage'], '')


# ---- assessing -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('axis, under, voxel, reason', [
    ('LR', (99.9, 200, 200), (0.9, 1, 1), 'LR 99.9 mm < 100'),
    ('AP', (200, 119.9, 200), (1, 1.1, 1), 'AP 119.9 mm < 120'),
    ('SI', (200, 200, 89.9), (1, 1, 3.1), 'SI 89.9 mm < 90'),
])
def test_each_minimum_at_its_edge(axis, under, voxel, reason):
    block = one(box(*under, voxel=voxel))
    assert block['partial'] is True and block['reasons'] == [reason]
    at = [coverage.MINIMUM_MM[w] if w == axis else 200 for w in coverage.AXES]
    assert one(box(*at))['partial'] is False


def test_the_overlap_rule_flags_a_shifted_slab():
    reference = t1_3d(box(256, 256, 160, voxel=(2, 2, 2)))  # SI from -80 to 80 mm
    low = volume(box(200, 200, 100, voxel=(1, 1, 5), centre=(0, 0, -100)))  # SI -150 to -50: 30 mm shared
    level = volume(box(200, 200, 100, voxel=(1, 1, 5)))  # SI -50 to 50: 100 mm shared
    blocks = coverage.assess({'t1': reference, 'low': low, 'level': level})
    assert blocks['low']['reference_fraction'] == [1.0, 1.0, 0.23]  # 30 / min(160, 130)
    assert blocks['low']['partial'] is True and blocks['low']['reasons'] == ['SI 23% of T1 < 60%']
    assert blocks['level']['reference_fraction'] == [1.0, 1.0, 0.77] and blocks['level']['partial'] is False
    assert blocks['t1']['reference_fraction'] == [1.0, 1.0, 1.0] and blocks['t1']['partial'] is False
    # Rule 2 is its own step, so it can be dropped alone.
    assert coverage.relative_reasons({'LR': 1.0, 'AP': 0.6, 'SI': 0.59}) == ['SI 59% of T1 < 60%']


def test_the_reference_is_the_largest_3d_t1_or_t1_post_that_passes_rule_1():
    scan = volume(box(200, 200, 100, voxel=(1, 1, 5), centre=(0, 0, -30)))  # SI -80 to 20
    a = t1_3d(box(240, 240, 160, centre=(0, 0, 0)))  # SI -80 to 80: shares 100 mm
    b_small = volume(box(240, 240, 100, centre=(0, 0, 50)), 'T1_POST', MRAcquisitionType='3D')  # SI 0 to 100: 20 mm
    b_large = volume(box(320, 320, 100, centre=(0, 0, 50)), 'T1_POST', MRAcquisitionType='3D')
    two_d = volume(box(400, 400, 200), 'T1', MRAcquisitionType='2D')
    failing = t1_3d(box(400, 400, 80))  # SI 80 < 90: never the reference
    assert coverage.assess({'a': a, 'b': b_small, 'scan': scan, 'two_d': two_d, 'failing': failing})['scan'][
        'partial'] is False
    larger = coverage.assess({'a': a, 'b': b_large, 'scan': scan})['scan']
    assert larger['partial'] is True and larger['reasons'] == ['SI 20% of T1 < 60%']  # 20 / min(100, 130)
    # A tie goes to the first key.
    c = t1_3d(box(240, 240, 160, centre=(0, 0, 80)))  # SI 0 to 160, the same size as a
    assert coverage.assess({'a': a, 'c': c, 'scan': scan})['scan']['partial'] is False
    assert coverage.assess({'a': c, 'c': a, 'scan': scan})['scan']['partial'] is True


def test_no_relative_rule_without_a_3d_t1():
    blocks = coverage.assess({'slab': volume(box(200, 200, 100, voxel=(1, 1, 5), centre=(0, 0, -300))),
                              't1_2d': volume(box(240, 240, 160), 'T1', MRAcquisitionType='2D'),
                              'orbit': volume(box(160, 54, 160), 'T1')})
    assert all(block['reference_fraction'] is None for block in blocks.values())
    assert blocks['slab']['partial'] is False
    assert blocks['orbit']['reasons'] == ['AP 54 mm < 120']
    assert coverage.cells(blocks['orbit'])['t1_fraction'] == ''


def test_the_assessed_types_are_the_owners_list():
    assert coverage.ASSESSED == OWNERS_ASSESSED


@pytest.mark.parametrize('scan_type', sorted(OWNERS_ASSESSED) + NEVER_ASSESSED)
def test_each_type_on_its_side(scan_type):
    block = one(box(50, 50, 50), scan_type)
    assert block['coverage_mm'] == [50.0, 50.0, 50.0]
    assert block['partial'] is (True if scan_type in OWNERS_ASSESSED else None)


def test_localizers_and_single_slices_are_never_assessed():
    for image_type in (['ORIGINAL', 'PRIMARY', 'LOCALIZER'], 'ORIGINAL\\PRIMARY\\LOCALIZER'):
        assert one(box(50, 50, 50), 'T1', ImageType=image_type)['partial'] is None
    single = one(box(220, 220, 5, voxel=(1, 1, 5)), 'T2')
    assert single['partial'] is None and single['coverage_mm'] == [220.0, 220.0, 5.0]
    # A single slice is never the reference either.
    blocks = coverage.assess({'one': t1_3d(box(256, 256, 2, voxel=(1, 1, 2))), 'scan': volume(box(200, 200, 100))})
    assert blocks['scan']['reference_fraction'] is None


@pytest.mark.parametrize('sidecar, words', [
    ({'SeriesDescription': 'COR T1 FS ORBITS'}, ['fat_sat_name', 'orbit_name']),
    ({'ProtocolName': 'orb t2 stir'}, ['fat_sat_name', 'orbit_name']),
    ({'SeriesDescription': 'ax_orbit', 'StudyDescription': 'MRI BRAIN AND ORBITS'}, ['orbit_name', 'orbit_study']),
    ({'ProcedureStepDescription': 'Orbit'}, ['orbit_study']),
    ({'SeriesDescription': 'AX T2 FAT-SAT'}, ['fat_sat_name']),
    ({'SeriesDescription': 't1 spair'}, ['fat_sat_name']),
    ({'SeriesDescription': 'FATSAT spir'}, ['fat_sat_name']),
    ({'SeriesDescription': 'ORBITAL T2FS FATSATURATION'}, []),
    ({'SeriesDescription': 'FAT', 'ProtocolName': 'SAT'}, []),
    ({'SeriesDescription': ['ORBIT']}, []),
])
def test_each_clue(sidecar, words):
    assert coverage.clues(sidecar, [200.0, 200.0]) == words
    assert coverage.clues(sidecar, [200.0, 179.9]) == sorted(words + ['small_fov'])


def test_the_clues_never_decide_and_never_copy_text():
    for head in (box(160, 54, 160), box(200, 200, 120)):
        plain = one(head, 'T1', SeriesDescription='COR T1')
        named = one(head, 'T1', SeriesDescription='COR T1 FS ORBITS Xq7', StudyDescription='Zeta orbits study',
                    ProtocolName='private protocol words')
        assert (named['partial'], named['reasons']) == (plain['partial'], plain['reasons'])
        text = json.dumps(named) + json.dumps(coverage.cells(named))
        assert not any(word in text.upper() for word in ('XQ7', 'ZETA', 'PRIVATE', 'PROTOCOL', 'ORBITS', 'COR T1'))


def test_the_cells_and_the_scan_folder():
    assert coverage.cells(ORBIT_BLOCK) == ORBIT_CELLS
    assert coverage.cells(None) == coverage.cells({'coverage_mm': 'x'}) == dict.fromkeys(coverage.COLUMNS, '')
    assert coverage.cells(dict(ORBIT_BLOCK, partial=False))['partial_coverage'] == ''
    assert scan_info.COLUMNS[-6:] == coverage.COLUMNS
    for name, folder in (('partial_coverage/T1/x.nii.gz', 'T1'), ('T1/x.nii.gz', 'T1'), ('x.nii.gz', ''),
                         ('OTHER/T1/x.nii.gz', 'OTHER')):
        assert coverage.scan_folder(name) == folder


# ---- convert, select and export end to end --------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def converter_options(monkeypatch):
    monkeypatch.setenv('FAKE_CONVERTER_DIMS', '1')
    monkeypatch.setenv('FAKE_CONVERTER_AFFINE', '1')
    monkeypatch.setenv('FAKE_CONVERTER_COMPANIONS', '8:_Eq_1')


def stack(tmp, study, frame, number, description, time, fields, *, size, pixel, slices, step, orientation=AXIAL,
          centre=(0.0, 0.0, 0.0)):
    """One series: size x size pixels of pixel mm, slices step mm apart, its box centred on centre (LPS)."""
    row, column = orientation
    normal = [row[1] * column[2] - row[2] * column[1], row[2] * column[0] - row[0] * column[2],
              row[0] * column[1] - row[1] * column[0]]
    half = (size - 1) * pixel / 2
    first = [centre[i] - half * row[i] - half * column[i] - (slices - 1) * step / 2 * normal[i] for i in range(3)]
    tags = {**COMMON, 'FrameOfReferenceUID': frame, 'AcquisitionTime': time, 'SeriesTime': time,
            'AcquisitionMatrix': [0, size, size, 0], **fields, 'ImageOrientationPatient': [*row, *column],
            'PixelSpacing': [pixel, pixel], 'SliceThickness': step}
    series = generate_uid()
    return [dicom_bytes(tmp, value=k + 1, study=study, series=series, description=description, series_number=number,
                        slice_index=k, rows=size, columns=size,
                        fields=dict(tags, ImagePositionPatient=[first[i] + k * step * normal[i] for i in range(3)]))
            for k in range(slices)]


def exam(tmp, brain=True, orbit=True):
    """A brain + orbits exam: a localizer, a 3D T1, an axial T2 and a coronal orbit T1 FS (series 8)."""
    study, frame = generate_uid(), generate_uid()
    objects = []
    if brain:
        objects += stack(tmp, study, frame, 2, '3-pl Localizer', '100000',
                         {'ImageType': ['ORIGINAL', 'PRIMARY', 'LOCALIZER']}, size=64, pixel=4.0, slices=3, step=10.0)
        objects += stack(tmp, study, frame, 3, 'AX 3D T1 BRAVO', '100500', T1, size=64, pixel=4.0, slices=30, step=4.0)
        objects += stack(tmp, study, frame, 5, 'AX T2 FSE', '101500', T2, size=64, pixel=3.75, slices=24, step=5.0)
    if orbit:
        objects += stack(tmp, study, frame, 8, 'COR T1 FS ORBITS', '102000', ORBIT_T1, size=64, pixel=2.5, slices=18,
                         step=3.0, orientation=CORONAL, centre=(0.0, -73.0, 0.0))
    return objects


def convert_exams(project, converter, sessions):
    for name, objects in sessions.items():
        archive_objects(project, name, objects)
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0


def select(project, *extra):
    """select with the default profile: its own partial_coverage rule (110 mm) on."""
    return runner.main('select', ['--project-root', str(project), *map(str, extra)])


def sidecars(folder):
    return {p.relative_to(folder).as_posix(): fsutil.read_json(p) for p in folder.rglob('*.json')
            if not p.name.startswith('.')}


def scan_rows(path):
    with path.open(encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        assert tuple(reader.fieldnames) == scan_info.COLUMNS
        return {row['file'].split('/', 3)[3]: row for row in reader}


def by_folder(folder):
    names = [item['name'] for item in fsutil.read_json(folder / receipts.INVENTORY)['files']]
    found = {}
    for name in names:
        found.setdefault(name.rsplit('/', 1)[0], []).append(name.rsplit('/', 1)[1])
    return found


def test_convert_files_the_orbit_scan_in_partial_coverage(project, tmp_path, converter):
    convert_exams(project, converter, {'S001_20260725.zip': exam(tmp_path)})
    folder = project / FOLDER
    found = by_folder(folder)
    assert sorted(found) == ['LOCALIZER', 'T1', 'T2', 'partial_coverage/T1']
    orbit = sorted(found['partial_coverage/T1'])
    assert len(orbit) == 3 and [n for n in orbit if n.endswith('_Eq_1.nii.gz')]  # with its _Eq_ copy beside it
    assert not convert.files_outside_inventory(folder)
    receipt = fsutil.read_json(folder / receipts.RECEIPT)
    assert receipt['complete'] is True and receipt['n_volumes'] == 4
    orbit_sidecar = fsutil.read_json(folder / 'partial_coverage/T1' / next(n for n in orbit if n.endswith('.json')))
    assert orbit_sidecar['coverage'] == ORBIT_BLOCK and orbit_sidecar['scan_type'] == 'T1'
    whole = {name: data['coverage'] for name, data in sidecars(folder).items() if not name.startswith('partial')}
    assert {name.split('/')[0]: block['partial'] for name, block in whole.items()} == {
        'LOCALIZER': None, 'T1': False, 'T2': False}
    assert [block['coverage_mm'] for name, block in sorted(whole.items())] == [
        [256.0, 256.0, 30.0], [256.0, 256.0, 120.0], [240.0, 240.0, 120.0]]
    # The scan CSV: the orbit and its _Eq_ copy with the orbit's cells, the whole-brain scans' measurements.
    csv_rows = scan_rows(project / FOLDER.parent / scan_info.NAME)
    assert {name: {c: row[c] for c in coverage.COLUMNS} for name, row in csv_rows.items()
            if name.startswith('partial_coverage/')} == {f'partial_coverage/T1/{n}': ORBIT_CELLS for n in orbit
                                                         if n.endswith('.nii.gz')}
    t1 = next(row for name, row in csv_rows.items() if name.startswith('T1/'))
    assert {c: t1[c] for c in coverage.COLUMNS} == {
        'coverage_mm': '256 × 256 × 120', 'slice_plane': 'axial', 'fov_mm': '256 × 256',
        't1_fraction': '1.00 × 1.00 × 1.00', 'partial_coverage': '', 'coverage_clues': ''}
    localizer = next(row for name, row in csv_rows.items() if name.startswith('LOCALIZER/'))
    assert (localizer['coverage_mm'], localizer['t1_fraction'], localizer['partial_coverage']) == (
        '256 × 256 × 30', '', '')
    assert {row['scan_type'] for name, row in csv_rows.items() if name.startswith('partial_coverage/')} == {'T1'}
    # The session note counts; the log names no description.
    log = (project / 'Reports/latest_convert.log').read_text(encoding='utf-8')
    assert '4 volumes; all required series and companions published; 1 volume(s) in partial_coverage/' in log
    assert 'ORBITS' not in log.upper()
    # convert --audit finds the session as it was published.
    before = digest(folder)
    assert call(project, 'convert', '--dcm2niix-bin', converter, '--audit') == 0
    assert digest(folder) == before


def test_a_one_scan_zip_has_only_the_absolute_rule(project, tmp_path, converter):
    convert_exams(project, converter, {'S002_20260725.zip': exam(tmp_path, brain=False)})
    folder = project / 'Niftis/Subjects/S002/20260725'
    assert sorted(by_folder(folder)) == ['partial_coverage/T1']
    [block] = [data['coverage'] for data in sidecars(folder).values()]
    assert block == dict(ORBIT_BLOCK, reference_fraction=None, reasons=['AP 54 mm < 120'])
    [row] = [row for name, row in scan_rows(folder.parent / scan_info.NAME).items() if '_Eq_' not in name]
    assert (row['t1_fraction'], row['partial_coverage']) == ('', 'AP 54 mm < 120')


def test_select_picks_the_whole_brain_scans_and_reads_the_orbit_scans_folder_as_t1(project, tmp_path, converter):
    convert_exams(project, converter, {'S001_20260725.zip': exam(tmp_path)})
    assert select(project, '--publish') == 0
    chosen = {r['role']: r for r in rows(project / 'Selected/selection.csv')}
    assert chosen['T1']['outcome'].startswith('selected') and chosen['T2']['outcome'].startswith('selected')
    volumes = rows(project / 'Selected/selection_volumes.csv')
    [orbit] = [r for r in volumes if '/partial_coverage/T1/' in r['source'] and '_Eq_' not in r['source']]
    assert (orbit['folder'], orbit['role']) == ('T1', 'T1') and 'partial_coverage' in orbit['exclusion_reasons']
    [t1] = [r for r in volumes if r['fate'] == 'selected' and r['role'] == 'T1']
    assert t1['source'].startswith('Subjects/S001/20260725/T1/') and t1['candidate_id'] == chosen['T1']['candidate_id']
    published = Path(project / 'Selected/Subjects/S001/20260725/T1')
    assert len(list(published.glob('*.nii.gz'))) == 1
    assert select(project, '--bids', '--publish') == 0
    anat = list((project / 'BIDS').glob('sub-*/ses-*/anat/*.json'))
    assert anat and all('coverage' not in fsutil.read_json(p) for p in anat)


def make_project(root):
    root.mkdir()
    (root / 'sessions.csv').write_text('subject_id,scan_date\nS001,7/25/2026\nS002,7/25/2026\n')
    return root


# The columns that hold a volume's path or an ID made from it (identity.setup_volume: a hash of the path).
ID_COLUMNS = {'volume_id', 'source', 'acquisition_id', 'candidate_id', 'derived_group_id', 'duplicate_of',
              'link_parent', 'link_candidates', 'runner_up', 'rule_recommendation'}


def test_select_reports_match_a_conversion_without_the_check(tmp_path, converter, monkeypatch):
    """S001 has no partial scan: its reports are byte for byte those of a conversion without the check (0.28.0's
    layout and sidecars). S002 has the orbit scan: only the IDs and paths differ."""
    sessions = {'S001_20260725.zip': exam(tmp_path, orbit=False), 'S002_20260725.zip': exam(tmp_path)}
    found = {}
    for name, check in (('without', False), ('with', True)):
        project = make_project(tmp_path / name)
        with monkeypatch.context() as m:
            if not check:
                m.setattr(convert, 'coverage_blocks', lambda *args, **kwargs: {})
            convert_exams(project, converter, sessions)
        assert select(project, '--publish') == 0
        found[name] = project
    without, with_check = found['without'], found['with']
    assert any('partial_coverage' in p.as_posix() for p in (with_check / 'Niftis').rglob('*.nii.gz'))
    assert not any('partial_coverage' in p.as_posix() for p in (without / 'Niftis').rglob('*.nii.gz'))

    def lines(project, name, subject):
        text = (project / 'Selected' / name).read_text(encoding='utf-8').splitlines()
        return [text[0]] + [line for line in text[1:] if line.startswith(subject + ',')]

    for name in ('selection.csv', 'selection_volumes.csv'):
        assert lines(without, name, 'S001') == lines(with_check, name, 'S001')

    def manifest(project, subject):
        data = fsutil.read_json(project / f'Selected/Subjects/{subject}/20260725/selection.json')
        for s in data['sessions']:
            s['conversion_receipt_id'] = 'x'
        return data

    assert manifest(without, 'S001') == manifest(with_check, 'S001')
    differing = set()
    for name in ('selection.csv', 'selection_volumes.csv'):
        a = [r for r in rows(without / 'Selected' / name) if r['subject_id'] == 'S002']
        b = [r for r in rows(with_check / 'Selected' / name) if r['subject_id'] == 'S002']
        key = (lambda r: (r['role'],)) if name == 'selection.csv' else (lambda r: (r['source'].rsplit('/', 1)[-1],))
        a, b = sorted(a, key=key), sorted(b, key=key)
        assert len(a) == len(b)
        differing |= {c for x, y in zip(a, b) for c in x if x[c] != y[c]}
    assert differing and differing <= ID_COLUMNS, differing


def test_an_old_conversion_stays_in_place_and_its_csv_gains_the_computed_columns(project, tmp_path, converter):
    env = old_release(tmp_path, RELEASE_0_28_0, '0.28.0')
    archive_objects(project, 'S001_20260725.zip', exam(tmp_path))
    run_release(env, tmp_path, 'prepare', project)
    run_release(env, tmp_path, 'convert', project, '--dcm2niix-bin', converter)
    folder = project / FOLDER
    assert sorted(by_folder(folder)) == ['LOCALIZER', 'T1', 'T2']  # the orbit scan in T1/, as before 0.29.0
    assert not any('coverage' in data for data in sidecars(folder).values())
    with (project / FOLDER.parent / scan_info.NAME).open(encoding='utf-8-sig', newline='') as f:
        assert next(csv.reader(f)) == list(scan_info.COLUMNS[:-6])
    before = digest(folder)
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0
    assert digest(folder) == before
    csv_rows = scan_rows(project / FOLDER.parent / scan_info.NAME)
    orbit = {name for name, row in csv_rows.items() if row['partial_coverage']}
    assert len(orbit) == 2 and all(name.startswith('T1/') for name in orbit)  # the orbit and its _Eq_ copy
    assert {c: csv_rows[min(orbit)][c] for c in coverage.COLUMNS} == ORBIT_CELLS
    assert scan_rows(project / 'Niftis' / scan_info.NAME).keys() == csv_rows.keys()
    # select reads the old layout as before.
    assert select(project) == 0
    [row] = [r for r in rows(project / 'Selected/selection_volumes.csv')
             if 'partial_coverage' in r['exclusion_reasons'] and '_Eq_' not in r['source']]
    assert row['source'].startswith('Subjects/S001/20260725/T1/')
    # A reconversion files it with the new rule.
    assert call(project, 'convert', '--dcm2niix-bin', converter, '--force-reconvert', '--session',
                'S001/20260725') == 0
    assert sorted(by_folder(folder)) == ['LOCALIZER', 'T1', 'T2', 'partial_coverage/T1']
    assert all('coverage' in data for data in sidecars(folder).values())


def test_export_leaves_the_coverage_block_out(project, tmp_path, converter):
    convert_exams(project, converter, {'S001_20260725.zip': exam(tmp_path)})
    assert select(project, '--bids', '--publish') == 0
    assert run_export(tmp_path, project / 'BIDS') == 0
    exported = [p for p in (tmp_path / 'out').rglob('*') if p.is_file()]
    assert [p for p in exported if p.suffix == '.json']
    for path in exported:
        if path.suffix in ('.json', '.tsv', '.csv', '.txt', '.md'):
            text = path.read_text(encoding='utf-8', errors='replace')
            assert not any(word in text for word in ('"coverage"', 'partial_coverage', 'orbit_name', 'small_fov',
                                                     't1_fraction', 'reference_fraction')), path
    data = dict(fsutil.read_json(next((project / FOLDER / 'T1').glob('*.json'))), coverage=ORBIT_BLOCK)
    for public in (False, True):
        assert 'coverage' not in export_source.sidecar(data, lambda uri: uri, public)[0]

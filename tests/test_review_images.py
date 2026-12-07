"""The review sheet's images: middle slices of a NIfTI volume with the standard library only (review/images.py)."""
import array
import gzip
import hashlib
import struct
import zlib

import pytest

from mri_dicom_pipeline.review import images

FORMATS = {2: 'B', 4: 'h', 8: 'i', 16: 'f', 64: 'd', 256: 'b', 512: 'H', 768: 'I', 1024: 'q', 1280: 'Q'}
RAS = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0]
LPS = [-1, 0, 0, 0, 0, -1, 0, 0, 0, 0, 1, 0]
# Slices along x: voxel x runs anterior, voxel y superior and voxel z right, as a sagittal acquisition.
SAGITTAL = [0, 0, 1, 0, 1, 0, 0, 0, 0, 1, 0, 0]


def nifti(shape, values, datatype=4, endian='<', srows=None, quatern=None, pixdim=(1.0, 1.0, 1.0), slope=1.0):
    """A gzipped single-file NIfTI-1 image; srows sets the sform, quatern (b, c, d) the qform."""
    code = FORMATS.get(datatype, 'B')
    size = struct.calcsize(code)
    h = bytearray(352)
    struct.pack_into(endian + 'i', h, 0, 348)
    struct.pack_into(endian + '8h', h, 40, len(shape), *shape, *([1] * (7 - len(shape))))
    struct.pack_into(endian + 'hh', h, 70, datatype, 8 * size)
    struct.pack_into(endian + '8f', h, 76, 1.0, *pixdim, 0, 0, 0, 0)
    struct.pack_into(endian + 'fff', h, 108, 352.0, slope, 0.0)
    if quatern is not None:
        struct.pack_into(endian + 'h', h, 252, 1)
        struct.pack_into(endian + '6f', h, 256, *quatern, 0, 0, 0)
    if srows is not None:
        struct.pack_into(endian + 'h', h, 254, 1)
        struct.pack_into(endian + '12f', h, 280, *srows)
    h[344:348] = b'n+1\0'
    return gzip.compress(bytes(h) + struct.pack(endian + '%d%s' % (len(values), code), *values))


def coordinates(nx, ny, nz):
    return [x + 10 * y + 100 * z for z in range(nz) for y in range(ny) for x in range(nx)]


def decode_png(data):
    """(width, height, rows of pixel values) of an 8-bit grey PNG; every row must use filter 0."""
    assert data[:8] == b'\x89PNG\r\n\x1a\n'
    at, idat = 8, b''
    while at < len(data):
        length, kind = struct.unpack('>I4s', data[at:at + 8])
        body = data[at + 8:at + 8 + length]
        assert struct.unpack('>I', data[at + 8 + length:at + 12 + length])[0] == zlib.crc32(kind + body)
        if kind == b'IHDR':
            width, height, depth, colour = struct.unpack('>IIBB', body[:10])
            assert (depth, colour) == (8, 0)
        elif kind == b'IDAT':
            idat += body
        at += 12 + length
    raw = zlib.decompress(idat)
    rows = [raw[r * (width + 1):(r + 1) * (width + 1)] for r in range(height)]
    assert all(row[0] == 0 for row in rows)
    return width, height, [list(row[1:]) for row in rows]


def header_fields(data):
    import io
    from mri_dicom_pipeline import nifti as nifti_module
    return nifti_module.read_header(io.BytesIO(gzip.decompress(data)))['fields']


@pytest.mark.parametrize('srows, quatern, top_rows', [
    # Axial middle slice (z = 3 of 6): the top row is the most anterior voxel row, the left column the subject's left.
    (RAS, None, {'ax': [340, 341, 342, 343], 'cor': [520, 521, 522, 523], 'sag': [502, 512, 522, 532, 542]}),
    (LPS, None, {'ax': [303, 302, 301, 300], 'cor': [523, 522, 521, 520], 'sag': [541, 531, 521, 511, 501]}),
    # A qform rotating 180 degrees about z gives the same orientation as the LPS sform.
    (None, (0.0, 0.0, 1.0), {'ax': [303, 302, 301, 300]}),
    (SAGITTAL, None, {'sag': [340, 341, 342, 343], 'ax': [23, 123, 223, 323, 423, 523]}),
])
def test_planes_follow_the_affine_to_ras(tmp_path, srows, quatern, top_rows):
    nx, ny, nz = 4, 5, 6
    fields = header_fields(nifti((nx, ny, nz), coordinates(nx, ny, nz), srows=srows, quatern=quatern))
    axes, flips = images.orientation(images.affine(fields))
    values = array.array('h', coordinates(nx, ny, nz))
    for plane, expected in top_rows.items():
        assert list(images.plane_rows(values, [nx, ny, nz], axes, flips, plane)[0]) == expected, plane


def test_a_bright_voxel_appears_where_the_affine_puts_it(tmp_path):
    """End to end: one bright voxel at the subject's left, anterior, middle height shows at the axial image's top left
    in the neurological view, whichever way the voxels are stored."""
    nx, ny, nz = 4, 5, 6
    for srows, voxel in ((RAS, (0, 4, 3)), (LPS, (3, 0, 3))):
        values = [0] * (nx * ny * nz)
        x, y, z = voxel
        values[x + nx * (y + ny * z)] = 1000
        path = tmp_path / 'bright.nii.gz'
        path.write_bytes(nifti((nx, ny, nz), values, srows=srows))
        result = images.render(path)
        assert result['error'] is None
        width, height, pixels = decode_png(result['images']['ax'])
        assert (width, height) == (4, 5)
        assert pixels[0][0] == 255 and sum(map(sum, pixels)) == 255


def test_window_leaves_out_the_fill_value_and_centres_signed_data():
    background = array.array('h', [0] * 900 + list(range(1, 101)))
    lo, hi = images.window(background, False)
    assert lo == 0 and 99 < hi < 100
    masked = array.array('h', [-32768] * 500 + list(range(100, 600)))
    lo, hi = images.window(masked, False)
    assert lo == 100 and 590 < hi < 600  # the no-data value is left out
    phase = array.array('f', [float(v) for v in range(-100, 101)] + [float('nan')] * 3)
    lo, hi = images.window(phase, True)
    assert lo == -hi and 99 < hi <= 100
    flat = array.array('h', [7] * 50)
    assert images.window(flat, False) == (6.0, 8.0)


@pytest.mark.parametrize('datatype', sorted(FORMATS))
@pytest.mark.parametrize('endian', ['<', '>'])
def test_every_supported_type_and_byte_order_renders(tmp_path, datatype, endian):
    nx, ny, nz = 4, 5, 6
    path = tmp_path / 'volume.nii.gz'
    data = nifti((nx, ny, nz), coordinates(nx, ny, nz), datatype=datatype if datatype not in (2, 256) else 512,
                 endian=endian, srows=RAS)
    if datatype in (2, 256):  # one byte holds no 543: use values that fit
        data = nifti((nx, ny, nz), [v % 100 for v in coordinates(nx, ny, nz)], datatype=datatype, endian=endian,
                     srows=RAS)
    path.write_bytes(data)
    result = images.render(path)
    assert result['error'] is None and result['sha256'] == hashlib.sha256(data).hexdigest()
    assert set(result['images']) == {'sag', 'cor', 'ax'}
    sizes = {plane: decode_png(png)[:2] for plane, png in result['images'].items()}
    assert sizes == {'sag': (5, 6), 'cor': (4, 6), 'ax': (4, 5)}
    width, height, pixels = decode_png(result['images']['ax'])
    assert pixels[-1][0] < pixels[0][-1]  # bottom left (posterior, left) is darker than top right


def test_png_decodes_to_the_slice(tmp_path):
    nx, ny, nz = 4, 5, 6
    path = tmp_path / 'volume.nii.gz'
    path.write_bytes(nifti((nx, ny, nz), coordinates(nx, ny, nz), srows=RAS))
    result = images.render(path)
    values = array.array('h', coordinates(nx, ny, nz))
    lo, hi = images.window(values, False)
    for plane in images.PLANES:
        rows = images.plane_rows(values, [nx, ny, nz], [0, 1, 2], [False] * 3, plane)
        assert decode_png(result['images'][plane])[2] == [list(images.to_bytes(r, lo, hi, False)) for r in rows]


def test_physical_aspect_comes_from_the_voxel_size(tmp_path):
    path = tmp_path / 'thick.nii.gz'
    path.write_bytes(nifti((4, 5, 6), coordinates(4, 5, 6), pixdim=(0.5, 0.5, 3.0)))
    mm = images.render(path)['mm']
    assert mm == {'sag': (2.5, 18.0), 'cor': (2.0, 18.0), 'ax': (2.0, 2.5)}


def test_a_negative_slope_inverts_the_image(tmp_path):
    path = tmp_path / 'volume.nii.gz'
    path.write_bytes(nifti((4, 5, 6), coordinates(4, 5, 6), srows=RAS))
    plain = decode_png(images.render(path)['images']['ax'])[2]
    path.write_bytes(nifti((4, 5, 6), coordinates(4, 5, 6), srows=RAS, slope=-1.0))
    inverted = decode_png(images.render(path)['images']['ax'])[2]
    assert inverted == [[255 - v for v in row] for row in plain]


def test_only_the_first_volume_of_a_4d_file_is_decompressed(tmp_path):
    """A second gzip member of garbage after the first volume is hashed but never decompressed."""
    nx, ny, nz = 4, 5, 6
    first = nifti((nx, ny, nz, 3), coordinates(nx, ny, nz), srows=RAS)
    data = first + b'\x1f\x8b\x08\x00' + b'not a gzip member' * 50
    path = tmp_path / 'dwi.nii.gz'
    path.write_bytes(data)
    result = images.render(path)
    assert result['error'] is None and result['note'] == 'volume 1 of 3'
    assert result['sha256'] == hashlib.sha256(data).hexdigest()
    assert decode_png(result['images']['ax'])[:2] == (4, 5)


def test_colour_and_unreadable_files_give_a_placeholder(tmp_path):
    colour = tmp_path / 'colour.nii.gz'
    colour.write_bytes(nifti((4, 5, 6), [0] * 120 * 3, datatype=128))
    result = images.render(colour)
    assert result['error'] == 'colour (RGB) image: not shown' and not result['images'] and result['sha256']
    junk = tmp_path / 'junk.nii.gz'
    junk.write_bytes(b'not gzip at all')
    result = images.render(junk)
    assert result['error'] and result['sha256'] == hashlib.sha256(b'not gzip at all').hexdigest()
    truncated = tmp_path / 'short.nii.gz'
    truncated.write_bytes(nifti((4, 5, 6), coordinates(4, 5, 6))[:-30])
    assert images.render(truncated)['error']
    result = images.render(tmp_path / 'missing.nii.gz')
    assert result['sha256'] is None and result['error'] == 'FileNotFoundError'


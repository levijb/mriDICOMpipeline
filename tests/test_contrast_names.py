"""What a series name says about contrast (0.29.6): the owner's table, for the folder label and for select's phase.
0.33.2 reads W_O, W O and W/0 as W/O, which the table counts as without contrast."""
import pytest

from mri_dicom_pipeline.classify import classify
from mri_dicom_pipeline.selection import identity
from test_selection_rules import decide, ge_t1, vol

PRE = [
    'AX T1 MPRAGE W/O CONTRAST', 'AX T1 WITHOUT CONTRAST', 'SAG T1 NO CONTRAST', 'T1 NON-CONTRAST', 'T1 NONCON',
    'T1 PRE', 'T1 PRE GAD', 'SAG T1 SPACE PRE CONTRAST', 'T1 W/O', 'AX T1 WO', 'AX_T1_WO_CONTRAST', 'T1 W-O GAD',
    'T1 W/OUT CONTRAST', 'T1 NO GD', 'T1 W/O C', 'T1 PRE GD', 'T1 NON CE', 't1_mprage_pre', 'T1 PREGADOLINIUM',
    'T1 W/O CONTRAST, W/ FS', 'T1 W/O CONTRAST AND WITH FS', 'AX T1 W/O W/FS', 'T1-W WO CONTRAST', 'T1 W/O AX',
    'T1 CONTRAST W/O', 'T1 W/O IV CONTRAST',
    # 0.33.2: the O after an underscore or a space, and a zero typed for it.
    'T1 W_O CONTRAST', 'T1 W O CONTRAST', 'T1 W/0 CONTRAST', 'AX_T1_W_O_CONTRAST', 'T1 W_OUT CONTRAST', 'T1 W_O GAD',
    'T1 W O IV CONTRAST', 'T1 W_O', 'AX T1 W O AX', 'T1 W/0 GAD', 'T1 W/0 IV CONTRAST', 'T1 W/0', 'T1 W/ 0 CONTRAST',
    'T1 W_0 CONTRAST', 'T1 W O C', 't1_mprage_w_o_contrast', 'T1-W W_O CONTRAST',
    # Other ways to write it, right before the agent.
    'T1 W.O CONTRAST', 'T1 W.O. CONTRAST', 'T1 WITH OUT CONTRAST', 'T1 WITH-OUT GAD', 'T1 W OUT CONTRAST',
    'T1 W/OCONTRAST', 'T1 WITHOUTCONTRAST', 'T1 WOCONTRAST', 'T1W_O CONTRAST', 'T1W/O CONTRAST', 'AX T1W/O GAD',
    'T1W/0 CONTRAST']
POST = [
    'AX T1 POST', 'T1_MPRAGE_POST_GAD', 'AX T1 +C', 'AX T1 + C FS', 'T1+C', 'T1_+C', 'AX T1 WITH CONTRAST',
    'AX T1 W CONTRAST', 'AX T1 W/ GAD', 'T1 GADAVIST', 'T1 NON FS GAD', 'AX T1 W/O FS +C',
    'AX T1 WITH CONTRAST WITHOUT FS', 'AX T1 GD', 'AX T1 CE', 'AX T1 C+', 'AX T1 C+ FS', 'T1+GD', 'T1 POSTGADOLINIUM',
    'T1 POSTGADOVIST', 'T1 WGADO', 'T1_MPRAGEGADO', 'AX T1+C+FS', 'SAG T1 FS+C+MT', 'T1 GAD W/O FATSUP',
    'T1 GAD WO IPAT', 'T1 SPACE NON SEL GAD', 'T1 POST PRE SAT', 'T1 GAD PRE-SAT', 'T1-W/ GAD',
    'T1 C+ T SPINE', 'T1 +C T-SPINE',
    # A zero that is a number, and a W that is not followed by an O, are not without (0.33.2).
    'AX T1 W/ CONTRAST', 'T1 W_CONTRAST', 'T1 W/CONTRAST', 'T1 W/ 0.5MM GAD', 'T1 W/0.1 GAD', 'T1 W/ 0 GAP GAD',
    'T1 W/ 05 GAD', 'T1 W 0 DEG GAD', 'T1 W OBL GAD', 'T1 GAD W_O FS', 'T1 W_O FS +C',
    'T1W/ CONTRAST', 'T1W CONTRAST', 'T1 WITHCONTRAST']
SILENT = [
    'AX T1', 'T1+CUBE', 'SAG+COR T1', 'T1 AX+COR FS', 'AX T1 W/O FS', 'T1 WO FS', 'T1 NON FAT SAT',
    'AX T1 W/WO CONTRAST', 'AX T1 WITH AND WITHOUT CONTRAST', 'AX T1 W & W/O CONTRAST', 'AX T1 W AND WO',
    'AX T1 WWO GAD', 'AX T1 WO/W CONTRAST', 'AX T1 W/O & W/ CONTRAST', 'AX T1 WITHOUT AND WITH CONTRAST',
    'AX T1 WITH CONTRAST AND WITHOUT CONTRAST', 'AX T1 PRE/POST', 'AX T1 PRE AND POST CONTRAST', 'T1_PRE_POST',
    'T1 PRESAT', 'T1 PRE SAT', 'T1-W', 'T1 POSTERIOR FOSSA', 'T1 SAG T+C SPINE', 'SAG T1 T + C SPINE',
    'T1 SAG C+T SPINE',
    # With and without, and without a technique, with the O written the other ways (0.33.2).
    'AX T1 W/W_O CONTRAST', 'AX T1 W_W_O CONTRAST', 'AX T1 W_WO CONTRAST', 'AX T1 W & W O CONTRAST',
    'AX T1 W AND W/0 CONTRAST', 'AX T1 W_O & W/ CONTRAST', 'T1 W_O FS', 'T1 W O FAT SAT', 'T1 W/0 GAP', 'T1_W',
    'T1 W/0 AND W/ CONTRAST', 'T1 W.O AND W CONTRAST', 'T1 WITH AND WITH OUT CONTRAST', 'T1 W/WITHOUTCONTRAST',
    # OUT that is no "without": a Dixon's water and out-of-phase images.
    'T1_VIBE_DIXON_W_OUT', 'AX T1 W OUT OF PHASE', 'AX T1 WITH OUT OF PHASE']


@pytest.mark.parametrize('name, phase', [
    *((n, 'pre') for n in PRE), *((n, 'post') for n in POST), *((n, None) for n in SILENT)])
def test_a_series_description(name, phase):
    assert identity.description_phase(name, '') == phase
    assert classify(name) == ('T1_POST' if phase == 'post' else 'T1')


@pytest.mark.parametrize('name, protocol, phase', [
    # The exam's name says nothing about one of its series.
    ('SAG T1 MPRAGE', 'BRAIN WITH CONTRAST', None), ('SAG T1 MPRAGE', 'BRAIN W/WO CONTRAST', None),
    ('SAG T1 MPRAGE', 'BRAIN W/O CONTRAST', None), ('SAG T1 MPRAGE GAD', 'BRAIN W/WO CONTRAST', 'post'),
    ('SAG T1 MPRAGE PRE', 'BRAIN WITH CONTRAST', 'pre'),
    # A protocol that names the sequence is the series' own.
    ('SAG MPR', 't1_mprage_sag_post', 'post'), ('SAG', 't1_mprage_sag_pre', 'pre'), (None, 'T1 +C', 'post'),
    ('T1 3D', 'SAG FSPGR POST', 'post'), ('T1 AX', 'ax_vibe_post', 'post'),
    ('T1 PRE', 't1_mprage_sag_post', 'pre')])
def test_a_protocol_name(name, protocol, phase):
    assert identity.description_phase(name, protocol) == phase
    assert classify(name, protocol) == ('T1_POST' if phase == 'post' else 'T1')


def test_a_t2_or_flair_name_keeps_its_label():
    assert [classify(n) for n in ('AX T2 POST', 'AX FLAIR +C', 'T2 W/O CONTRAST')] == ['T2', 'FLAIR', 'T2']


@pytest.mark.parametrize('name, label', [
    ('Mag_Images', 'SWI'), ('Pha_Images', 'SWI_PHASE'), ('mIP_Images(SW)', 'SWI_MINIP'), ('SWI_Images', 'SWI')])
def test_siemens_swi_names(name, label):
    assert classify(name, 't2_swi3d_tra_p2_1.5mm') == label
    assert classify(name, 't2_swi2d_tra') == label


def space(**fields):
    """A 3D T1 SPACE, which select knows by its label only."""
    return dict(ge_t1(), scan_seq=['SE'], scan_opt=[], ti_ms=None, tr_ms=600.0, te_ms=11.0, **fields)


@pytest.mark.parametrize('folder', ['T1', 'T1_POST'])
@pytest.mark.parametrize('phase, role', [('pre', 'T1'), (None, 'T1'), ('post', 'T1_POST')])
def test_an_older_folder_label_does_not_decide_the_contrast(folder, phase, role):
    """A scan converted before 0.29.6 can be in the wrong folder: select needs no reconversion."""
    _, decisions, _, _ = decide([vol(space(desc_phase=phase), folder)])
    other = {'T1': 'T1_POST', 'T1_POST': 'T1'}[role]
    assert decisions[role]['outcome'].startswith('selected') and decisions[other]['winner'] is None


def test_an_agent_tag_on_every_series_leaves_a_named_post_scan_a_t1_post():
    """The tag then says nothing about one scan, so the phase is unknown; the scan still isn't the plain T1."""
    _, decisions, _, _ = decide([vol(space(desc_phase='post', contrast_agent=True), 'T1_POST')])
    assert decisions['T1_POST']['reasons'] == ['contrast_unknown'] and decisions['T1']['winner'] is None
    assert decisions['T1']['outcome'] == 'missing'


def test_the_word_c_is_the_descriptions_own():
    assert 'C' in identity.description_tokens('T1 C', 'BRAIN')[0]
    for name, protocol in (('SAG T1', 'BRAIN W/WO C'), ('T1 W/WO C', '')):
        assert 'C' not in identity.description_tokens(name, protocol)[0]


def test_a_name_without_contrast_is_not_a_post_word():
    assert not identity.post_word({'desc_phase': 'pre', 'desc_tokens': ['C', 'T1']})
    assert identity.post_word({'desc_phase': None, 'desc_tokens': ['C', 'T1']})

"""What a series name says about contrast (0.29.6): the owner's table, for the folder label and for select's phase.
0.33.2 reads W_O, W O and W/0 as W/O, which the table counts as without contrast. 0.33.5 adds T1CE, W/ CON and nine
brand names to the words for the agent, and POST FOSSA, PRE OP and POST OP no longer say anything about contrast."""
import itertools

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
    'T1W/0 CONTRAST',
    # 0.33.5: without one of the new words, and a word that counts next to a POST that doesn't.
    'T1 W/O DOTAREM', 'T1 NO DOTAREM', 'T1 PRE MULTIHANCE', 'T1 W_O MULTIHANCE', 'T1 W/ODOTAREM', 'T1 WITHOUT DOTAREM',
    'T1 W/O CON', 'T1 NON CON', 'T1 WO IV CON', 'T1 W/O CON, W/ FS', 'T1 POST FOSSA PRE', 'T1 POST FOSSA W/O CONTRAST',
    'POST OP T1 PRE GAD', 'AX T1 W/O POST OP', 'T1_PRE_POST_OP', 'T1 PRE POST FOSSA', 'T1 W/O PROHANCE', 'T1 NO EOVIST',
    'T1 MAGNEVIST PRE', 'T1 PRE OP PRE GAD', 'PRE-OP AX T1 PRE', 'AX T1 PRE OP W/O CONTRAST', 'T1 PRE OPP PHASE']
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
    'T1W/ CONTRAST', 'T1W CONTRAST', 'T1 WITHCONTRAST',
    # 0.33.5: two agents' names, T1CE, and CON behind a with.
    'AX T1 DOTAREM', 'T1_MPRAGE_DOTAREM', 'AX T1 W/ DOTAREM', 'SAG T1 MULTIHANCE', 'T1 MULTIHANCE 15ML', 'T1CE',
    'AX T1CE FS', 'T1CE W/O FS', 't1ce_mprage', 'AX T1 W/ CON', 'AX T1 W/CON', 'AX_T1_W_CON', 'T1 WITH CON FS',
    'T1 W/ IV CON', 'T1W/ CON', 'T1-W/ CON', 'T1 W/O FS W/ CON',
    # A word that counts next to a POST that doesn't.
    'T1 POST FOSSA POST', 'T1 POST FOSSA +C', 'T1 POST FOSSA GAD', 'POST OP AX T1 POST', 'AX T1 POST-OP W/ CONTRAST',
    'AX T1 POST CONTRAST POST FOSSA', 'T1 POST OPP PHASE',
    # The other brands, and a word that counts next to a PRE that doesn't.
    'AX T1 PROHANCE', 'T1_MAGNEVIST_FS', 'AX T1 W/ OMNISCAN', 'T1 CLARISCAN 10ML', 'AX T1 ELUCIREM', 'SAG T1 VUEWAY',
    'AX T1 EOVIST', 'T1 PRE OP GAD', 'T1_PRE_OP_POST', 'PRE-OP AX T1 +C', 'AX T1 PRE OPERATIVE W/ CONTRAST',
    'T1 PRE OP PROHANCE', 'T1_POST_PRE_OP']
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
    'T1_VIBE_DIXON_W_OUT', 'AX T1 W OUT OF PHASE', 'AX T1 WITH OUT OF PHASE',
    # The posterior fossa and the time before or after an operation are no contrast (0.33.5), and CON needs its with.
    'AX T1 POST FOSSA', 'T1_POST_FOSSA', 'AX T1 POST-FOSSA FS', 'AX T1 POST. FOSSA', 'AX T1 POST OP', 'POST-OP AX T1',
    'T1_POST_OP', 'AX T1 POST OPERATIVE', 'AX T1 PRE/POST OP', 'AX T1 PRE AND POST-OP', 'T1 POSTOP', 'T1 CON',
    'T1-W CON', 'AX T1 POST OP W/WO CONTRAST', 'AX T1 W/WO DOTAREM', 'AX T1 PRE/POST MULTIHANCE', 'AX T1 W/WO CON',
    'AX T1 W/ CON AND W/O CON', 'AX T1 W/O CON & W/ CON', 'AX T1 W & W/O CON', 'AX T1 W/ PRE AND POST CON',
    'AX T1 PRE OP', 'T1_PRE_OP', 'PRE-OP AX T1', 'AX T1 PRE. OP', 'AX T1 PRE OPERATIVE', 'T1 PREOP',
    'AX T1 POST/PRE OP', 'AX T1 PRE-OP AND POST-OP', 'AX T1 PRE OP/POST OP', 'AX T1 PRE OP W/WO CONTRAST',
    'AX T1 PRE OP PRE/POST GAD', 'AX T1 W/WO VUEWAY']


@pytest.mark.parametrize('name, phase', [
    *((n, 'pre') for n in PRE), *((n, 'post') for n in POST), *((n, None) for n in SILENT)])
def test_a_series_description(name, phase):
    assert identity.description_phase(name, '') == phase
    assert classify(name) == ('T1_POST' if phase == 'post' else 'T1')


@pytest.mark.parametrize('new, known', [
    *((brand, 'GADAVIST') for brand in ('DOTAREM', 'MULTIHANCE', 'PROHANCE', 'MAGNEVIST', 'OMNISCAN', 'CLARISCAN',
                                        'ELUCIREM', 'VUEWAY', 'EOVIST')),
    ('T1CE', 'CE'), ('W/ CON', 'W/ CONTRAST'), ('WITH CON', 'WITH CONTRAST'), ('POST FOSSA', 'BRAIN'),
    ('PRE-OP', 'BRAIN'), ('POST-OP', 'BRAIN')])
def test_a_new_word_is_read_as_the_word_it_stands_for(new, known):
    """In every name of up to three more words: the rules for the other words are the same for both. BRAIN says nothing.
    The PRE of PRE/POST-OP and the POST of POST/PRE-OP belong to the OP, so the words that join two others are left out
    there."""
    others = ['POST', 'PRE', 'W/', 'W/O', 'WITH', 'W_O', 'CONTRAST', 'GAD', '+C', 'C', 'IV', 'FS', 'NO', 'NON', 'IPAT',
              '', ',', *([] if new.endswith('-OP') else ['&', 'AND', '/', '-'])]
    for before, after in itertools.product(itertools.product(others, repeat=2), others):
        name, same = (' '.join(['AX T1', *before, word, after]) for word in (new, known))
        assert identity.description_phase(name, '') == identity.description_phase(same, ''), name


@pytest.mark.parametrize('name, protocol, phase', [
    # The exam's name says nothing about one of its series.
    ('SAG T1 MPRAGE', 'BRAIN WITH CONTRAST', None), ('SAG T1 MPRAGE', 'BRAIN W/WO CONTRAST', None),
    ('SAG T1 MPRAGE', 'BRAIN W/O CONTRAST', None), ('SAG T1 MPRAGE GAD', 'BRAIN W/WO CONTRAST', 'post'),
    ('SAG T1 MPRAGE PRE', 'BRAIN WITH CONTRAST', 'pre'),
    # A protocol that names the sequence is the series' own.
    ('SAG MPR', 't1_mprage_sag_post', 'post'), ('SAG', 't1_mprage_sag_pre', 'pre'), (None, 'T1 +C', 'post'),
    ('T1 3D', 'SAG FSPGR POST', 'post'), ('T1 AX', 'ax_vibe_post', 'post'),
    ('T1 PRE', 't1_mprage_sag_post', 'pre'),
    # The new words, and the POST that does not count, in a protocol's name too (0.33.5).
    ('SAG MPR', 't1_mprage_dotarem', 'post'), ('SAG MPR', 't1_mprage_post_op', None), ('SAG T1', 'BRAIN DOTAREM', None),
    ('SAG MPR', 't1_mprage_pre_op', None),
    ('AX T1 POST FOSSA', 't1_tse_tra_post', 'post')])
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


def test_a_scan_that_only_its_label_names_a_t1_is_a_t1_post_when_its_tags_disagree_and_its_name_says_post():
    """Nothing settles its phase, so it goes to review, but not as the plain T1."""
    echoes = [vol(dict(space(desc_phase='post', bolus_rel_s=bolus), series_key=key, te_ms=te), 'T1_POST')
              for key, te, bolus in (('e1', 11.0, 900.0), ('e2', 14.0, None))]
    session, decisions, _, _ = decide(echoes)
    [acq] = session.acquisitions
    assert (acq.phase, acq.evidence) == ('unknown', 'members_disagree')
    assert 'contrast_unknown' in decisions['T1_POST']['reasons'] and decisions['T1']['outcome'] == 'missing'


def test_the_word_c_is_the_descriptions_own():
    assert 'C' in identity.description_tokens('T1 C', 'BRAIN')[0]
    for name, protocol in (('SAG T1', 'BRAIN W/WO C'), ('T1 W/WO C', '')):
        assert 'C' not in identity.description_tokens(name, protocol)[0]


def test_a_name_without_contrast_is_not_a_post_word():
    assert not identity.post_word({'desc_phase': 'pre', 'desc_tokens': ['C', 'T1']})
    assert identity.post_word({'desc_phase': None, 'desc_tokens': ['C', 'T1']})

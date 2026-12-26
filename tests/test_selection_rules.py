"""Scan selection rules: identity, linking, contrast, gates, ranking and fates (design: scan selection, 10.1)."""
import copy
import hashlib
import random
from types import SimpleNamespace

import pytest

from mri_dicom_pipeline.selection import identity as si
from mri_dicom_pipeline.selection import rules as sr

BASE = {"series_key": "", "series_number": 1, "image_type": ["ORIGINAL", "PRIMARY"], "localizer": False,
        "mosaic": False, "manufacturer": "GE", "model": "SIGNA Premier", "field_t": 3.0, "software": "",
        "mr_acq": "3D", "scan_seq": ["GR"], "seq_var": [], "scan_opt": [], "seq_name": "", "tr_ms": None,
        "te_ms": None, "ti_ms": None, "flip_deg": None, "etl": None, "rows": 256, "cols": 256,
        "pixel_mm": [1.0, 1.0], "thick_mm": 1.0, "sbs_mm": None, "acq_matrix": [0, 256, 256, 0], "phase_dir": "ROW",
        "pct_phase_fov": None, "orientation": "SAG", "n_positions": 176, "pos_min": -88.0, "pos_max": 87.0,
        "step_mm": 1.0, "uniform_spacing": True, "extent_mm": 176.0, "for_hash": "F1", "acq_rel_s": 0.0,
        "series_rel_s": 0.0, "bolus_rel_s": None, "contrast_agent": False, "parts": {"mag": 176}, "echoes": [],
        "desc_tokens": [], "desc_phase": None, "multiframe": False, "has_image_type_text": False,
        "ref_series_keys": [], "mixed": False}


THREE_D = sr.load_profile(options={"require": {"mr_acq": "3D"}})
REVIEW_DUPLICATES = sr.load_profile({"duplicate_policy": "review"})


def rec(key, number, **fields):
    r = copy.deepcopy(BASE)
    r.update(series_key=key, series_number=number, **fields)
    return r


def ge_t1(key="t1", number=3, **kw):
    fields = dict(scan_seq=["GR"], seq_var=["SS", "SK"], scan_opt=["IR_GEMS"], tr_ms=6.0, te_ms=2.4, ti_ms=450.0,
                  flip_deg=13.0, rows=1024, cols=1024, pixel_mm=[0.234375, 0.234375], acq_matrix=[0, 240, 240, 0],
                  acq_rel_s=300.0)
    fields.update(kw)
    return rec(key, number, **fields)


def ge_flair(key="flair", number=5, **kw):
    fields = dict(scan_seq=["SE", "IR"], tr_ms=6000.0, te_ms=120.0, ti_ms=1700.0, flip_deg=90.0, rows=512, cols=512,
                  pixel_mm=[0.5, 0.5], step_mm=0.5, n_positions=352, pos_min=-88.0, pos_max=87.5, extent_mm=176.5,
                  acq_rel_s=600.0)
    fields.update(kw)
    return rec(key, number, **fields)


def ge_t2(key="t2", number=7, **kw):
    fields = dict(mr_acq="2D", scan_seq=["SE"], tr_ms=7342.0, te_ms=101.8, flip_deg=111.0, rows=512, cols=512,
                  pixel_mm=[0.449, 0.449], acq_matrix=[332, 0, 0, 256], phase_dir="COL", thick_mm=4.0, step_mm=4.0,
                  orientation="AX", n_positions=36, pos_min=-70.0, pos_max=70.0, extent_mm=144.0, acq_rel_s=900.0)
    fields.update(kw)
    return rec(key, number, **fields)


def reformat_of(source, key, number, desc_phase=None, **kw):
    fields = {k: source[k] for k in ("mr_acq", "scan_seq", "seq_var", "scan_opt", "tr_ms", "te_ms", "ti_ms",
                                     "flip_deg", "for_hash", "acq_rel_s")}
    fields.update(image_type=["DERIVED", "SECONDARY", "REFORMATTED", "AVERAGE"], orientation="AX", rows=512,
                  cols=512, pixel_mm=[0.5, 0.5], thick_mm=2.0, step_mm=2.0, n_positions=60, pos_min=-60.0,
                  pos_max=58.0, extent_mm=120.0, desc_phase=desc_phase)
    fields.update(kw)
    return rec(key, number, **fields)


def dwi(key="dwi", number=9, dirs=30, b=1000, pe="j-", **kw):
    fields = dict(mr_acq="2D", scan_seq=["EP", "SE"], tr_ms=8000.0, te_ms=85.0, flip_deg=90.0, rows=256, cols=256,
                  pixel_mm=[0.9375, 0.9375], acq_matrix=[128, 0, 0, 128], phase_dir="COL", thick_mm=4.0, step_mm=4.0,
                  orientation="AX", n_positions=36, pos_min=-70.0, pos_max=70.0, extent_mm=144.0, acq_rel_s=1200.0)
    fields.update(kw)
    return rec(key, number, **fields), gradients(dirs, b), pe


def gradients(dirs, b=1000, b0=1):
    vectors = []
    for i in range(dirs):
        z = 1 - (i + 0.5) / dirs  # one hemisphere, so no two vectors are antipodal
        r = (1 - z * z) ** 0.5
        phi = i * 2.399963
        vectors.append((r * __import__("math").cos(phi), r * __import__("math").sin(phi), z))
    bvals = [0] * b0 + [b] * dirs
    rows = [[0.0] * b0 + [v[axis] for v in vectors] for axis in range(3)]
    return si.gradient_stats(bvals, rows, len(bvals))


def vol(r, folder, te=None, image_type=None, dims=None, grads=None, companions=(), pe=None, token=None):
    image_type = list(image_type or r["image_type"])
    token = token or hashlib.sha256(f"{r['series_key']}|{folder}|{te}|{image_type}".encode()).hexdigest()[:16]
    sidecar = {"source_series_key": r["series_key"], "SeriesNumber": r["series_number"], "ImageType": image_type}
    echo = te if te is not None else r.get("te_ms")
    if echo is not None:
        sidecar["EchoTime"] = echo / 1000
    if pe:
        sidecar["PhaseEncodingDirection"] = pe
    if dims is None:
        dims = [3, r.get("cols") or 10, r.get("rows") or 10, r.get("n_positions") or 10, 1, 1, 1, 1]
        if grads:
            dims = [4, dims[1], dims[2], dims[3], grads["n_volumes"], 1, 1, 1]
    return si.Volume(relpath=f"Subjects/S001/20260725/{folder}/S001_20260725_{folder}_{token}.nii.gz",
                     sha256=token * 4, folder=folder, token=token, companions=list(companions), sidecar=sidecar,
                     dims=dims, gradients=grads, series=r)


def dwi_vol(spec, folder="DWI", companions=()):
    r, grads, pe = spec
    return vol(r, folder, grads=grads, pe=pe, companions=companions)


def decide(volumes, profile=None, overrides=None, same_image=None):
    series = {v.series["series_key"]: v.series for v in volumes if v.series}
    session = si.analyze(series, volumes)
    decisions, fates, info = sr.decide_session(session, profile or sr.load_profile(), overrides,
                                               same_image=same_image)
    check_invariant(session, decisions, fates)
    return session, decisions, fates, info


def check_invariant(session, decisions, fates):
    """Each ranked or derived role folder holds at most one acquisition or derived group (6.6)."""
    owners = {}
    for v in session.volumes:
        fate = fates[v]
        if fate["fate"] in ("selected", "selected_derived") and v.role not in si.KEPT_ROLES:
            owners.setdefault(fate["folder"], set())
            if fate["fate"] == "selected":
                owners[fate["folder"]].add(v.acq.id)
            elif v.group.parent is None or v.group.parent.id not in {a.id for a in session.acquisitions
                                                                     if any(fates[m]["fate"] == "selected" for m in a.members)}:
                owners[fate["folder"]].add(v.group.id)
    assert all(len(ids) <= 1 for ids in owners.values()), owners


def by_series(session, key):
    return [v for v in session.volumes if v.series and v.series["series_key"] == key]


def fate_of(session, fates, key):
    return {fates[v]["fate"] for v in by_series(session, key)}, {fates[v]["folder"] for v in by_series(session, key)}


# ---- identity ----------------------------------------------------------------------------------------------

def test_ge_3d_t1_native_family_and_native_resolution():
    r = ge_t1()
    assert si.structural_family({"mr_acq": "3D", "scan_seq": r["scan_seq"], "seq_var": r["seq_var"],
                                 "scan_opt": r["scan_opt"], "tr": 6.0, "te": 2.4, "ti": 450.0}) == "T1_3D_IRGRE"
    sampling = si.native_sampling(r)
    assert sampling["inplane"] == [(1.0, 1.0)] and sampling["max"] == 1.0 and sampling["interpolated"]


@pytest.mark.parametrize('params, family', [
    # Siemens MPRAGE exported without IR or MP: the inversion time shows the preparation.
    ({'mr_acq': '3D', 'scan_seq': ['GR'], 'seq_var': ['SK'], 'tr': 1600.0, 'te': 2.68, 'ti': 900.0}, 'T1_3D_IRGRE'),
    # GE research mode gives RM instead of GR.
    ({'mr_acq': '3D', 'scan_seq': ['RM', 'IR'], 'seq_var': ['NONE'], 'tr': 2462.1, 'te': 2.84, 'ti': 1000.0},
     'T1_3D_IRGRE'),
    # Philips 3D T1 TFE: magnetization prepared, no inversion time, the TR of one shot.
    ({'mr_acq': '3D', 'scan_seq': ['GR'], 'seq_var': ['MP'], 'tr': 6.5, 'te': 2.95, 'ti': None}, 'T1_3D_IRGRE'),
    # Philips inversion-recovery spin echo gives IR without SE: T1-FLAIR and FLAIR.
    ({'mr_acq': '2D', 'scan_seq': ['IR'], 'seq_var': ['SK'], 'tr': 2000.0, 'te': 20.0, 'ti': 800.0}, 'T1_2D_IR'),
    ({'mr_acq': '2D', 'scan_seq': ['IR'], 'seq_var': ['SK'], 'tr': 11000.0, 'te': 125.0, 'ti': 2800.0}, 'FLAIR_2D'),
    # Siemens SPACE FLAIR exported without IR: an inversion time is not a T2.
    ({'mr_acq': '3D', 'scan_seq': ['SE'], 'seq_var': ['SP', 'SK'], 'tr': 7000.0, 'te': 428.0, 'ti': 2050.0}, 'FLAIR_3D'),
    # GE research-mode fast spin echo.
    ({'mr_acq': '2D', 'scan_seq': ['RM'], 'seq_var': ['OSP'], 'tr': 4976.0, 'te': 124.0, 'ti': None}, 'T2_2D_TSE'),
    # Unchanged: TI 0 is no inversion; a short-TE spin echo, a T2* GRE and a 2D FLASH are no structural family.
    ({'mr_acq': '2D', 'scan_seq': ['SE'], 'seq_var': ['SK'], 'tr': 4500.0, 'te': 100.0, 'ti': 0.0}, 'T2_2D_TSE'),
    ({'mr_acq': '2D', 'scan_seq': ['SE'], 'seq_var': ['SK'], 'tr': 4050.0, 'te': 9.0, 'ti': 0.0}, None),
    ({'mr_acq': '2D', 'scan_seq': ['GR'], 'seq_var': ['SP'], 'tr': 603.0, 'te': 20.0, 'ti': None}, None),
    ({'mr_acq': '2D', 'scan_seq': ['GR'], 'seq_var': ['SP'], 'tr': 250.0, 'te': 2.46, 'ti': None}, None),
    ({'mr_acq': '3D', 'scan_seq': ['GR'], 'seq_var': ['SP'], 'tr': 25.0, 'te': 4.0, 'ti': None}, 'T1_3D_GRE'),
    # Rules revision 5: a Skyra MPRAGE with TR 3000 ms is in; one ms more is not.
    ({'mr_acq': '3D', 'scan_seq': ['GR', 'IR'], 'seq_var': ['SK', 'SP', 'MP'], 'tr': 3000.0, 'te': 3.0, 'ti': 900.0},
     'T1_3D_IRGRE'),
    ({'mr_acq': '3D', 'scan_seq': ['GR', 'IR'], 'seq_var': ['SK', 'SP', 'MP'], 'tr': 3001.0, 'te': 3.0, 'ti': 900.0},
     None),
])
def test_structural_family_vendor_conventions(params, family):
    """Header conventions from real GE, Siemens and Philips exports (2026-11-19)."""
    assert si.structural_family(params) == family


def test_agent_tag_on_every_series_is_judged_per_session_of_a_visit():
    """In a visit each session is its own exam: the agent tag on all of one session's series is exam-wide."""
    plain = {'series_key': 'a', 'contrast_agent': False}
    tagged = [{'series_key': k, 'contrast_agent': True} for k in ('b', 'c')]
    assert si.series_phases([plain, *tagged])['b'] == ('post', 'agent_tag')  # one exam
    visit = [dict(plain, visit_part=0), *(dict(s, visit_part=1) for s in tagged)]
    assert si.series_phases(visit)['b'] == ('unknown', 'agent_tag_exam_wide')


def test_agent_tag_on_every_series_is_judged_per_sitting():
    """Rules revision 7: the sessions of one sitting (separate exports of one exam) are one exam. A tagged series
    alone in its session is post when the sitting holds an untagged one; sittings stay separate exams."""
    plain = {'series_key': 'a', 'contrast_agent': False}
    tagged = [{'series_key': k, 'contrast_agent': True} for k in ('b', 'c')]
    one = [dict(plain, visit_part=0, visit_sitting=0), *(dict(s, visit_part=1, visit_sitting=0) for s in tagged)]
    assert si.series_phases(one)['b'] == ('post', 'agent_tag')
    two = [dict(plain, visit_part=0, visit_sitting=0), *(dict(s, visit_part=1, visit_sitting=1) for s in tagged)]
    assert si.series_phases(two)['b'] == ('unknown', 'agent_tag_exam_wide')


def test_usable_numbers_group_and_unshift_by_sitting():
    """A sitting keeps the scanner's numbers across its sessions: a copy at one time keeps its number, a number
    shared by series of one sitting acquired apart cannot order series, and 0 is a placeholder in every sitting."""
    def r(key, number, t, part, sitting):
        return {'series_key': key, 'series_number': number, 'acq_rel_s': t, 'visit_part': part,
                'visit_sitting': sitting}

    records = [r('a', 5, 600.0, 0, 0), r('b', 5, 600.0, 1, 0), r('c', 7, 100.0, 0, 0), r('d', 7, 900.0, 1, 0),
               r('e', 1_000_000, 86400.0, 2, 1), r('f', 1_000_007, 86500.0, 2, 1)]
    assert si.usable_numbers(records) == {'a': 5, 'b': 5, 'c': None, 'd': None, 'e': None, 'f': 1_000_007}


def test_native_sampling_phase_direction_and_missing_fields():
    flair = rec("f", 1, rows=256, cols=224, pixel_mm=[1.0, 1.0], acq_matrix=[256, 0, 0, 202], phase_dir="ROW",
                thick_mm=1.05)
    row, col = si.native_sampling(flair)["inplane"][0]
    assert round(row, 2) == 1.11 and col == 1.0
    assert si.native_sampling(dict(flair, phase_dir="COL"))["inplane"][0] == (224 / 256, 256 / 202)
    both = si.native_sampling(dict(flair, phase_dir=None))["inplane"]
    assert len(both) == 2
    tier = {"name": "3d", "families": ["FLAIR_3D"], "max_in_plane_mm": 1.2, "max_slice_mm": 1.5}
    assert sr.assign_tier("FLAIR_3D", [tier], si.native_sampling(dict(flair, phase_dir=None)))[0] is None
    assert sr.assign_tier("FLAIR_3D", [tier], si.native_sampling(dict(flair, phase_dir=None)))[1] == ["native_unknown"]
    assert sr.assign_tier("FLAIR_3D", [tier], si.native_sampling(dict(flair, acq_matrix=None)))[1] == ["native_unknown"]
    assert sr.assign_tier("FLAIR_3D", [dict(tier, max_in_plane_mm=0.5)], si.native_sampling(flair))[1] == ["too_coarse"]


def test_role_order_keeps_specialized_labels_and_flags_conflicts():
    qsm = rec("q", 2, mr_acq="3D", scan_seq=["GR"], tr_ms=40.0, flip_deg=15.0, echoes=[
        {"te_ms": 4.0, "echo_number": 1, "n_instances": 60}, {"te_ms": 12.0, "echo_number": 2, "n_instances": 60}])
    tof = rec("tof", 3, mr_acq="3D", scan_seq=["GR"], tr_ms=22.0, te_ms=3.4, flip_deg=18.0)
    flair_as_t1 = ge_flair("ft1", 4)
    unknown = rec("u", 5, mr_acq=None, scan_seq=[])
    session, decisions, fates, _ = decide([vol(qsm, "QSM", te=4.0), vol(qsm, "QSM", te=12.0), vol(tof, "MRA"),
                                           vol(flair_as_t1, "T1"), vol(unknown, "T1")])
    q = by_series(session, "q")
    assert {v.role for v in q} == {"QSM"}  # multi-echo, so never T1_3D_GRE
    [t] = by_series(session, "tof")
    assert t.role == "MRA" and fates[t]["fate"] == "kept" and "label_parameter_conflict" in t.warnings
    [f] = by_series(session, "ft1")
    assert f.role == "FLAIR" and "label_parameter_conflict" in f.warnings
    assert decisions["FLAIR"]["outcome"] == "review_required" and "label_parameter_conflict" in decisions["FLAIR"]["reasons"]
    [u] = by_series(session, "u")
    assert u.role == "T1" and u.family == "UNCLASSIFIED"


def test_diffusion_b0_is_not_t2_and_gradients_make_it_dwi():
    b0 = rec("b0", 2, mr_acq="2D", scan_seq=["EP", "SE"], tr_ms=6000.0, te_ms=80.0)
    assert si.structural_family({"mr_acq": "2D", "scan_seq": ["EP", "SE"], "tr": 6000.0, "te": 80.0}) is None
    session, *_ = decide([vol(b0, "OTHER", grads=si.gradient_stats([0, 0], [[0, 0]] * 3, 2))])
    assert session.volumes[0].role == "DWI" and session.volumes[0].family == "DWI_B0_ONLY"


def test_dual_echo_series_is_one_acquisition_and_unmatched_echo_is_missing_evidence():
    r = rec("pdt2", 4, mr_acq="2D", scan_seq=["SE"], tr_ms=3000.0, flip_deg=90.0, orientation="AX",
            echoes=[{"te_ms": 12.0, "echo_number": 1, "n_instances": 30},
                    {"te_ms": 96.0, "echo_number": 2, "n_instances": 50}], n_positions=50, thick_mm=3.0, step_mm=3.0,
            extent_mm=150.0, pos_min=0.0, pos_max=147.0)
    session, decisions, _, _ = decide([vol(r, "T2", te=12.0), vol(r, "T2", te=96.0)])
    pd, t2 = sorted(session.volumes, key=lambda v: v.te)
    assert pd.family == "UNCLASSIFIED" and t2.family == "T2_2D_TSE" and pd.acq is t2.acq
    # The acquisition takes its family from the first (PD) echo, which names none, so T2 goes to review (5.5; the
    # owner's HC-08 ruling, round 4 finding R4-F-016; test updated with the owner's approval 2026-11-25).
    assert t2.acq.family == "UNCLASSIFIED" and decisions["T2"]["outcome"] == "review_required"
    assert decisions["T2"]["reasons"] == ["metadata_unavailable(1)"]
    session, *_ = decide([vol(r, "T2", te=50.0)])
    assert "metadata_unavailable" in session.volumes[0].issues


def test_derived_kinds():
    t1 = ge_t1()
    adc = rec("adc", 901, mr_acq="2D", scan_seq=["EP", "SE"], image_type=["ORIGINAL", "PRIMARY", "OTHER"])
    tracew = rec("tw", 902, mr_acq="2D", image_type=["ORIGINAL", "PRIMARY", "DIFFUSION", "TRACEW"])
    minip = rec("mip", 903, image_type=["DERIVED", "PRIMARY", "MIN IP"])
    session, *_ = decide([vol(t1, "T1"), vol(reformat_of(t1, "ref", 300), "T1"), vol(adc, "ADC"),
                          vol(tracew, "DWI"), vol(minip, "SWI_MINIP")])
    kinds = {v.series["series_key"]: v.kind for v in session.volumes}
    assert kinds == {"t1": "native", "ref": "reformat", "adc": "map", "tw": "map", "mip": "projection"}
    assert "derived_by_role" in by_series(session, "adc")[0].warnings


def test_gradient_statistics():
    tensor = gradients(30)
    assert tensor["n_dirs"] == 30 and tensor["b0"] == 1 and tensor["shells"] == [1000] and not tensor["mismatch"]
    trace = si.gradient_stats([0, 1000, 1000, 1000], [[0, 0, 0, 0]] * 3, 4)
    assert trace["n_dirs"] == 0 and si.dwi_family(trace, 6) == "DWI_TRACE"
    antipodal = si.gradient_stats([1000, 1000], [[1, -1], [0, 0], [0, 0]], 2)
    assert antipodal["n_dirs"] == 1
    assert si.gradient_stats([0, 40, 1000], [[0, 0, 1], [0, 0, 0], [0, 0, 0]], 3)["b0"] == 2
    assert si.gradient_stats([0, 1000], [[0, 1], [0, 0], [0, 0]], 3)["mismatch"]
    assert si.dwi_family(None, 6) == "DWI_UNKNOWN"


def test_grouping_magnitude_phase_echoes_and_duplicates():
    mag = rec("mag", 10, tr_ms=40.0, flip_deg=15.0, orientation="AX", n_positions=60, pos_min=0.0, pos_max=59.0,
              acq_rel_s=2000.0, echoes=[{"te_ms": t, "echo_number": i + 1, "n_instances": 60}
                                        for i, t in enumerate((5.0, 10.0, 15.0, 20.0))])
    phase = dict(copy.deepcopy(mag), series_key="pha", series_number=11, parts={"phase": 240})
    vols = [vol(mag, "SWI", te=t) for t in (5.0, 10.0, 15.0, 20.0)]
    vols += [vol(phase, "SWI_PHASE", te=t, image_type=["ORIGINAL", "PRIMARY", "P", "ND"]) for t in (5.0, 10.0, 15.0, 20.0)]
    session, decisions, fates, _ = decide(vols)
    [acq] = session.acquisitions
    assert acq.has_phase and acq.n_echoes == 4 and len(acq.members) == 8
    assert decisions["SWI"]["outcome"] == "selected"
    assert {fates[v]["folder"] for v in vols if v.part == "phase"} == {"SWI_PHASE"}
    t1 = ge_t1()
    copy_t1 = dict(copy.deepcopy(t1), series_key="t1copy", series_number=1)
    session, decisions, *_ = decide([vol(t1, "T1"), vol(copy_t1, "OTHER")], profile=REVIEW_DUPLICATES)
    assert decisions["T1"]["outcome"] == "review_required" and decisions["T1"]["reasons"] == ["duplicate_series"]
    lower = next(a for a in session.acquisitions if a.primary.series["series_key"] == "t1copy")
    assert decisions["T1"]["rule_recommendation"] == lower.id


def test_linking_ladder():
    pre, post = ge_t1("pre", 3, acq_rel_s=300.0), ge_t1("post", 12, acq_rel_s=1800.0, contrast_agent=True)
    ref_pre = reformat_of(pre, "rpre", 300, desc_phase="pre")
    ref_post = reformat_of(post, "rpost", 1200)
    session, *_ = decide([vol(pre, "T1"), vol(post, "T1_POST"), vol(ref_pre, "T1"), vol(ref_post, "T1_POST")])
    groups = {g.series["series_key"]: g for g in session.groups}
    assert groups["rpre"].link_state == "linked" and groups["rpre"].link_rung == "acquisition_time"
    assert groups["rpre"].parent.primary.series["series_key"] == "pre"
    assert groups["rpost"].parent.primary.series["series_key"] == "post"
    a, b = dwi("a", 9, dirs=3), dwi("b", 10, dirs=30)
    same = dict(copy.deepcopy(a[0]), series_key="adc", series_number=901, image_type=["ORIGINAL", "PRIMARY", "OTHER"])
    session, *_ = decide([dwi_vol(a), dwi_vol(b), vol(same, "ADC")])
    assert session.groups[0].link_state == "ambiguous"
    foreign = dict(copy.deepcopy(same), for_hash="F2")
    session, *_ = decide([dwi_vol(a), vol(foreign, "ADC")])
    assert session.groups[0].link_state == "unlinked" and session.groups[0].link_rung == "frame_of_reference"
    skipped = dict(copy.deepcopy(same), for_hash=None)
    session, *_ = decide([dwi_vol(dwi("c", 9, dirs=3, rows=128, cols=128)), dwi_vol(a), vol(skipped, "ADC")])
    assert session.groups[0].link_rung == "geometry"
    referenced = dict(copy.deepcopy(same), ref_series_keys=["b"])
    session, *_ = decide([dwi_vol(a), dwi_vol(b), vol(referenced, "ADC")])
    assert session.groups[0].link_rung == "reference" and session.groups[0].parent.primary.series["series_key"] == "b"
    swi = rec("swi", 10, tr_ms=40.0, te_ms=20.0, flip_deg=15.0, orientation="AX", n_positions=60, pos_min=0.0,
              pos_max=106.2, step_mm=1.8, thick_mm=1.8, extent_mm=108.0)
    minip = rec("mip", 11, tr_ms=40.0, te_ms=20.0, flip_deg=15.0, orientation="AX", n_positions=14, pos_min=4.0,
                pos_max=100.0, thick_mm=8.0, step_mm=7.4, image_type=["DERIVED", "PRIMARY", "MIN IP"])
    session, *_ = decide([vol(swi, "SWI"), vol(rec("other", 20, mr_acq="2D", orientation="COR", tr_ms=40.0,
                                                   te_ms=20.0, flip_deg=15.0), "SWI"), vol(minip, "SWI_MINIP")])
    assert session.groups[0].link_state == "linked" and session.groups[0].link_rung == "z_range"


def test_contrast_rules():
    t1 = ge_t1(bolus_rel_s=100.0)
    session, *_ = decide([vol(t1, "T1")])
    assert (session.acquisitions[0].phase, session.acquisitions[0].evidence) == ("post", "bolus_time")
    session, *_ = decide([vol(ge_t1(bolus_rel_s=400.0), "T1")])
    assert (session.acquisitions[0].phase, session.acquisitions[0].evidence) == ("pre", "bolus_time")
    everything = [vol(ge_t1(contrast_agent=True), "T1"), vol(ge_t2(contrast_agent=True), "T2")]
    session, decisions, *_ = decide(everything)
    assert {(a.phase, a.evidence) for a in session.acquisitions} == {("unknown", "agent_tag_exam_wide")}
    assert decisions["T1"]["outcome"] == "review_required" and decisions["T1"]["reasons"] == ["contrast_unknown"]
    session, decisions, *_ = decide([vol(ge_t1(desc_phase="post"), "T1")])
    assert decisions["T1_POST"]["outcome"] == "selected" and session.acquisitions[0].evidence == "description"
    timing = [vol(ge_t1(), "T1"), vol(ge_t2(contrast_agent=True), "T2"), vol(ge_flair(acq_rel_s=1500.0, number=8), "FLAIR")]
    session, decisions, *_ = decide(timing)
    phases = {a.role: (a.phase, a.evidence) for a in session.acquisitions}
    assert phases == {"T1": ("pre", "timing"), "T2": ("post", "agent_tag"), "FLAIR": ("post", "timing")}
    assert "contrast_by_timing" in decisions["T1"]["warnings"]
    review = sr.load_profile({"contrast_unknown": "review"})
    session = si.analyze({"t1": ge_t1()}, [vol(ge_t1(), "T1")], contrast_unknown="review")
    decisions, _, _ = sr.decide_session(session, review)
    assert decisions["T1"]["outcome"] == "review_required" and decisions["T1"]["reasons"] == ["contrast_unknown"]


def test_mixed_series_volumes_are_set_aside_unless_chosen():
    t1, flair = ge_t1(), ge_flair()
    mixed = {"series_key": "copy", "series_number": 1, "manufacturer": "GE", "model": "", "field_t": 3.0,
             "n_instances": 723, "n_stacks": 13, "mixed": True}
    copy_t1 = si.Volume(relpath="Subjects/S001/20260725/OTHER/S001_20260725_OTHER_c1.nii.gz", sha256="c1" * 32,
                        folder="OTHER", token="c1", companions=[], dims=[3, 1024, 1024, 176],
                        gradients=None, series=mixed,
                        sidecar={"source_series_key": "copy", "MRAcquisitionType": "3D", "ScanningSequence": "GR_IR",
                                 "SequenceVariant": "SS_SK", "RepetitionTime": 0.006, "EchoTime": 0.0024,
                                 "InversionTime": 0.45, "ImageType": ["ORIGINAL", "PRIMARY"]})
    session, decisions, fates, info = decide([vol(t1, "T1"), vol(flair, "FLAIR"), copy_t1])
    assert copy_t1.role == "T1" and "mixed_series" in copy_t1.issues
    assert decisions["T1"]["decided_by"] == "only_eligible" and fates[copy_t1]["fate"] == "excluded"
    session, decisions, *_ = decide([copy_t1])
    assert decisions["T1"]["outcome"] == "review_required"
    chosen = {"T1": {"choose": copy_t1.acq.id, "none": False, "exclude": set()}}
    session, decisions, fates, _ = decide([copy_t1], overrides=chosen)
    assert decisions["T1"]["outcome"] == "selected" and fates[copy_t1]["folder"] == "T1"


# ---- census sessions ------------------------------------------------------------------------------------------

def census_ge_session():
    t1, flair, t2 = ge_t1(), ge_flair(), ge_t2()
    return [vol(t1, "T1"), vol(reformat_of(t1, "t1ax", 300, desc_phase="pre"), "T1"), vol(flair, "FLAIR"),
            vol(reformat_of(flair, "flax", 500), "FLAIR"), vol(reformat_of(flair, "flcor", 501, orientation="COR"), "FLAIR"),
            vol(t2, "T2")]


def test_census_ge_session():
    session, decisions, fates, _ = decide(census_ge_session())
    assert decisions["T1"]["outcome"] == "selected" and decisions["T1"]["decided_by"] == "only_eligible"
    assert decisions["FLAIR"]["outcome"] == "selected" and "overlapping_slices" in decisions["FLAIR"]["warnings"]
    assert (decisions["T2"]["outcome"], decisions["T2"]["tier"][1]["name"]) == ("selected_fallback", "2d_clinical")
    assert fate_of(session, fates, "t1ax") == ({"reformat"}, {"OTHER/T1"})
    assert fate_of(session, fates, "flcor") == ({"reformat"}, {"OTHER/FLAIR"})
    assert next(a for a in session.acquisitions if a.role == "T1").evidence == "reformat_description"
    assert "interpolated_grid" in decisions["T1"]["warnings"]


def test_census_session_f_pre_and_post_t1():
    pre, post = ge_t1("pre", 3), ge_t1("post", 12, acq_rel_s=1800.0, contrast_agent=True)
    t1flair = rec("t1flair", 14, mr_acq="2D", scan_seq=["SE", "IR"], tr_ms=2000.0, te_ms=21.0, ti_ms=889.0,
                  contrast_agent=True, rows=512, cols=512, pixel_mm=[0.45, 0.45], acq_matrix=[320, 0, 0, 224],
                  phase_dir="COL", thick_mm=5.0, step_mm=6.0, orientation="AX", n_positions=24, extent_mm=143.0,
                  acq_rel_s=2100.0)
    vols = [vol(pre, "T1"), vol(reformat_of(pre, "rpre", 300, desc_phase="pre"), "T1"), vol(post, "T1_POST"),
            vol(reformat_of(post, "rpost1", 1200), "T1_POST"), vol(reformat_of(post, "rpost2", 1201), "T1_POST"),
            vol(t1flair, "T1_POST"), vol(ge_t2(contrast_agent=True), "T2")]
    session, decisions, fates, _ = decide(vols)
    assert decisions["T1"]["candidate_id"] == by_series(session, "pre")[0].acq.id
    assert decisions["T1_POST"]["candidate_id"] == by_series(session, "post")[0].acq.id
    assert decisions["T1_POST"]["decided_by"] == "tier"
    assert fate_of(session, fates, "t1flair") == ({"alternative"}, {"OTHER/T1_POST"})
    assert fate_of(session, fates, "rpost1") == ({"reformat"}, {"OTHER/T1_POST"})


def test_census_session_g_split_mpr_and_presumed_precontrast():
    t1 = ge_t1(manufacturer="SIEMENS", tr_ms=2200.0, ti_ms=900.0, te_ms=2.9, scan_seq=["GR", "IR"], seq_var=["SK", "SP", "MP"],
               scan_opt=[], image_type=["ORIGINAL", "PRIMARY", "M", "NORM", "DIS2D"], rows=256, cols=256,
               pixel_mm=[1.0, 1.0], acq_matrix=[0, 256, 256, 0])
    mpr = reformat_of(t1, "mpr", 301, image_type=["DERIVED", "SECONDARY", "MPR", "CSA MPR", "NORM", "DIS2D"])
    one, big = vol(mpr, "T1", dims=[3, 484, 484, 1], token="a" * 16), vol(mpr, "T1", dims=[3, 256, 256, 177], token="b" * 16)
    session, decisions, fates, _ = decide([vol(t1, "T1"), one, big])
    assert decisions["T1"]["outcome"] == "selected" and "contrast_presumed_pre" in decisions["T1"]["warnings"]
    assert {fates[one]["folder"], fates[big]["folder"]} == {"OTHER/T1"}


def session_d(**t1_kw):
    common = dict(manufacturer="SIEMENS", field_t=1.5, mr_acq="2D", rows=192, cols=256, pixel_mm=[1.25, 1.25],
                  acq_matrix=[256, 0, 0, 192], phase_dir="COL", thick_mm=5.0, step_mm=5.5)
    t1ax = rec("t1ax", 2, scan_seq=["SE"], tr_ms=540.0, te_ms=12.0, orientation="AX", n_positions=24, extent_mm=131.5,
               acq_rel_s=100.0, **common)
    t1sag = rec("t1sag", 3, scan_seq=["SE"], tr_ms=540.0, te_ms=12.0, orientation="SAG", n_positions=25,
                extent_mm=137.0, acq_rel_s=200.0, **common)
    flairs = [rec(f"fl{o}", 4 + i, scan_seq=["SE", "IR"], tr_ms=8000.0, te_ms=100.0, ti_ms=2500.0, orientation=o,
                  n_positions=24, extent_mm=131.5, acq_rel_s=300.0 + i * 100, **common)
              for i, o in enumerate(("COR", "AX", "SAG"))]
    return [vol(t1ax, "T1"), vol(t1sag, "T1")] + [vol(f, "FLAIR") for f in flairs]


def test_census_session_d_2d_fallbacks_and_3d_only():
    session, decisions, fates, _ = decide(session_d())
    for role, tier in (("T1", "2d"), ("FLAIR", "2d_legacy")):
        d = decisions[role]
        assert (d["outcome"], d["decided_by"], d["tier"][1]["name"]) == ("selected_fallback", "orientation", tier)
        assert d["winner"].primary.s("orientation") == "AX"
    session, decisions, fates, _ = decide(session_d() + [dwi_vol(dwi())], profile=THREE_D)
    for role in ("T1", "FLAIR"):
        assert decisions[role]["outcome"] == "no_eligible_candidate"
        assert decisions[role]["reasons"][0].startswith("not_3d(")
    assert decisions["DWI"]["outcome"] == "selected"
    assert {fates[v]["folder"] for v in session.volumes if v.role == "FLAIR"} == {"OTHER/FLAIR"}
    off = sr.load_profile({"roles": {"T1": {"tiers": [sr.DEFAULT_PROFILE["roles"]["T1"]["tiers"][0]]}}})
    _, decisions, _, _ = decide(session_d(), profile=off)
    assert decisions["T1"]["outcome"] == "no_eligible_candidate" and decisions["T1"]["reasons"] == ["family_not_enabled(2)"]


def test_coarse_3d_t1_falls_back_to_the_any_tier():
    """Past the 3D tiers' slice limit (1.5 mm since rules revision 6, 1.3 mm before, when this test used 1.5)."""
    _, decisions, _, _ = decide([vol(ge_t1(thick_mm=1.6, step_mm=1.6), "T1")])
    assert (decisions["T1"]["outcome"], decisions["T1"]["tier"][1]["name"]) == ("selected_fallback", "any")


def test_artist_flair_with_overlapping_slices_is_3d_tier():
    flair = ge_flair(thick_mm=1.39, step_mm=0.7, rows=256, cols=256, pixel_mm=[1.0, 1.0], acq_matrix=[0, 250, 250, 0])
    _, decisions, _, _ = decide([vol(flair, "FLAIR")])
    assert decisions["FLAIR"]["tier"][1]["name"] == "3d" and "overlapping_slices" in decisions["FLAIR"]["warnings"]


# ---- ranking and repeats -------------------------------------------------------------------------------------

def test_repeats_follow_the_repeat_policy():
    first, second = ge_t1("a", 3, acq_rel_s=300.0, for_hash="F1"), ge_t1("b", 7, acq_rel_s=900.0, for_hash="F2")
    session, decisions, fates, _ = decide([vol(first, "T1"), vol(second, "T1")])
    later = by_series(session, "b")[0].acq.id
    assert decisions["T1"]["outcome"] == "review_required" and decisions["T1"]["reasons"] == ["repeat_needs_review"]
    assert decisions["T1"]["rule_recommendation"] == later
    assert {fates[v]["fate"] for v in session.volumes} == {"pending_review"}
    for policy, key in (("later", "b"), ("earlier", "a")):
        session, decisions, _, _ = decide([vol(first, "T1"), vol(second, "T1")],
                                          profile=sr.load_profile({"repeat_policy": policy}))
        assert decisions["T1"]["candidate_id"] == by_series(session, key)[0].acq.id
        assert "repeat_order_tiebreak" in decisions["T1"]["warnings"]
    swapped = ge_t1("b", 1, acq_rel_s=900.0, for_hash="F2")
    _, decisions, _, _ = decide([vol(first, "T1"), vol(swapped, "T1")])
    assert decisions["T1"]["reasons"] == ["order_unreliable"]


# ---- duplicate copies (rules revision 4) ---------------------------------------------------------------------

class Comparer:
    """A same_image stand-in: records the series of every pair it is asked about; a pair differs when either
    volume belongs to a series in ``differ``."""

    def __init__(self, differ=()):
        self.differ, self.calls = set(differ), []

    def __call__(self, a, b):
        pair = (a.series["series_key"], b.series["series_key"])
        self.calls.append(pair)
        return not self.differ & set(pair)


def never(a, b):
    raise AssertionError(f"same_image called for {a.relpath} and {b.relpath}")


def t1_copies(*numbers, **kw):
    """The GE T1 (series 3) and copies of it under other series numbers: one acquisition identity."""
    t1 = ge_t1(**kw)
    return [t1] + [dict(copy.deepcopy(t1), series_key=f"copy{n}", series_number=n) for n in numbers]


def acq_of(session, key):
    return by_series(session, key)[0].acq.id


def in_sitting(r, part, sitting=0, **fields):
    """A record as command.visit_series merges it: from session part, in sitting sitting."""
    return dict(copy.deepcopy(r), visit_part=part, visit_sitting=sitting, **fields)


def test_copies_in_two_sessions_of_one_sitting_are_duplicates():
    """Each export of an exam renames its frame of reference (rules revision 7): a copy in another session of the
    sitting is the same acquisition all the same. Every other identity test stays, and elsewhere so does the frame."""
    t1 = ge_t1()
    other = dict(copy.deepcopy(t1), series_key="t1copy", for_hash="F2")
    a, b = vol(in_sitting(t1, 0), "T1"), vol(in_sitting(other, 1), "T1")
    assert si._identity_match(a, b)
    assert not si._identity_match(a, vol(in_sitting(other, 1, acq_rel_s=302.0), "T1"))  # times 2 s apart
    assert not si._identity_match(a, vol(in_sitting(other, 1, pos_max=87.5), "T1"))  # positions 0.5 mm apart
    assert not si._identity_match(a, vol(in_sitting(other, 0), "T1"))  # one session: one frame
    assert not si._identity_match(a, vol(in_sitting(other, 1, 1), "T1"))  # two sittings: two exams
    assert not si._identity_match(vol(dict(t1, visit_part=0), "T1"), vol(dict(other, visit_part=1), "T1"))
    same = Comparer()
    session, decisions, fates, _ = decide([a, b], same_image=same)
    assert by_series(session, "t1")[0].acq.duplicate_of == {acq_of(session, "t1copy")}
    d = decisions["T1"]
    assert (d["outcome"], d["decided_by"], d["reasons"]) == ("selected", "duplicate_copy", [])
    assert len(same.calls) == 1


def test_the_same_pair_in_two_sittings_is_a_repeat_as_before():
    """Two studies on one day (two sittings): the later sitting's times and numbers are moved, and the frames differ,
    so the pair is a repeat as in 0.18.0."""
    t1 = ge_t1()
    later = in_sitting(dict(t1, series_key="t1b", for_hash="F2"), 1, 1, acq_rel_s=86700.0, series_number=1_000_003)
    session, decisions, *_ = decide([vol(in_sitting(t1, 0), "T1"), vol(later, "T1")])
    assert len(session.acquisitions) == 2 and not any(a.duplicate_of for a in session.acquisitions)
    d = decisions["T1"]
    assert (d["outcome"], d["reasons"], d["rule_recommendation"]) == \
        ("review_required", ["repeat_needs_review"], acq_of(session, "t1b"))


def test_frame_of_reference_rung_passes_a_parent_in_another_session_of_the_sitting():
    t1 = ge_t1("t1", 3, acq_rel_s=300.0)
    ref = in_sitting(reformat_of(t1, "ref", 300, for_hash="F2"), 1)
    session, *_ = decide([vol(in_sitting(t1, 0), "T1"), vol(ref, "T1")])
    [group] = session.groups
    assert (group.link_state, group.link_rung) == ("linked", "frame_of_reference")
    assert group.parent.primary.series["series_key"] == "t1"
    session, *_ = decide([vol(in_sitting(t1, 0), "T1"), vol(dict(ref, visit_sitting=1), "T1")])
    assert (session.groups[0].link_state, session.groups[0].link_rung) == ("unlinked", "frame_of_reference")


def test_duplicate_copies_select_the_lower_series_once_compared():
    same = Comparer()
    session, decisions, fates, _ = decide([vol(r, "T1") for r in t1_copies(1003)], same_image=same)
    d = decisions["T1"]
    assert (d["outcome"], d["decided_by"], d["candidate_id"], d["rule_recommendation"], d["reasons"]) == \
        ("selected", "duplicate_copy", acq_of(session, "t1"), acq_of(session, "t1"), [])
    assert "duplicate_copy_tiebreak" in d["warnings"]
    assert same.calls == [("t1", "copy1003")]
    assert fate_of(session, fates, "t1") == ({"selected"}, {"T1"})
    assert fate_of(session, fates, "copy1003") == ({"alternative"}, {"OTHER/T1"})


def test_duplicate_copies_in_a_fallback_tier_are_selected_fallback():
    t1ax = session_d()[0].series
    copy_ax = dict(copy.deepcopy(t1ax), series_key="t1axcopy", series_number=1002)
    _, decisions, _, _ = decide([vol(t1ax, "T1"), vol(copy_ax, "T1")], same_image=Comparer())
    d = decisions["T1"]
    assert (d["outcome"], d["decided_by"], d["tier"][1]["name"]) == ("selected_fallback", "duplicate_copy", "2d")


def test_identical_copy_files_match_without_being_read():
    for same in (never, None):
        a, b = (vol(r, "T1") for r in t1_copies(1003))
        b.sha256 = a.sha256
        _, decisions, _, _ = decide([a, b], same_image=same)
        assert (decisions["T1"]["outcome"], decisions["T1"]["decided_by"]) == ("selected", "duplicate_copy")


def test_duplicate_policy_review_keeps_duplicate_series_and_reads_nothing():
    session, decisions, fates, _ = decide([vol(r, "T1") for r in t1_copies(1003)], profile=REVIEW_DUPLICATES,
                                          same_image=never)
    d = decisions["T1"]
    assert (d["outcome"], d["reasons"], d["decided_by"], d["candidate_id"]) == \
        ("review_required", ["duplicate_series"], "", "")
    assert d["rule_recommendation"] == acq_of(session, "t1") and "duplicate_copy_tiebreak" not in d["warnings"]
    assert {fates[v]["fate"] for v in session.volumes} == {"pending_review"}


def test_duplicate_copies_that_differ_go_to_review():
    # Without a comparer only identical files can match, so these copies differ as well.
    for same in (Comparer(differ={"copy1003"}), None):
        session, decisions, fates, _ = decide([vol(r, "T1") for r in t1_copies(1003)], same_image=same)
        d = decisions["T1"]
        assert (d["outcome"], d["reasons"], d["decided_by"], d["candidate_id"]) == \
            ("review_required", ["duplicate_copies_differ"], "", "")
        assert d["rule_recommendation"] == acq_of(session, "t1")
        assert {fates[v]["fate"] for v in session.volumes} == {"pending_review"}


def test_duplicate_copies_whose_members_do_not_pair_go_to_review_unread():
    echoes = [{"te_ms": t, "echo_number": i + 1, "n_instances": 176} for i, t in enumerate((2.4, 5.0))]
    dual = ge_t1(te_ms=None, echoes=echoes)
    single = dict(copy.deepcopy(ge_t1()), series_key="copy1003", series_number=1003)
    session, decisions, _, _ = decide([vol(dual, "T1", te=2.4), vol(dual, "T1", te=5.0), vol(single, "T1")],
                                      same_image=never)
    assert sorted(len(a.members) for a in session.acquisitions) == [1, 2]
    assert decisions["T1"]["reasons"] == ["duplicate_copies_differ"]


def test_copies_pair_members_one_to_one_by_part_and_echo_time():
    def acq(*members):
        return SimpleNamespace(members=[SimpleNamespace(part=p, te=t, sha256=s) for p, t, s in members])

    pick = acq(("mag", 5.0, "x"), ("phase", 5.0, "y"))
    assert sr.copies_match(pick, acq(("phase", 5.0, "y"), ("mag", 5.0, "x")), None)
    assert not sr.copies_match(pick, acq(("mag", 5.0, "x"), ("mag", 5.0, "y")), None)
    assert not sr.copies_match(pick, acq(("mag", 5.0, "x")), None)
    assert not sr.copies_match(acq(("mag", 5.0, "x"), ("mag", 5.02, "y")),
                               acq(("mag", 5.0, "x"), ("mag", 5.01, "y")), None)  # echo times within 1%: ambiguous
    other = acq(("mag", 5.0, "q"), ("phase", 5.0, "y"))
    assert sr.copies_match(pick, other, lambda a, b: True)
    assert not sr.copies_match(pick, other, lambda a, b: False)
    assert not sr.copies_match(pick, other, None)


def test_three_mutual_copies_need_every_copy_to_match_the_pick():
    records = t1_copies(1003, 2003)
    same = Comparer()
    session, decisions, _, _ = decide([vol(r, "T1") for r in records], same_image=same)
    assert (decisions["T1"]["decided_by"], decisions["T1"]["candidate_id"]) == ("duplicate_copy", acq_of(session, "t1"))
    assert sorted(same.calls) == [("t1", "copy1003"), ("t1", "copy2003")]
    session, decisions, _, _ = decide([vol(r, "T1") for r in records], same_image=Comparer(differ={"copy2003"}))
    assert decisions["T1"]["reasons"] == ["duplicate_copies_differ"]
    assert decisions["T1"]["rule_recommendation"] == acq_of(session, "t1")


def test_a_check_after_an_automatic_pick_sends_it_to_review():
    # A contrast tag on every series says nothing per series, so the T1's contrast is unknown (5.7).
    session, decisions, _, _ = decide([vol(r, "T1") for r in t1_copies(1003, contrast_agent=True)],
                                      same_image=Comparer())
    d = decisions["T1"]
    assert (d["outcome"], d["reasons"], d["decided_by"], d["candidate_id"]) == \
        ("review_required", ["contrast_unknown"], "", "")
    assert d["rule_recommendation"] == acq_of(session, "t1") and "duplicate_copy_tiebreak" in d["warnings"]


def test_overrides_replace_the_automatic_pick():
    def run(**ov):
        session, decisions, _, _ = decide([vol(r, "T1") for r in t1_copies(1003)], same_image=Comparer(),
                                          overrides={"T1": dict({"choose": None, "none": False, "exclude": set()}, **ov)})
        return session, decisions["T1"]

    session, d = run()
    original, other = acq_of(session, "t1"), acq_of(session, "copy1003")
    assert d["decided_by"] == "duplicate_copy"
    _, d = run(choose=other)
    assert (d["outcome"], d["decided_by"], d["candidate_id"], d["rule_recommendation"]) == \
        ("selected", "override", other, original)
    assert {"override_applied", "duplicate_copy_tiebreak"} <= set(d["warnings"])
    _, d = run(choose=original)  # a choose row naming the rule_recommendation of a duplicate tie
    assert (d["outcome"], d["decided_by"], d["candidate_id"], d["reasons"]) == ("selected", "override", original, [])
    _, d = run(exclude={original})
    assert (d["candidate_id"], d["decided_by"]) == (other, "only_eligible")
    _, d = run(none=True)
    assert (d["outcome"], d["decided_by"]) == ("no_eligible_candidate", "override")


def test_same_image_is_asked_only_about_duplicate_ties():
    first, second = ge_t1("a", 3, acq_rel_s=300.0, for_hash="F1"), ge_t1("b", 7, acq_rel_s=900.0, for_hash="F2")
    vols = census_ge_session() + [dwi_vol(dwi())] + swi_parts()[1]
    decide(vols, same_image=never)
    decide([vol(first, "T1"), vol(second, "T1")], same_image=never)


def test_t2_tiers_and_contrast_preference():
    thin = ge_t2("thin", 8, thick_mm=3.0, step_mm=3.0, acq_rel_s=950.0, for_hash="F2")
    session, decisions, _, _ = decide([vol(ge_t2(), "T2"), vol(thin, "T2")])
    assert decisions["T2"]["outcome"] == "selected" and decisions["T2"]["decided_by"] == "tier"
    post = ge_t2("post", 15, acq_rel_s=2000.0, contrast_agent=True, for_hash="F3")
    session, decisions, fates, _ = decide([vol(ge_t2(), "T2"), vol(post, "T2"), vol(ge_t1(), "T1")])
    assert decisions["T2"]["decided_by"] == "contrast"
    assert fate_of(session, fates, "post") == ({"alternative"}, {"OTHER/T2"})


def test_missing_field_never_decides():
    a = ge_flair("a", 5, thick_mm=2.0, for_hash="F1")
    b = ge_flair("b", 6, thick_mm=2.0, acq_matrix=None, acq_rel_s=900.0, for_hash="F2")
    _, decisions, _, _ = decide([vol(a, "FLAIR"), vol(b, "FLAIR")])
    assert decisions["FLAIR"]["reasons"] == ["undecidable_missing_field"]


def test_siemens_variant_preference():
    base = dict(manufacturer="SIEMENS", acq_rel_s=300.0)
    dis = ge_t1("dis", 3, image_type=["ORIGINAL", "PRIMARY", "M", "DIS2D"], **base)
    nd = ge_t1("nd", 4, image_type=["ORIGINAL", "PRIMARY", "M", "ND"], for_hash="F2", **base)
    _, decisions, _, _ = decide([vol(dis, "T1"), vol(nd, "T1")])
    assert decisions["T1"]["decided_by"] == "variant"
    assert decisions["T1"]["winner"].primary.series["series_key"] == "dis"
    norm = ge_t1("norm", 5, image_type=["ORIGINAL", "PRIMARY", "M", "DIS2D", "NORM"], for_hash="F3", **base)
    profile = sr.load_profile({"roles": {"T1": {"prefer_normalized": True}}})
    _, decisions, _, _ = decide([vol(dis, "T1"), vol(norm, "T1")], profile=profile)
    assert decisions["T1"]["winner"].primary.series["series_key"] == "norm"


# ---- diffusion -----------------------------------------------------------------------------------------------

def test_tensor_beats_trace_and_the_trace_adc_goes_with_its_source():
    dti, trace = dwi("dti", 9, dirs=30), dwi("trace", 10, dirs=3, rows=128, cols=128, acq_rel_s=1500.0)
    adc = dict(copy.deepcopy(trace[0]), series_key="adc", series_number=1001,
               image_type=["DERIVED", "PRIMARY", "DIFFUSION", "ADC"])
    session, decisions, fates, _ = decide([dwi_vol(dti), dwi_vol(trace), vol(adc, "ADC")])
    assert decisions["DWI"]["winner"].primary.series["series_key"] == "dti" and decisions["DWI"]["decided_by"] == "tier"
    assert fate_of(session, fates, "trace") == ({"alternative"}, {"OTHER/DWI"})
    assert decisions["ADC"]["outcome"] == "no_eligible_candidate" and decisions["ADC"]["reasons"] == ["source_not_selected"]
    assert fate_of(session, fates, "adc") == ({"alternative"}, {"OTHER/ADC"})


def test_scanner_maps_follow_the_single_dwi():
    spec = dwi(dirs=3)
    adc = dict(copy.deepcopy(spec[0]), series_key="adc", series_number=901, image_type=["ORIGINAL", "PRIMARY", "OTHER"],
               acq_rel_s=1300.0)
    eadc = dict(copy.deepcopy(adc), series_key="eadc", series_number=902)
    companion = [{"name": "DWI/x_ADC.nii.gz", "kind": "adc", "sha256": "0" * 64}]
    session, decisions, fates, _ = decide([dwi_vol(spec, companions=companion), vol(adc, "ADC"), vol(eadc, "EADC")])
    for role in ("ADC", "EADC"):
        assert (decisions[role]["outcome"], decisions[role]["decided_by"]) == ("selected", "follows_source")
        assert "derived_by_role" in decisions[role]["warnings"]
    assert fate_of(session, fates, "adc") == ({"selected_derived"}, {"ADC"})
    assert fate_of(session, fates, "dwi") == ({"selected"}, {"DWI"})


def test_ambiguous_map_and_equal_dwis_go_to_review():
    a, b = dwi("a", 9, dirs=30), dwi("b", 10, dirs=30, acq_rel_s=1900.0, for_hash="F1")
    adc = dict(copy.deepcopy(a[0]), series_key="adc", series_number=901, acq_rel_s=None,
               image_type=["DERIVED", "PRIMARY", "ADC"], te_ms=None, tr_ms=None)
    session, decisions, fates, _ = decide([dwi_vol(a), dwi_vol(b), vol(adc, "ADC")])
    assert decisions["DWI"]["outcome"] == "review_required"
    assert decisions["ADC"]["reasons"] == ["parent_review"]
    assert fate_of(session, fates, "adc") == ({"pending_review"}, {"OTHER/ADC"})


def test_dwi_without_gradients_needs_review():
    r = dwi()[0]
    session, decisions, *_ = decide([vol(r, "DWI", image_type=["ORIGINAL", "PRIMARY", "DIFFUSION"])])
    assert decisions["DWI"]["outcome"] == "review_required" and decisions["DWI"]["reasons"] == ["no_gradient_table(1)"]


def test_reverse_phase_encode_partner():
    main = dwi(pe="j-")
    rev_r = dict(copy.deepcopy(main[0]), series_key="rev", series_number=10, acq_rel_s=1500.0)
    b0 = si.gradient_stats([0, 0], [[0, 0]] * 3, 2)
    for pe, expected in (("j", ({"companion"}, {"DWI"})), ("j-", ({"excluded"}, {"OTHER/DWI"})),
                         (None, ({"excluded"}, {"OTHER/DWI"}))):
        session, decisions, fates, info = decide([dwi_vol(main), vol(rev_r, "DWI", grads=b0, pe=pe)])
        assert fate_of(session, fates, "rev") == expected


def test_dwi_ranking_caps_directions_and_prefers_b1000():
    many = dwi("many", 9, dirs=64)
    thirty = dwi("thirty", 10, dirs=30, acq_rel_s=1500.0, for_hash="F2", tr_ms=8100.0)
    _, decisions, _, _ = decide([dwi_vol(many), dwi_vol(thirty)])
    assert decisions["DWI"]["outcome"] == "review_required"  # directions tie at the cap, nothing else differs
    high = dwi("high", 10, dirs=30, b=2000, acq_rel_s=1500.0, for_hash="F2")
    _, decisions, _, _ = decide([dwi_vol(dwi("low", 9, dirs=30)), dwi_vol(high)])
    assert decisions["DWI"]["decided_by"] == "b_target"


# ---- susceptibility ------------------------------------------------------------------------------------------

def swi_parts(key="swi", number=10, phase=True, **kw):
    fields = dict(tr_ms=40.0, te_ms=20.0, flip_deg=15.0, orientation="AX", n_positions=60, pos_min=0.0, pos_max=106.2,
                  step_mm=1.8, thick_mm=1.8, extent_mm=108.0, rows=256, cols=256, pixel_mm=[0.9, 0.9],
                  acq_rel_s=2000.0)
    fields.update(kw)
    mag = rec(key, number, **fields)
    vols = [vol(mag, "SWI")]
    if phase:
        pha = dict(copy.deepcopy(mag), series_key=key + "p", series_number=number + 1, parts={"phase": 60})
        vols.append(vol(pha, "SWI_PHASE", image_type=["ORIGINAL", "PRIMARY", "P", "ND"]))
    return mag, vols


def test_swi_bundle_files_each_part_in_its_folder():
    mag, vols = swi_parts()
    processed = dict(copy.deepcopy(mag), series_key="proc", series_number=12, image_type=["DERIVED", "PRIMARY", "SWI"])
    minip = dict(copy.deepcopy(mag), series_key="mip", series_number=13, image_type=["DERIVED", "PRIMARY", "MIN IP"],
                 n_positions=14, pos_min=4.0, pos_max=100.0, thick_mm=8.0, step_mm=7.4)
    session, decisions, fates, _ = decide(vols + [vol(processed, "SWI"), vol(minip, "SWI_MINIP")])
    assert decisions["SWI"]["outcome"] == "selected"
    assert fate_of(session, fates, "swi") == ({"selected"}, {"SWI"})
    assert fate_of(session, fates, "swip") == ({"selected"}, {"SWI_PHASE"})
    assert fate_of(session, fates, "proc") == ({"selected_derived"}, {"SWI"})
    assert decisions["SWI_MINIP"]["outcome"] == "selected" and fate_of(session, fates, "mip")[1] == {"SWI_MINIP"}


def test_swi_ranking_phase_then_contrast_and_echo_cap():
    _, with_phase = swi_parts("a", 10)
    _, without = swi_parts("b", 20, phase=False, acq_rel_s=2500.0, for_hash="F2")
    _, decisions, _, _ = decide(with_phase + without)
    assert decisions["SWI"]["decided_by"] == "has_phase" and decisions["SWI"]["winner"].has_phase
    _, pre = swi_parts("pre", 10)
    _, post = swi_parts("post", 20, acq_rel_s=2500.0, for_hash="F2", contrast_agent=True)
    session, decisions, _, _ = decide(pre + post + [vol(ge_t1(), "T1")])
    assert decisions["SWI"]["decided_by"] == "contrast"
    assert decisions["SWI"]["winner"].primary.series["series_key"] == "pre"


def test_orphan_phase_needs_review():
    mag, _ = swi_parts(phase=False)
    loose = dict(copy.deepcopy(mag), series_key="loose", series_number=30, acq_rel_s=2600.0, parts={"phase": 60})
    _, decisions, _, _ = decide([vol(mag, "SWI"), vol(loose, "SWI_PHASE", image_type=["ORIGINAL", "PRIMARY", "P"])])
    assert decisions["SWI"]["outcome"] == "review_required" and decisions["SWI"]["reasons"] == ["orphan_phase"]


def test_qsm_maps_follow_their_source():
    source = rec("qsrc", 40, tr_ms=40.0, flip_deg=15.0, orientation="AX", n_positions=60, pos_min=0.0, pos_max=59.0,
                 acq_rel_s=3000.0, echoes=[{"te_ms": t, "echo_number": i + 1, "n_instances": 60}
                                           for i, t in enumerate((4.0, 8.0, 12.0))])
    qmap = dict(copy.deepcopy(source), series_key="qmap", series_number=41, echoes=[], te_ms=None,
                image_type=["DERIVED", "PRIMARY", "QSM"])
    session, decisions, fates, _ = decide([vol(source, "QSM", te=t) for t in (4.0, 8.0, 12.0)] + [vol(qmap, "QSM")])
    assert decisions["QSM"]["outcome"] == "selected" and fate_of(session, fates, "qmap") == ({"selected_derived"}, {"QSM"})
    mag, vols = swi_parts()
    from_swi = dict(copy.deepcopy(mag), series_key="qmap", series_number=41, image_type=["DERIVED", "PRIMARY", "QSM"])
    session, decisions, fates, _ = decide(vols + [vol(from_swi, "QSM")])
    assert (decisions["QSM"]["outcome"], decisions["QSM"]["decided_by"]) == ("selected", "follows_source")
    alone = dict(copy.deepcopy(from_swi), for_hash="F9")
    _, decisions, _, _ = decide([vol(alone, "QSM")])
    assert decisions["QSM"]["outcome"] == "review_required" and decisions["QSM"]["reasons"] == ["derived_unlinked"]


def test_gre_prefers_thin_sections():
    thick = rec("g2d", 50, mr_acq="2D", tr_ms=600.0, te_ms=20.0, flip_deg=20.0, orientation="AX", thick_mm=5.0,
                step_mm=6.0, n_positions=24)
    thin = rec("g3d", 51, mr_acq="3D", tr_ms=30.0, te_ms=20.0, flip_deg=15.0, orientation="AX", thick_mm=2.0,
               step_mm=2.0, n_positions=72, acq_rel_s=500.0, for_hash="F2")
    _, decisions, _, _ = decide([vol(thick, "GRE"), vol(thin, "GRE")])
    assert decisions["GRE"]["decided_by"] == "tier" and decisions["GRE"]["tier"][1]["name"] == "thin"


def test_kept_roles_and_localizers():
    tof = rec("tof", 60, tr_ms=22.0, te_ms=3.4, flip_deg=18.0)
    mip = rec("mip", 61, image_type=["DERIVED", "PRIMARY", "MIP"])
    loc = rec("loc", 1, image_type=["ORIGINAL", "PRIMARY", "LOCALIZER"])
    session, decisions, fates, _ = decide([vol(tof, "MRA"), vol(dict(tof, series_key="tof2"), "MRA"), vol(mip, "MRA"),
                                           vol(loc, "LOCALIZER")])
    assert decisions["MRA"]["outcome"] == "kept_all" and decisions["LOCALIZER"]["outcome"] == "kept_all"
    assert {fates[v]["folder"] for v in session.volumes if v.role == "MRA"} == {"MRA"}


def test_unclassified_volumes_go_to_other_unclassified():
    odd = rec("odd", 70, mr_acq="2D", scan_seq=["GR"], tr_ms=100.0, te_ms=5.0)
    session, _, fates, _ = decide([vol(odd, "OTHER")])
    assert fates[session.volumes[0]] == {"fate": "unclassified", "folder": "OTHER/UNCLASSIFIED", "candidate_id": ""}


# ---- overrides, profile, determinism -------------------------------------------------------------------------

def test_overrides():
    first, second = ge_t1("a", 3, acq_rel_s=300.0, for_hash="F1"), ge_t1("b", 7, acq_rel_s=900.0, for_hash="F2")
    session, decisions, _, _ = decide([vol(first, "T1"), vol(second, "T1")])
    a, b = (by_series(session, k)[0].acq.id for k in ("a", "b"))
    ov = {"T1": {"choose": a, "none": False, "exclude": set()}}
    _, decisions, _, _ = decide([vol(first, "T1"), vol(second, "T1")], overrides=ov)
    assert (decisions["T1"]["outcome"], decisions["T1"]["decided_by"], decisions["T1"]["candidate_id"]) == \
        ("selected", "override", a)
    assert decisions["T1"]["rule_recommendation"] == b and "override_applied" in decisions["T1"]["warnings"]
    _, decisions, fates, _ = decide([vol(first, "T1"), vol(second, "T1")],
                                    overrides={"T1": {"choose": None, "none": False, "exclude": {b}}})
    assert decisions["T1"]["candidate_id"] == a and decisions["T1"]["decided_by"] == "only_eligible"
    _, decisions, _, _ = decide([vol(first, "T1")], overrides={"T1": {"choose": None, "none": True, "exclude": set()}})
    assert (decisions["T1"]["outcome"], decisions["T1"]["decided_by"]) == ("no_eligible_candidate", "override")
    _, decisions, _, _ = decide([vol(first, "T1")], overrides={"T1": {"choose": "0" * 12, "none": False, "exclude": set()}})
    assert decisions["T1"]["reasons"] == ["override_stale"]
    spec = dwi(dirs=3)
    adc = dict(copy.deepcopy(spec[0]), series_key="adc", series_number=901, for_hash="F7",
               image_type=["DERIVED", "PRIMARY", "ADC"])
    session, decisions, _, _ = decide([dwi_vol(spec), vol(adc, "ADC")])
    assert decisions["ADC"]["reasons"] == ["derived_unlinked"]
    group = session.groups[0].id
    _, decisions, fates, _ = decide([dwi_vol(spec), vol(adc, "ADC")],
                                    overrides={"ADC": {"choose": group, "none": False, "exclude": set()}})
    assert decisions["ADC"]["outcome"] == "selected"


@pytest.mark.parametrize("data, message", [
    ({"colour": 1}, "Unknown profile key"),
    ({"name": "bad name"}, "name must match"),
    ({"roles": {"T1": {"tiers": [{"name": "x", "families": ["FLAIR_3D"]}]}}}, "families must be"),
    ({"roles": {"NOPE": {}}}, "Unknown profile role"),
    ({"roles": {"T1": {"tiers": []}}}, "tiers must be a nonempty list"),
    ({"roles": {"MRA": {"reduce": True}}}, "no selection rules yet"),
    ({"roles": {"ADC": {"contrast": "pre"}}}, "Unknown key|takes no settings"),
    ({"duplicate_policy": "later"}, "duplicate_policy must be lower_series or review"),
    ({"duplicate_policy": None}, "duplicate_policy must be lower_series or review"),
])
def test_profile_validation(data, message):
    with pytest.raises(ValueError, match=message):
        sr.load_profile(data)


def test_profile_hash_changes_with_3d_only():
    assert sr.profile_sha256(sr.load_profile()) != sr.profile_sha256(THREE_D)


def test_duplicate_policy_defaults_to_lower_series():
    assert sr.load_profile()["duplicate_policy"] == "lower_series"
    assert REVIEW_DUPLICATES["duplicate_policy"] == "review"
    assert sr.profile_sha256(sr.load_profile()) != sr.profile_sha256(REVIEW_DUPLICATES)


def test_decisions_do_not_depend_on_input_order():
    def summary():
        vols = census_ge_session() + [dwi_vol(dwi())] + swi_parts()[1]
        random.Random(len(vols) * 7).shuffle(vols)
        session, decisions, fates, _ = decide(vols)
        return ({r: (d["outcome"], d["candidate_id"]) for r, d in decisions.items()},
                sorted((v.relpath, fates[v]["fate"]) for v in session.volumes))
    assert summary() == summary()
    baseline = decide(census_ge_session() + [dwi_vol(dwi())] + swi_parts()[1])
    assert summary()[0] == {r: (d["outcome"], d["candidate_id"]) for r, d in baseline[1].items()}


def test_xa_image_type_text_tokens_count_for_the_variant():
    """Siemens XA: DIS2D is only in ImageTypeText (series record), not in the sidecar ImageType."""
    base = dict(manufacturer="SIEMENS", acq_rel_s=300.0)
    xa = ge_t1("xa", 3, image_type=["ORIGINAL", "PRIMARY", "M", "DIS2D"], **base)
    nd = ge_t1("nd", 4, image_type=["ORIGINAL", "PRIMARY", "M", "ND"], for_hash="F2", **base)
    _, decisions, _, _ = decide([vol(xa, "T1", image_type=["ORIGINAL", "PRIMARY", "M"]), vol(nd, "T1")])
    assert decisions["T1"]["decided_by"] == "variant"
    assert decisions["T1"]["winner"].primary.series["series_key"] == "xa"


def test_resolution_requirements_and_unknown_native():
    iso = sr.load_profile(options={"require": {"isotropic": True}})
    _, decisions, _, _ = decide([vol(ge_flair(thick_mm=1.39, step_mm=0.7, rows=256, cols=256, pixel_mm=[1.0, 1.0],
                                              acq_matrix=[0, 250, 250, 0]), "FLAIR")], profile=iso)
    assert decisions["FLAIR"]["reasons"] == ["not_isotropic(1)"]  # 1.02 x 1.02 x 1.39
    siemens = ge_flair(rows=256, cols=224, pixel_mm=[1.0, 1.0], acq_matrix=[256, 0, 0, 202], thick_mm=1.05)
    _, decisions, _, _ = decide([vol(siemens, "FLAIR")], profile=iso)
    assert decisions["FLAIR"]["outcome"] == "selected"  # 1.11 x 1.0 x 1.05 is within 20 %
    _, decisions, _, _ = decide([vol(dict(siemens, phase_dir=None, acq_matrix=[256, 0, 0, 224]), "FLAIR")], profile=iso)
    assert decisions["FLAIR"]["outcome"] == "review_required"  # isotropic under one phase direction only
    capped = sr.load_profile(options={"require": {"max_voxel_mm": 1.05}})
    _, decisions, _, _ = decide([vol(siemens, "FLAIR")], profile=capped)
    assert decisions["FLAIR"]["reasons"] == ["voxel_too_large(1)"]
    _, decisions, _, _ = decide([vol(ge_t1(acq_matrix=None), "T1")], profile=capped)
    assert decisions["T1"]["outcome"] == "review_required" and decisions["T1"]["reasons"] == ["native_unknown(1)"]


def test_requirements_apply_only_where_they_make_sense():
    profile = sr.load_profile(options={"require": {"mr_acq": "3D", "min_directions": 30, "no_fallback": True}})
    assert profile["roles"]["DWI"]["require"] == {"min_directions": 30, "no_fallback": True}
    assert profile["roles"]["T1"]["require"] == {"mr_acq": "3D", "no_fallback": True}
    _, decisions, _, _ = decide([dwi_vol(dwi(dirs=12))], profile=profile)
    assert decisions["DWI"]["reasons"] == ["too_few_directions(1)"]
    _, decisions, _, _ = decide([vol(ge_t2(), "T2")], profile=sr.load_profile(options={"require": {"no_fallback": True}}))
    assert decisions["T2"]["reasons"] == ["fallback_only(1)"]


def test_session_requirements():
    gauss = [ge_t1(field_t=30000)]
    profile = sr.load_profile(options={"field_strength": [3]})
    assert sr.session_requirement(gauss, profile) is None
    assert sr.session_requirement([ge_t1(field_t=2.89)], profile) is None
    assert sr.session_requirement([ge_t1(field_t=1.494)], profile) == ("session_excluded", "field_strength")
    assert sr.session_requirement([ge_t1(field_t=None)], profile) == ("review_required", "field_strength_unknown")
    makers = sr.load_profile(options={"manufacturer": ["siemens"]})
    assert makers["manufacturer"] == ["SIEMENS"]
    assert sr.session_requirement([ge_t1()], makers) == ("session_excluded", "manufacturer")
    assert sr.session_requirement([ge_t1(manufacturer="")], makers) == ("review_required", "manufacturer_unknown")


@pytest.mark.parametrize("data, message", [
    ({"modalities": ["T1", "BOLD"]}, "modalities must list"),
    ({"complete_only": True}, "complete_only needs"),
    ({"field_strength": ["3T"]}, "field_strength must"),
    ({"roles": {"T1": {"require": {"min_directions": 30}}}}, "min_directions applies to DWI"),
    ({"roles": {"T1": {"require": {"colour": 1}}}}, "require takes only"),
    ({"roles": {"MRA": {"require": {"isotropic": True}}}}, "takes no requirements"),
])
def test_criteria_validation(data, message):
    with pytest.raises(ValueError, match=message):
        sr.load_profile(data)


# ---- one image per structural folder (0.5.0) ---------------------------------------------------------------------

# Scanner derivatives seen in the first publish: Siemens XA reslices carry no MPR or REFORMATTED token (kind map).
STRUCTURAL_DERIVED = {"parallel_reslice": (["DERIVED", "PRIMARY", "M", "NONE", "PARALLEL"], "map"),
                      "resampled_reslice": (["DERIVED", "PRIMARY", "M", "NONE", "RESAMPLED"], "map"),
                      "projection": (["DERIVED", "PRIMARY", "PROJECTION IMAGE"], "projection"),
                      "secondary": (["DERIVED", "SECONDARY", "OTHER"], "map")}


@pytest.mark.parametrize("name", sorted(STRUCTURAL_DERIVED))
@pytest.mark.parametrize("role", ["T1", "FLAIR"])
def test_derived_volumes_of_a_structural_selection_are_withheld(name, role):
    """Their fate stays selected_derived (decisions do not change); only the copy rule leaves them out."""
    image_type, kind = STRUCTURAL_DERIVED[name]
    source = ge_t1() if role == "T1" else ge_flair()
    derived = reformat_of(source, "der", 301, image_type=image_type)
    session, decisions, fates, _ = decide([vol(source, role), vol(derived, role)])
    [scan], [extra] = by_series(session, source["series_key"]), by_series(session, "der")
    assert extra.kind == kind and extra.group.parent is scan.acq
    assert decisions[role]["winner"] is scan.acq
    assert fates[extra] == {"fate": "selected_derived", "folder": role, "candidate_id": extra.group.id}
    assert sr.withheld(decisions, fates) == {extra: "derived_not_exported"}


def test_dwi_and_swi_keep_their_derived_volumes():
    spec = dwi(dirs=30)
    volumes = [dwi_vol(spec)]
    for i, (image_type, _) in enumerate(STRUCTURAL_DERIVED.values()):
        volumes.append(vol(dict(copy.deepcopy(spec[0]), series_key=f"der{i}", series_number=901 + i,
                                image_type=image_type + ["DIFFUSION"]), "DWI"))
    session, decisions, fates, _ = decide(volumes)
    assert {fates[v]["fate"] for v in session.volumes if v.kind != "native"} == {"selected_derived"}
    assert sr.withheld(decisions, fates) == {}
    mag, vols = swi_parts()
    processed = dict(copy.deepcopy(mag), series_key="proc", series_number=12, image_type=["DERIVED", "PRIMARY", "SWI"])
    session, decisions, fates, _ = decide(vols + [vol(processed, "SWI")])
    assert fate_of(session, fates, "proc") == ({"selected_derived"}, {"SWI"})
    assert sr.withheld(decisions, fates) == {}


def test_a_saved_phase_stays_out_of_the_structural_folder():
    t1 = ge_t1(parts={"mag": 176, "phase": 176})
    mag = vol(t1, "T1", image_type=["ORIGINAL", "PRIMARY", "M"])
    phase = vol(t1, "T1", image_type=["ORIGINAL", "PRIMARY", "P"])
    session, decisions, fates, _ = decide([mag, phase])
    assert mag.acq is phase.acq and mag.acq.has_phase and decisions["T1"]["winner"] is mag.acq
    assert (fates[mag]["fate"], fates[phase]["fate"]) == ("selected", "selected")
    assert sr.structural_image(mag.acq) is mag
    assert sr.withheld(decisions, fates) == {phase: "secondary_echo"}


def test_an_overridden_dual_echo_pd_t2_keeps_its_t2_echo():
    r = rec("pdt2", 4, mr_acq="2D", scan_seq=["SE"], tr_ms=3000.0, flip_deg=90.0, orientation="AX",
            echoes=[{"te_ms": 12.0, "echo_number": 1, "n_instances": 30},
                    {"te_ms": 96.0, "echo_number": 2, "n_instances": 50}], n_positions=50, thick_mm=3.0, step_mm=3.0,
            extent_mm=150.0, pos_min=0.0, pos_max=147.0)
    volumes = lambda: [vol(r, "T2", te=12.0), vol(r, "T2", te=96.0)]
    session, decisions, *_ = decide(volumes())
    assert decisions["T2"]["outcome"] == "review_required"
    ov = {"T2": {"choose": session.acquisitions[0].id, "none": False, "exclude": set()}}
    session, decisions, fates, _ = decide(volumes(), overrides=ov)
    pd, t2 = sorted(session.volumes, key=lambda v: v.te)
    assert (decisions["T2"]["outcome"], decisions["T2"]["decided_by"]) == ("selected", "override")
    assert pd is t2.acq.primary and sr.structural_image(t2.acq) is t2
    assert sr.withheld(decisions, fates) == {pd: "secondary_echo"}


def test_a_multi_echo_t1_keeps_its_first_echo_and_withholds_the_combined_image():
    """MEMPRAGE: the manager's decision A' (2026-12-04). The scanner's combined image is a derived map linked to
    the echoes; it is listed in the reports, not copied."""
    tes = (1.6, 3.5, 5.4, 7.3)
    mem = rec("mem", 3, scan_seq=["GR", "IR"], seq_var=["SK", "SP", "MP"], tr_ms=2530.0, ti_ms=1100.0, flip_deg=7.0,
              manufacturer="SIEMENS", echoes=[{"te_ms": t, "echo_number": i + 1, "n_instances": 176}
                                              for i, t in enumerate(tes)])
    rms = dict(copy.deepcopy(mem), series_key="rms", series_number=4, echoes=[], te_ms=1.6,
               image_type=["DERIVED", "PRIMARY", "M", "ND"])
    echoes = [vol(mem, "T1", te=t) for t in tes]
    session, decisions, fates, _ = decide(echoes + [vol(rms, "T1")])
    [combined] = by_series(session, "rms")
    acq = echoes[0].acq
    assert acq.n_echoes == 4 and decisions["T1"]["winner"] is acq and combined.group.parent is acq
    assert {fates[v]["fate"] for v in echoes} == {"selected"} and fates[combined]["fate"] == "selected_derived"
    assert sr.structural_image(acq) is echoes[0]
    assert sr.withheld(decisions, fates) == {**{v: "secondary_echo" for v in echoes[1:]},
                                             combined: "derived_not_exported"}


def test_a_structural_role_that_keeps_every_volume_withholds_nothing():
    t1 = ge_t1()
    profile = sr.load_profile({"roles": {"T1": {"reduce": False}}})
    session, decisions, fates, _ = decide([vol(t1, "T1"), vol(reformat_of(t1, "der", 301, image_type=[
        "DERIVED", "PRIMARY", "M", "NONE", "PARALLEL"]), "T1")], profile)
    assert decisions["T1"]["outcome"] == "kept_all" and {f["fate"] for f in fates.values()} == {"kept"}
    assert sr.withheld(decisions, fates) == {}


# ---- rules revision 5 (0.6.0): fewer review choices on real data --------------------------------------------

def decide_with(volumes, *series_only, profile=None):
    """decide() with series that have no volume of their own, such as a scanned document."""
    series = {v.series["series_key"]: v.series for v in volumes if v.series}
    series.update({s["series_key"]: s for s in series_only})
    session = si.analyze(series, volumes)
    decisions, fates, info = sr.decide_session(session, profile or sr.load_profile())
    check_invariant(session, decisions, fates)
    return session, decisions, fates, info


def contrast_form(number, acq_rel_s):
    """A scanned contrast document as real exports hold it: a secondary image without acquisition parameters."""
    return rec("form", number, image_type=["ORIGINAL", "SECONDARY"], mr_acq=None, scan_seq=[], seq_var=[],
               desc_tokens=["CONTRAST"], desc_phase="post", acq_rel_s=acq_rel_s, manufacturer="DOCUMENTS")


def named_post(key, number, acq_rel_s, **kw):
    """A post-contrast T1 whose own description says so."""
    return ge_t1(key, number, acq_rel_s=acq_rel_s, desc_phase="post", desc_tokens=["POST", "SAGITTAL", "T1"], **kw)


def acq_phase(session, key):
    a = by_series(session, key)[0].acq
    return a.role, a.phase, a.evidence


def test_rule5_times_against_acquired_series_only():
    """A scanned contrast form captured before the exam made the pre T1 post (rules revision 4, seen in real data)."""
    pre, post = ge_t1("pre", 3, acq_rel_s=300.0), named_post("post", 12, 1800.0)
    session, decisions, *_ = decide_with([vol(pre, "T1"), vol(post, "T1_POST")], contrast_form(1, 100.0))
    assert acq_phase(session, "pre") == ("T1", "pre", "timing")
    assert decisions["T1"]["outcome"] == "selected" and "contrast_timing_unconfirmed" not in decisions["T1"]["warnings"]
    screen = rec("screen", 93, image_type=["DERIVED", "SECONDARY", "SCREEN SAVE"], mr_acq=None, scan_seq=[],
                 contrast_agent=True, acq_rel_s=200.0)
    session, *_ = decide_with([vol(pre, "T1"), vol(post, "T1_POST")], screen)
    assert acq_phase(session, "pre") == ("T1", "pre", "timing")
    # Secondary post evidence alone times nothing, and it still rules out presuming pre.
    session, decisions, *_ = decide_with([vol(pre, "T1")], contrast_form(1, 100.0))
    assert acq_phase(session, "pre") == ("T1", "unknown", "none")
    assert decisions["T1"]["reasons"] == ["contrast_unknown"]


def test_rule5_series_numbers_that_cannot_order_series():
    usable = si.usable_numbers([rec("a", 901, acq_rel_s=1500.0), rec("b", 901, acq_rel_s=1500.5), rec("zero", 0),
                                rec("e1", 4, acq_rel_s=100.0), rec("e2", 4, acq_rel_s=3000.0),
                                dict(rec("later", 2_000_000), visit_part=2), rec("none", None)])
    assert usable == {"a": 901, "b": 901, "zero": None, "e1": None, "e2": None, "later": None, "none": None}
    # Philips: number 0 on the T1 and on copies of the post series. Revision 4 compared 0 with 0: unknown.
    pre = ge_t1("pre", 0, acq_rel_s=300.0)
    session, decisions, *_ = decide([vol(pre, "T1"), vol(named_post("p0", 0, 1500.0), "T1_POST"),
                                     vol(named_post("p901", 901, 1500.0), "T1_POST")])
    assert acq_phase(session, "pre") == ("T1", "pre", "time_order")
    assert decisions["T1"]["outcome"] == "selected" and "contrast_by_timing" in decisions["T1"]["warnings"]
    # GE: the numbering restarted, so the post series have lower numbers than the earlier T1.
    first_exam = [rec(f"e{n}", n, mr_acq="2D", scan_seq=["SE"], acq_rel_s=100.0 + n) for n in (4, 5)]
    session, *_ = decide_with([vol(ge_t1("pre", 8, acq_rel_s=300.0), "T1"), vol(named_post("p4", 4, 3000.0), "T1_POST"),
                               vol(named_post("p5", 5, 3300.0), "T1_POST")], *first_exam)
    assert acq_phase(session, "pre") == ("T1", "pre", "time_order")


@pytest.mark.parametrize("t1_kw, extra, expected", [
    ({"acq_rel_s": 1200.0}, (), ("T1", "pre", "time_order")),                  # 5 min before: in
    ({"acq_rel_s": 1300.0}, (), ("T1", "unknown", "none")),                    # 200 s before: the gap fails
    ({"acq_rel_s": 300.0, "desc_tokens": ["AX", "C", "T1"]}, (), ("T1", "unknown", "none")),  # the T1 says C
    ({"acq_rel_s": 300.0}, ("unnamed",), ("T1", "unknown", "none")),           # a post series without a post word
    ({"acq_rel_s": 1700.0}, (), ("T1_POST", "post", "time_order")),            # after the post series
])
def test_rule5_pre_by_time_alone_needs_the_gap_and_named_post_series(t1_kw, extra, expected):
    vols = [vol(ge_t1("t1", 0, **t1_kw), "T1"), vol(named_post("post", 901, 1500.0), "T1_POST")]
    if "unnamed" in extra:
        vols.append(vol(ge_t2(number=950, acq_rel_s=1600.0, contrast_agent=True), "T2"))
    session, *_ = decide(vols)
    assert acq_phase(session, "t1") == expected


def test_rule5_keeps_a_contradiction_from_usable_numbers_unknown():
    session, decisions, *_ = decide([vol(ge_t1("t1", 950, acq_rel_s=300.0), "T1"),
                                     vol(named_post("post", 901, 1500.0), "T1_POST")])
    assert acq_phase(session, "t1") == ("T1", "unknown", "none") and decisions["T1"]["reasons"] == ["contrast_unknown"]


def test_contrast_timing_unconfirmed_marks_timing_in_exams_that_do_not_name_their_post_series():
    session, decisions, *_ = decide([vol(ge_t1(), "T1"), vol(ge_t2(contrast_agent=True), "T2")])
    assert acq_phase(session, "t1") == ("T1", "pre", "timing") and decisions["T1"]["outcome"] == "selected"
    assert {"contrast_by_timing", "contrast_timing_unconfirmed"} <= set(decisions["T1"]["warnings"])
    named = ge_t2(contrast_agent=True, desc_phase="post", desc_tokens=["AX", "POST", "T2"])
    _, decisions, *_ = decide([vol(ge_t1(), "T1"), vol(named, "T2")])
    assert "contrast_timing_unconfirmed" not in decisions["T1"]["warnings"]


def test_label_and_family_pairs_that_agree_are_no_conflict():
    t1_flair = rec("t1flair", 14, mr_acq="2D", scan_seq=["SE", "IR"], tr_ms=2500.0, te_ms=25.0, ti_ms=800.0, rows=512,
                   cols=512, pixel_mm=[0.45, 0.45], acq_matrix=[320, 0, 0, 224], phase_dir="COL", thick_mm=5.0,
                   step_mm=6.0, orientation="AX", n_positions=24, extent_mm=143.0)
    session, decisions, *_ = decide([vol(t1_flair, "FLAIR")])
    [v] = session.volumes
    assert (v.role, v.family) == ("T1", "T1_2D_IR") and "label_parameter_conflict" not in v.warnings
    assert (decisions["T1"]["outcome"], decisions["T1"]["tier"][1]["name"]) == ("selected_fallback", "2d")
    dark_fluid = ge_flair("df", 6, seq_var=["SK", "SP", "MP"], tr_ms=5000.0, te_ms=340.0, ti_ms=1800.0)
    session, decisions, *_ = decide([vol(dark_fluid, "T2")])
    [v] = session.volumes
    assert (v.role, v.family) == ("FLAIR", "FLAIR_3D") and "label_parameter_conflict" not in v.warnings
    assert decisions["FLAIR"]["outcome"] == "selected"
    # A FLAIR label on parameters that name no family is unchanged: review.
    odd = rec("odd", 8, mr_acq="2D", scan_seq=["SE", "IR"], tr_ms=2500.0, te_ms=30.0, ti_ms=1350.0)
    session, decisions, *_ = decide([vol(odd, "FLAIR")])
    assert session.volumes[0].family == "UNCLASSIFIED" and decisions["FLAIR"]["outcome"] == "review_required"


T1_TSE = {"mr_acq": "3D", "scan_seq": ["SE"], "seq_var": ["SK", "SP"], "tr": 700.0, "te": 11.0, "ti": None}
T1_GRE = {"mr_acq": "2D", "scan_seq": ["GR"], "seq_var": ["SP"], "tr": 250.0, "te": 2.5, "ti": None}
CUBE_FLAIR = {"mr_acq": "3D", "scan_seq": ["SE", "IR"], "seq_var": ["SK"], "tr": 4500.0, "te": 90.6, "ti": 1313.0}


@pytest.mark.parametrize("label, params, changes, family", [
    ("T1", T1_TSE, {}, "T1_3D_TSE"), ("T1_POST", T1_TSE, {}, "T1_3D_TSE"),
    ("T1", T1_TSE, {"tr": 800.0, "te": 25.0}, "T1_3D_TSE"), ("T1", T1_TSE, {"tr": 300.0, "te": 5.0}, "T1_3D_TSE"),
    ("T1", T1_TSE, {"tr": 801.0}, None), ("T1", T1_TSE, {"tr": 299.0}, None), ("T1", T1_TSE, {"te": 26.0}, None),
    ("T1", T1_TSE, {"te": 4.9}, None), ("T1", T1_TSE, {"ti": 900.0}, None),
    ("T1", T1_TSE, {"scan_seq": ["SE", "IR"]}, None), ("T1", T1_TSE, {"te": None}, None),
    ("T1", T1_TSE, {"tr": 3000.0, "te": 100.0}, None),  # a T2 SPACE
    ("T2", T1_TSE, {}, None), ("FLAIR", T1_TSE, {}, None), ("OTHER", T1_TSE, {}, None),
    ("T1", T1_GRE, {}, "T1_2D_GRE"), ("T1", T1_GRE, {"tr": 500.0, "te": 5.0}, "T1_2D_GRE"),
    ("T1", T1_GRE, {"tr": 501.0}, None), ("T1", T1_GRE, {"tr": 149.0}, None), ("T1", T1_GRE, {"te": 5.1}, None),
    ("T1", T1_GRE, {"tr": 600.0, "te": 20.0}, None),  # a T2* GRE
    ("T1", T1_GRE, {"seq_var": ["MP"]}, None), ("T1", T1_GRE, {"mr_acq": "3D"}, None),
    ("FLAIR", CUBE_FLAIR, {}, "FLAIR_3D_LOWTI"), ("FLAIR", CUBE_FLAIR, {"ti": 1200.0}, "FLAIR_3D_LOWTI"),
    ("FLAIR", CUBE_FLAIR, {"ti": 1199.0}, None), ("FLAIR", CUBE_FLAIR, {"ti": 1400.0}, None),
    ("FLAIR", CUBE_FLAIR, {"te": 69.0}, None), ("FLAIR", CUBE_FLAIR, {"tr": 3999.0}, None),
    ("FLAIR", CUBE_FLAIR, {"mr_acq": "2D"}, None), ("FLAIR", CUBE_FLAIR, {"mr_acq": None}, None),
    ("T1", CUBE_FLAIR, {}, None),
])
def test_label_family_ranges(label, params, changes, family):
    assert si.label_family(label, dict(params, **changes)) == family


def space_t1(key="space", number=6, **kw):
    """A Siemens T1 SPACE: 3D TSE, labelled T1, whose parameters name no family."""
    fields = dict(manufacturer="SIEMENS", model="Skyra", scan_seq=["SE"], seq_var=["SK", "SP"], tr_ms=700.0,
                  te_ms=11.0, flip_deg=120.0, acq_rel_s=500.0)
    fields.update(kw)
    return rec(key, number, **fields)


def test_label_scoped_families_reach_the_fallback_tier_only():
    session, decisions, *_ = decide([vol(space_t1(), "T1")])
    [v] = session.volumes
    assert (v.role, v.family, v.t1_family) == ("T1", "T1_3D_TSE", True) and "family_by_label" in v.warnings
    d = decisions["T1"]
    assert (d["outcome"], d["tier"][1]["name"]) == ("selected_fallback", "any") and "family_by_label" in d["warnings"]
    # A T1 whose parameters name its family ranks first.
    session, decisions, *_ = decide([vol(space_t1(), "T1"), vol(ge_t1(), "T1")])
    assert decisions["T1"]["candidate_id"] == by_series(session, "t1")[0].acq.id
    # The contrast rules apply in full: after contrast it is a T1_POST, and an unknown phase goes to review.
    session, decisions, *_ = decide([vol(space_t1(desc_phase="post"), "T1")])
    assert session.acquisitions[0].role == "T1_POST" and decisions["T1_POST"]["outcome"] == "selected_fallback"
    _, decisions, *_ = decide([vol(space_t1(number=20), "T1"), vol(ge_t2(contrast_agent=True), "T2")])
    assert decisions["T1"]["reasons"] == ["contrast_unknown"]
    # A profile whose tiers don't list the family keeps the scan in review, as before.
    own = sr.load_profile({"roles": {"T1": {"tiers": [sr.DEFAULT_PROFILE["roles"]["T1"]["tiers"][0]]}}})
    _, decisions, *_ = decide([vol(space_t1(), "T1")], profile=own)
    assert decisions["T1"]["outcome"] == "review_required" and decisions["T1"]["reasons"] == ["metadata_unavailable(1)"]
    # The label must agree: the same scan labelled OTHER has no role.
    session, *_ = decide([vol(space_t1(), "OTHER")])
    assert session.volumes[0].role is None
    # A CUBE FLAIR with a short inversion time is a fallback FLAIR, never above a 2D FLAIR's tiers.
    cube = ge_flair("cube", 6, tr_ms=4500.0, te_ms=90.6, ti_ms=1313.0)
    flair_2d = rec("fl2d", 7, mr_acq="2D", scan_seq=["SE", "IR"], tr_ms=9000.0, te_ms=120.0, ti_ms=2500.0, rows=512,
                   cols=512, pixel_mm=[0.45, 0.45], acq_matrix=[320, 0, 0, 224], phase_dir="COL", thick_mm=5.0,
                   step_mm=6.0, orientation="AX", n_positions=24, extent_mm=143.0, acq_rel_s=900.0)
    session, decisions, *_ = decide([vol(cube, "FLAIR"), vol(flair_2d, "FLAIR")])
    assert by_series(session, "cube")[0].family == "FLAIR_3D_LOWTI"
    assert decisions["FLAIR"]["candidate_id"] == by_series(session, "fl2d")[0].acq.id


# ---- rules revision 6 (0.14.0): 3D T1 slices up to 1.5 mm ----------------------------------------------------

THREE_D_T1_TIERS = ("3d_ir_gre", "3d_gre", "3d")
GRE_T1 = dict(seq_var=["SP"], scan_opt=[], tr_ms=25.0, te_ms=4.0, ti_ms=None, flip_deg=25.0)  # T1_3D_GRE


def sized(in_plane, slice_mm):
    """Header fields for a native voxel of in_plane x in_plane x slice_mm mm: 256 pixels from a 256 matrix."""
    return dict(rows=256, cols=256, pixel_mm=[in_plane, in_plane], acq_matrix=[0, 256, 256, 0], thick_mm=slice_mm,
                step_mm=slice_mm)


def t1_at(key="t1s", number=4, in_plane=0.9375, slice_mm=1.4, **kw):
    """A 3D IR-GRE T1 of in_plane x in_plane x slice_mm mm. The default, 0.94x0.94x1.40 as select writes it, is the
    commonest slice-limited real 3D T1."""
    fields = dict(sized(in_plane, slice_mm), acq_rel_s=600.0)
    fields.update(kw)
    return ge_t1(key, number, **fields)


def se_t1(key="se", number=6, **kw):
    """A 2D spin-echo T1 of 1.0x1.0x5.0 mm, axial."""
    fields = dict(mr_acq="2D", scan_seq=["SE"], seq_var=[], scan_opt=[], tr_ms=500.0, te_ms=10.0, ti_ms=None,
                  flip_deg=90.0, orientation="AX", n_positions=28, pos_min=-70.0, pos_max=65.0, extent_mm=140.0,
                  acq_rel_s=900.0, **sized(1.0, 5.0))
    fields.update(kw)
    return rec(key, number, **fields)


def revision_5(role):
    """A role's default tiers as rules revision 5 had them: the 3D T1 tiers took slices up to 1.3 mm."""
    tiers = copy.deepcopy(sr.DEFAULT_PROFILE["roles"][role]["tiers"])
    for tier in tiers:
        if tier["name"] in THREE_D_T1_TIERS:
            tier["max_slice_mm"] = 1.3
    return tiers


REVISION_5 = sr.load_profile({"roles": {role: {"tiers": revision_5(role)} for role in ("T1", "T1_POST")}})


def test_revision_6_changes_only_the_3d_t1_slice_limits():
    """The T1 tiers 3d_ir_gre and 3d_gre and the T1_POST tier 3d take slices up to 1.5 mm; their in-plane limit stays
    1.3 mm. Put back to 1.3, the default profile is revision 5's byte for byte (its SHA-256 as 0.13.1 had it)."""
    assert sr.RULES_REVISION == 9  # revisions 7 (one sitting in several ZIPs), 8 (0.21.0) and 9 (0.29.2) change no tier
    roles = sr.DEFAULT_PROFILE["roles"]
    assert {(role, t["name"]): (t.get("max_in_plane_mm"), t.get("max_slice_mm")) for role in ("T1", "T1_POST")
            for t in roles[role]["tiers"]} == {
        ("T1", "3d_ir_gre"): (1.3, 1.5), ("T1", "3d_gre"): (1.3, 1.5), ("T1", "2d"): (1.3, 6.0),
        ("T1", "any"): (None, None), ("T1_POST", "3d"): (1.3, 1.5), ("T1_POST", "2d"): (1.3, 6.0),
        ("T1_POST", "any"): (None, None)}
    old = copy.deepcopy(sr.DEFAULT_PROFILE)
    for role in ("T1", "T1_POST"):
        old["roles"][role]["tiers"] = revision_5(role)
    assert sr.profile_sha256(old) == "a690340a7b123787d96fb32d898ed2629cde96aeadddcd24e230e314f3f58e04"


def test_t1_3d_tiers_take_slices_up_to_1_5_mm():
    """Slices of 1.4 and 1.5 mm (the limit inclusive) put an IR-GRE T1 with 0.94 mm pixels into 3d_ir_gre, where it
    is selected outright; 1.6 mm slices leave it in any. Pixels of 1.4 mm with 1.0 mm slices stay out of the 3D tiers,
    whose in-plane limit is still 1.3 mm. A T1_3D_GRE follows the same limits in 3d_gre, a fallback tier."""
    assert si.native_text(si.native_sampling(t1_at())) == "0.94x0.94x1.40"
    assert si.native_text(si.native_sampling(t1_at(in_plane=1.4, slice_mm=1.0))) == "1.40x1.40x1.00"
    # (scan, family, tier, outcome, tier under revision 5)
    cases = [(t1_at(), "T1_3D_IRGRE", "3d_ir_gre", "selected", "any"),
             (t1_at(slice_mm=1.5), "T1_3D_IRGRE", "3d_ir_gre", "selected", "any"),
             (t1_at(slice_mm=1.6), "T1_3D_IRGRE", "any", "selected_fallback", "any"),
             (t1_at(in_plane=1.4, slice_mm=1.0), "T1_3D_IRGRE", "any", "selected_fallback", "any"),
             (t1_at(**GRE_T1), "T1_3D_GRE", "3d_gre", "selected_fallback", "any"),
             (t1_at(slice_mm=1.6, **GRE_T1), "T1_3D_GRE", "any", "selected_fallback", "any"),
             (t1_at(in_plane=1.4, slice_mm=1.0, **GRE_T1), "T1_3D_GRE", "any", "selected_fallback", "any")]
    for scan, family, tier, outcome, before in cases:
        session, decisions, _, info = decide([vol(scan, "T1")])
        d = decisions["T1"]
        assert (session.acquisitions[0].family, d["outcome"], d["tier"][1]["name"]) == (family, outcome, tier), scan
        assert info[d["candidate_id"]]["reasons"] == []
        _, decisions, _, _ = decide([vol(scan, "T1")], profile=REVISION_5)
        assert decisions["T1"]["tier"][1]["name"] == before


def test_t1_post_3d_tier_takes_slices_up_to_1_5_mm():
    """The same limits in T1_POST's 3d tier, for both 3D T1 families; and a 1.40 mm 3D T1 after contrast outranks a
    2D T1 after contrast by tier, selected."""
    cases = [(t1_at(), "3d", "selected"), (t1_at(slice_mm=1.5, **GRE_T1), "3d", "selected"),
             (t1_at(slice_mm=1.6), "any", "selected_fallback"),
             (t1_at(in_plane=1.4, slice_mm=1.0), "any", "selected_fallback")]
    for scan, tier, outcome in cases:
        post = dict(scan, desc_phase="post", desc_tokens=["POST", "SAGITTAL", "T1"])
        session, decisions, _, _ = decide([vol(post, "T1")])
        d = decisions["T1_POST"]
        assert (session.acquisitions[0].role, d["outcome"], d["tier"][1]["name"]) == ("T1_POST", outcome, tier), scan
    scans = [vol(dict(t1_at(), desc_phase="post"), "T1"), vol(se_t1(desc_phase="post"), "T1")]
    session, decisions, _, info = decide(scans)
    d, three, two = decisions["T1_POST"], acq_of(session, "t1s"), acq_of(session, "se")
    assert (d["outcome"], d["decided_by"], d["candidate_id"], d["tier"][1]["name"]) == ("selected", "tier", three, "3d")
    assert info[two]["tier"][1]["name"] == "2d"
    _, decisions, _, _ = decide(scans, profile=REVISION_5)
    assert (decisions["T1_POST"]["outcome"], decisions["T1_POST"]["candidate_id"]) == ("selected_fallback", two)


def test_the_finer_3d_t1_wins_inside_the_tier():
    """A 1.0 mm isotropic IR-GRE T1 and a 0.94x0.94x1.40 one are both in 3d_ir_gre. T1 ranks on tier, orientation,
    native, gap and variant: the tier ties; orientation is 0 for both, as the 3D tiers list no orientation order;
    native is each scan's largest native side raised to the T1 cap of 1.1 mm, so 1.1 against 1.4, and the 1.0 mm scan
    wins, decided_by native, in either order."""
    fine, thick = ge_t1(), t1_at()
    for order in ((fine, thick), (thick, fine)):
        session, decisions, _, info = decide([vol(r, "T1") for r in order])
        d, a, b = decisions["T1"], acq_of(session, "t1"), acq_of(session, "t1s")
        assert (d["outcome"], d["decided_by"], d["candidate_id"], d["runner_up"]) == ("selected", "native", a, b)
        assert [info[x]["tier"][1]["name"] for x in (a, b)] == ["3d_ir_gre", "3d_ir_gre"]
        assert (info[a]["rank"], info[b]["rank"]) == (1, 2)
    acqs = {x.id: x for x in session.acquisitions}
    rp = sr.DEFAULT_PROFILE["roles"]["T1"]
    assert sr.RANKING["T1"] == ("tier", "orientation", "native", "gap", "variant")
    assert [sr.component(n, acqs[a], info[a]["tier"], rp) for n in sr.RANKING["T1"]] == [0, 0, 1.1, 0, (3, 0)]
    assert [sr.component(n, acqs[b], info[b]["tier"], rp) for n in sr.RANKING["T1"]] == [0, 0, 1.4, 0, (3, 0)]
    # Tier comes first: a 1.40 mm IR-GRE in 3d_ir_gre outranks a 1.0 mm T1_3D_GRE in 3d_gre, as a 1.3 mm one did.
    session, decisions, _, _ = decide([vol(ge_t1(**GRE_T1), "T1"), vol(thick, "T1")])
    assert (decisions["T1"]["decided_by"], decisions["T1"]["candidate_id"]) == ("tier", acq_of(session, "t1s"))


def test_a_3d_t1_with_1_4_mm_slices_ranks_above_a_2d_t1():
    """Tier decides between an IR-GRE T1 of 0.94 mm pixels and 1.4 mm slices (3d_ir_gre) and a 2D spin-echo T1 of
    1.0 mm pixels and 5 mm slices (2d): the 3D scan wins, selected outright. Under revision 5's limits, which a profile
    with its own tiers keeps, the 3D scan sits in any, below the 2D one, which then wins as a fallback."""
    scans = [vol(t1_at(), "T1"), vol(se_t1(), "T1")]
    session, decisions, _, info = decide(scans)
    d, three, two = decisions["T1"], acq_of(session, "t1s"), acq_of(session, "se")
    assert [a.family for a in session.acquisitions if a.id == two] == ["T1_2D_SE"]
    assert (d["outcome"], d["decided_by"], d["candidate_id"], d["runner_up"], d["tier"][1]["name"]) == \
        ("selected", "tier", three, two, "3d_ir_gre")
    assert info[two]["tier"][1]["name"] == "2d"
    _, decisions, _, info = decide(scans, profile=REVISION_5)
    d = decisions["T1"]
    assert (d["outcome"], d["decided_by"], d["candidate_id"], d["tier"][1]["name"]) == \
        ("selected_fallback", "tier", two, "2d")
    assert info[three]["tier"][1]["name"] == "any"


def test_profiles_without_their_own_tiers_take_the_new_limits():
    """A profile file that sets no tiers inherits the default ones, so slices up to 1.5 mm: one with only a name, a
    version and repeat_policy, and one that sets other keys of T1 and T1_POST. A profile that sets a role's tiers keeps
    them, and only that role's."""
    default = sr.DEFAULT_PROFILE["roles"]
    for data in ({"name": "my_study", "version": 1, "repeat_policy": "later"},
                 {"roles": {"T1": {"min_extent_mm": None}, "T1_POST": {"require": {"isotropic": True}}}}):
        profile = sr.load_profile(data)
        assert all(profile["roles"][r]["tiers"] == default[r]["tiers"] for r in ("T1", "T1_POST")), data
        _, decisions, _, _ = decide([vol(t1_at(), "T1"), vol(se_t1(), "T1")], profile=profile)
        assert decisions["T1"]["tier"][1]["name"] == "3d_ir_gre"
    own = sr.load_profile({"name": "own", "roles": {"T1": {"tiers": revision_5("T1")}}})
    assert own["roles"]["T1"]["tiers"] == revision_5("T1")
    assert own["roles"]["T1_POST"]["tiers"] == default["T1_POST"]["tiers"]
    _, decisions, _, _ = decide([vol(t1_at(), "T1"), vol(se_t1(), "T1")], profile=own)
    assert decisions["T1"]["tier"][1]["name"] == "2d"


def test_overrides_keep_their_meaning_and_a_tie_in_review_is_now_decided():
    """Overrides name candidates, never tiers. At a visit with a 1.40 mm 3D T1 and a 2D T1: choose the 2D T1 still
    selects it (the 3D T1 is now the rules' recommendation); exclude the 3D T1 leaves the 2D T1, a fallback. And a
    1.40 mm IR-GRE T1 with a T1_3D_GRE of the same size, both in any under revision 5, tied (review_required,
    unresolved_tie); now in 3d_ir_gre and 3d_gre, the IR-GRE wins by tier."""
    scans = [vol(t1_at(), "T1"), vol(se_t1(), "T1")]
    session, *_ = decide(scans)
    three, two = acq_of(session, "t1s"), acq_of(session, "se")
    _, decisions, _, _ = decide(scans, overrides={"T1": {"choose": two, "none": False, "exclude": set()}})
    d = decisions["T1"]
    assert (d["outcome"], d["decided_by"], d["candidate_id"], d["rule_recommendation"], d["tier"][1]["name"]) == \
        ("selected", "override", two, three, "2d")
    _, decisions, _, _ = decide(scans, overrides={"T1": {"choose": None, "none": False, "exclude": {three}}})
    d = decisions["T1"]
    assert (d["outcome"], d["decided_by"], d["candidate_id"]) == ("selected_fallback", "only_eligible", two)
    tie = [vol(t1_at(), "T1"), vol(t1_at("gre", 8, acq_rel_s=900.0, **GRE_T1), "T1")]
    _, decisions, _, _ = decide(tie, profile=REVISION_5)
    assert (decisions["T1"]["outcome"], decisions["T1"]["reasons"]) == ("review_required", ["unresolved_tie"])
    session, decisions, _, _ = decide(tie)
    d = decisions["T1"]
    assert (d["outcome"], d["decided_by"], d["candidate_id"], d["tier"][1]["name"]) == \
        ("selected", "tier", acq_of(session, "t1s"), "3d_ir_gre")


# ---- a decision remembers what the reviewer saw (rules revision 8, 0.21.0) -----------------------------------------

def reviewed(action, candidate=None, seen=()):
    """A T1 override row as command.load_overrides reads it: choose or none, with its seen_candidates."""
    return {"T1": {"choose": candidate if action == "choose" else None, "none": action == "none", "exclude": set(),
                   "seen": frozenset(seen) or None}}


def test_a_none_goes_stale_and_a_choose_is_flagged_when_a_new_eligible_candidate_appears():
    """The reviewer saw T1 a. A later download adds b, eligible: the none goes to review as override_stale, and a
    choose keeps a with the warning new_candidates_since_review."""
    first, second = ge_t1("a", 3), ge_t1("b", 7, acq_rel_s=900.0, for_hash="F2")
    session, decisions, _, _ = decide([vol(first, "T1")])
    seen = acq_of(session, "a")
    _, decisions, _, _ = decide([vol(first, "T1")], overrides=reviewed("none", seen=[seen]))
    assert (decisions["T1"]["outcome"], decisions["T1"]["decided_by"]) == ("no_eligible_candidate", "override")
    both = [vol(first, "T1"), vol(second, "T1")]
    session, decisions, fates, _ = decide(both, overrides=reviewed("none", seen=[seen]))
    t1 = decisions["T1"]
    assert (t1["outcome"], t1["reasons"], t1["decided_by"], t1["candidate_id"]) == \
        ("review_required", ["override_stale"], "", "")
    assert {fates[v]["fate"] for v in session.volumes} == {"pending_review"}
    _, decisions, _, _ = decide([vol(first, "T1"), vol(second, "T1")], overrides=reviewed("choose", seen, [seen]))
    t1 = decisions["T1"]
    assert (t1["outcome"], t1["decided_by"], t1["candidate_id"]) == ("selected", "override", seen)
    assert {"override_applied", "new_candidates_since_review"} <= set(t1["warnings"])


def test_a_row_without_seen_candidates_and_a_new_ineligible_candidate_change_nothing():
    """An empty seen_candidates (a hand-written row, or one written before 0.21.0) is applied as in 0.20.0, and a new
    candidate that fails a gate (here uneven spacing) does not reopen a none."""
    first, second = ge_t1("a", 3), ge_t1("b", 7, acq_rel_s=900.0, for_hash="F2")
    uneven = ge_t1("c", 9, acq_rel_s=1500.0, for_hash="F3", uniform_spacing=False)
    seen = acq_of(decide([vol(first, "T1")])[0], "a")
    both = [vol(first, "T1"), vol(second, "T1")]
    _, decisions, _, _ = decide(both, overrides=reviewed("none"))
    assert (decisions["T1"]["outcome"], decisions["T1"]["decided_by"]) == ("no_eligible_candidate", "override")
    _, decisions, _, _ = decide(both, overrides=reviewed("choose", seen))
    assert decisions["T1"]["candidate_id"] == seen and "new_candidates_since_review" not in decisions["T1"]["warnings"]
    session, decisions, _, info = decide([vol(first, "T1"), vol(uneven, "T1")], overrides=reviewed("none", seen=[seen]))
    assert info[acq_of(session, "c")]["reasons"] == ["uneven_spacing"]
    assert (decisions["T1"]["outcome"], decisions["T1"]["decided_by"]) == ("no_eligible_candidate", "override")
    _, decisions, _, _ = decide([vol(first, "T1"), vol(uneven, "T1")], overrides=reviewed("choose", seen, [seen]))
    assert "override_applied" in decisions["T1"]["warnings"]
    assert "new_candidates_since_review" not in decisions["T1"]["warnings"]

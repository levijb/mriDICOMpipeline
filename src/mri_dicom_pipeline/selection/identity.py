"""Scan selection, part 1: what each published volume is (design: scan selection, section 5).

Pure functions over normalized records: native sampling, sequence families,
volume roles, acquisitions (echoes and magnitude/phase parts of one run),
links from derived volumes to their source, and contrast phase. Records come
from metadata.py; decisions are made in rules.py.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import hashlib
import math
import re

from ..classify import contrast_phase, says_c

# Description tokens kept in reports; every other word is dropped (D6).
VOCABULARY = frozenset(
    "T1 T2 FLAIR MPRAGE RAGE BRAVO SPGR FSPGR IR TFE TFL SPACE CUBE VISTA 3D 2D VOL ISO "
    "AX AXIAL SAG SAGITTAL COR CORONAL OBL PRE POST GAD GADO CONTRAST C REFORMAT MPR MIP MINIP "
    "DWI DTI DIFFUSION TRACE ADC EADC SWI SWAN QSM PHA PHASE MAG REPEAT RPT REDO RETAKE MOCO".split())

# Classifier labels that keep their role whatever the header parameters say (5.4, rule 2).
SPECIALIZED = frozenset({"ADC", "EADC", "SWI", "SWI_PHASE", "SWI_MINIP", "QSM", "GRE", "MRA", "MRV", "PERFUSION"})
STRUCTURAL_LABELS = frozenset({"T1", "T1_POST", "T2", "FLAIR", "DWI"})
# Roles whose volumes are derived by definition (5.4).
DERIVED_ROLES = frozenset({"ADC", "EADC", "SWI_MINIP"})
# ImageType tokens of derived images, also when value 1 says ORIGINAL (5.4). Siemens labels its processed SWI
# image ORIGINAL\PRIMARY\M\SWI although it computes it from the magnitude and phase images (R4-F-019).
DERIVED_TOKENS = frozenset({"REFORMATTED", "MPR", "MIP", "MIN IP", "MINIP", "MNIP", "PROJECTION IMAGE",
                            "ADC", "EADC", "TRACEW", "FA", "SWI"})
REFORMAT_TOKENS = frozenset({"REFORMATTED", "MPR"})
PROJECTION_TOKENS = frozenset({"MIP", "MIN IP", "MINIP", "MNIP", "PROJECTION IMAGE"})
VARIANT_TOKENS = frozenset({"DIS2D", "DIS3D", "ND", "NORM"})
PART_TOKENS = {"M": "mag", "MAGNITUDE": "mag", "P": "phase", "PHASE": "phase", "R": "real", "REAL": "real",
               "I": "imag", "IMAGINARY": "imag"}
# Roles that never get acquisitions: every volume is kept (6.1).
KEPT_ROLES = frozenset({"LOCALIZER", "MRA", "MRV", "PERFUSION"})
# Parent roles of a derived group's role (5.6).
PARENT_ROLES = {"T1": {"T1", "T1_POST"}, "T1_POST": {"T1", "T1_POST"}, "T2": {"T2"}, "FLAIR": {"FLAIR"},
                "GRE": {"GRE"}, "DWI": {"DWI"}, "SWI": {"SWI"}, "SWI_PHASE": {"SWI"}, "ADC": {"DWI"},
                "EADC": {"DWI"}, "SWI_MINIP": {"SWI"}, "QSM": {"QSM", "SWI", "GRE"}}
# Ladder rungs per derived kind (5.6).
RUNGS = {"reformat": ("reference", "frame_of_reference", "parameters", "acquisition_time", "series_order"),
         "projection": ("reference", "frame_of_reference", "z_range", "parameters", "acquisition_time",
                        "series_order"),
         "map": ("reference", "frame_of_reference", "geometry", "parameters", "acquisition_time", "series_order")}
STRUCTURAL_ROLE = {"T1": "T1", "FLAIR": "FLAIR", "T2": "T2"}
# Label and parameter family pairs that agree although their roles differ (5.4, rules revision 5): a T1-weighted
# inversion recovery labelled FLAIR ("T1 FLAIR") and a FLAIR labelled T2 (Siemens "t2_spc_da-fl", "t2_tirm").
LABEL_FAMILY_AGREES = frozenset({("FLAIR", "T1_2D_IR"), ("T2", "FLAIR_3D"), ("T2", "FLAIR_2D")})
# Families given by the label when the parameters name none (label_family); profiles list them in fallback tiers.
LABEL_FAMILIES = frozenset({"T1_3D_TSE", "T1_2D_GRE", "FLAIR_3D_LOWTI"})
# Rule 5 (5.7, rules revision 5): a pre by time alone needs the scan this far before the first post series, and
# series numbers shared by series acquired further apart than NUMBER_SPREAD_S cannot order series.
TIMING_MIN_GAP_S = 300
NUMBER_SPREAD_S = 60
# In a visit, each later sitting's series numbers are moved past the earlier ones' by this much (command.py).
VISIT_NUMBER_GAP = 1_000_000


def short_hash(text):
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def sitting_of(record):
    """The sitting of a series record in its visit (command.visit_series): visit_sitting, else visit_part (records
    merged before 0.19.0, and hand-made ones), else 0."""
    record = record or {}
    for key in ("visit_sitting", "visit_part"):
        if record.get(key) is not None:
            return record[key]
    return 0


def _other_session_of_sitting(a, b):
    """True when two series records come from different sessions of one sitting (command.visit_series): separate
    exports of one exam, each of which renames the frame of reference."""
    a, b = a or {}, b or {}
    if any(r.get(key) is None for r in (a, b) for key in ("visit_sitting", "visit_part")):
        return False
    return a["visit_sitting"] == b["visit_sitting"] and a["visit_part"] != b["visit_part"]


def copy_in_other_upload(a, b):
    """True when b is a copy of a, two acquisitions or two derived groups, from another session of the same sitting
    (rules revision 10). Acquisitions are copies by build_acquisitions; groups when they are one series or their
    headers agree as an acquisition's copies do. Two maps can agree so (two ADC maps of one DWI), so a rule that drops
    a copy compares the images first (rules.copies_match)."""
    if isinstance(a, Acquisition) != isinstance(b, Acquisition):
        return False
    first, second = (a.primary, b.primary) if isinstance(a, Acquisition) else (a.members[0], b.members[0])
    if a is b or not _other_session_of_sitting(first.series, second.series):
        return False
    if isinstance(a, Acquisition):
        return b.id in a.duplicate_of
    return (a.role, a.kind) == (b.role, b.kind) and (
        _same_series(first, second) or first.image_type == second.image_type and close(first.te, second.te)
        and _identity_match(first, second))


def seconds_between(a, b):
    """The seconds from series record a's acquisition to b's, or None. Two series of an upload whose clock can't be
    compared with its exam's (command.visit_series) are compared on their own upload's clock."""
    field = "acq_rel_s"
    if a.get(field) is None and b.get(field) is None and a.get("visit_part") == b.get("visit_part"):
        field = "own_rel_s"
    return None if a.get(field) is None or b.get(field) is None else b[field] - a[field]


def bolus_phase(s):
    """'post' when the contrast was given before the series was acquired, else 'pre' (5.7, rule 1)."""
    return "post" if s["bolus_rel_s"] < s["acq_rel_s"] else "pre"


def _tokens(text):
    return [t for t in re.split(r"[^A-Z0-9*]+", f" {text or ''} ".upper()) if t]


def description_tokens(description, protocol):
    """(sorted vocabulary tokens, count of dropped words) of a series description and protocol name. The token C is
    the description's own (post_word): a protocol is often the whole exam's."""
    tokens = _tokens(f"{description or ''} {protocol or ''}")
    kept = {t for t in tokens if t in VOCABULARY and (t != "C" or says_c(description))}
    return sorted(kept), sum(t not in VOCABULARY for t in tokens)


def description_phase(description, protocol):
    """'post', 'pre' or None from a series' names, as the classifier reads them; computed in memory, text discarded
    (5.7, rule 3)."""
    return contrast_phase(description, protocol)


def close(a, b, rel=0.01, absolute=1e-6):
    """Equal within a relative tolerance; two missing values are equal, one missing value is not."""
    if a is None or b is None:
        return a is None and b is None
    return abs(a - b) <= max(rel * max(abs(a), abs(b)), absolute)


def orientation(iop):
    """AX, COR, SAG or oblique from ImageOrientationPatient, or None."""
    if not iop or len(iop) != 6:
        return None
    r, c = iop[:3], iop[3:]
    n = (r[1] * c[2] - r[2] * c[1], r[2] * c[0] - r[0] * c[2], r[0] * c[1] - r[1] * c[0])
    norm = math.sqrt(sum(x * x for x in n))
    if not norm:
        return None
    axis = max(range(3), key=lambda i: abs(n[i]))
    return ("SAG", "COR", "AX")[axis] if abs(n[axis]) >= 0.95 * norm else "oblique"


def native_sampling(rec):
    """Native resolution from AcquisitionMatrix and field of view, never the reconstructed grid (5.3).

    'inplane' lists (row_mm, col_mm) per possible phase-direction assignment (one when the
    direction is known, two when it is missing, none without a matrix).
    """
    pixel, rows, cols = rec.get("pixel_mm"), rec.get("rows"), rec.get("cols")
    matrix = rec.get("acq_matrix") or [0, 0, 0, 0]
    n_freq = (matrix[0] or matrix[1]) if len(matrix) == 4 else 0
    n_phase = (matrix[2] or matrix[3]) if len(matrix) == 4 else 0
    inplane = []
    if pixel and len(pixel) == 2 and rows and cols and n_freq and n_phase:
        fov_row, fov_col = cols * pixel[1], rows * pixel[0]
        options = {"ROW": (fov_row / n_phase, fov_col / n_freq), "COL": (fov_row / n_freq, fov_col / n_phase)}
        direction = rec.get("phase_dir")
        inplane = [options[direction]] if direction in options else [options["ROW"], options["COL"]]
    thick = rec.get("thick_mm")
    step = rec.get("step_mm") or rec.get("sbs_mm")
    gap = round(step - thick, 4) if step is not None and thick is not None else None
    max_inplane = max(max(pair) for pair in inplane) if inplane else None
    native_max = max(max_inplane, thick) if max_inplane is not None and thick is not None else None
    interpolated = bool(inplane and pixel and len(pixel) == 2
                        and (pixel[1] < 0.75 * inplane[0][0] or pixel[0] < 0.75 * inplane[0][1]))
    return {"inplane": inplane, "max_inplane": max_inplane, "slice": thick, "gap": gap, "max": native_max,
            "interpolated": interpolated}


def native_text(sampling):
    if not sampling["inplane"] or sampling["slice"] is None:
        return ""
    row, col = sampling["inplane"][0]
    return f"{row:.2f}x{col:.2f}x{sampling['slice']:.2f}"


def structural_family(p):
    """The T1/FLAIR/T2 sequence family of a parameter set, or None (5.4 table). Times in ms.

    Vendor conventions in real exports (2026-11-19): Siemens can omit IR when it gives an inversion
    time (MPRAGE, SPACE FLAIR); Philips gives IR without SE for an inversion-recovery spin echo and
    no inversion time for a 3D T1 TFE; GE research-mode sequences give RM instead of the sequence
    type, so the timing decides.
    """
    mr, seq, var, opt = p.get("mr_acq"), set(p.get("scan_seq") or ()), set(p.get("seq_var") or ()), \
        set(p.get("scan_opt") or ())
    tr, te, ti = p.get("tr"), p.get("te"), p.get("ti")
    research = "RM" in seq
    inversion = "IR" in seq or bool(ti)
    prepared = inversion or "MP" in var or "IR_GEMS" in opt
    gradient_echo, spin_echo = "GR" in seq or research, "SE" in seq or research
    inversion_spin_echo = inversion and (spin_echo or "IR" in seq) and not seq & {"GR", "EP"}

    def known(*values):
        return all(v is not None for v in values)

    if mr == "3D" and gradient_echo and prepared and known(ti, te, tr) and 300 <= ti <= 1300 and te <= 10 \
            and tr <= 3000:
        return "T1_3D_IRGRE"  # TR 3000 ms is in (rules revision 5): a Skyra MPRAGE uses it
    if mr == "3D" and "GR" in seq and "MP" in var and ti is None and known(te, tr) and te <= 10 and tr <= 50:
        return "T1_3D_IRGRE"  # Philips 3D T1 TFE; its TR is one shot's
    if mr == "3D" and "GR" in seq and not prepared and p.get("single_echo", True) and known(te, tr) \
            and te <= 10 and tr <= 50:
        return "T1_3D_GRE"
    if mr == "2D" and inversion_spin_echo and known(ti, te) and 600 <= ti <= 1300 and te <= 40:
        return "T1_2D_IR"
    if mr == "2D" and "SE" in seq and not inversion and known(tr, te) and tr <= 1000 and te <= 30:
        return "T1_2D_SE"
    if inversion_spin_echo and known(ti, tr, te) and 1400 <= ti <= 3000 and tr >= 4000 and te >= 70:
        return {"3D": "FLAIR_3D", "2D": "FLAIR_2D"}.get(mr)
    if spin_echo and not inversion and "EP" not in seq and known(tr, te):
        if mr == "3D" and tr >= 1500 and 60 <= te <= 500:
            return "T2_3D_TSE"
        if mr == "2D" and tr >= 2000 and 60 <= te <= 200:
            return "T2_2D_TSE"
    return None


def label_family(label, p):
    """A family for a volume whose role comes from its label because its parameters name none (5.4, rules revision
    5), or None. The label must agree and the parameters must sit inside these ranges (times in ms):

      T1_3D_TSE (T1 SPACE or CUBE): label T1 or T1_POST; 3D; SE; no IR, no TI, no GR or EP; TR 300-800; TE 5-25.
      T1_2D_GRE: label T1 or T1_POST; 2D; GR; no IR, no TI, no EP, no MP; TR 150-500; TE 5 or less.
      FLAIR_3D_LOWTI (GE CUBE FLAIR): label FLAIR; 3D; inversion spin echo (IR or a TI, no GR or EP); TI 1200-1400;
      TR 4000 or more; TE 70 or more.

    A T2 or PD SPACE has a longer TR and TE, a T2* GRE a longer TE, and a T1-IR a short TE, so none of them fits.
    Profiles list these families in fallback tiers only.
    """
    seq, var = set(p.get("scan_seq") or ()), set(p.get("seq_var") or ())
    mr, tr, te, ti = p.get("mr_acq"), p.get("tr"), p.get("te"), p.get("ti")
    if tr is None or te is None:
        return None
    if label in ("T1", "T1_POST"):
        if mr == "3D" and "SE" in seq and not seq & {"GR", "EP", "IR"} and not ti and 300 <= tr <= 800 \
                and 5 <= te <= 25:
            return "T1_3D_TSE"
        if mr == "2D" and "GR" in seq and not seq & {"IR", "EP"} and not ti and "MP" not in var and 150 <= tr <= 500 \
                and te <= 5:
            return "T1_2D_GRE"
    if label == "FLAIR" and mr == "3D" and ("IR" in seq or ti) and not seq & {"GR", "EP"} and ti is not None \
            and 1200 <= ti < 1400 and tr >= 4000 and te >= 70:
        return "FLAIR_3D_LOWTI"
    return None


def family_role(family):
    return STRUCTURAL_ROLE.get(family.split("_", 1)[0]) if family else None


def gradient_stats(bvals, bvecs, n_volumes):
    """Diffusion facts from .bval/.bvec values (5.2): b0 count, shells, b_max, directions per shell.

    Directions are counted from the vectors whenever there is one per b-value, also when the count differs
    from the NIfTI's 4th dimension (R4-F-004).
    """
    one_per_value = len(bvecs) == 3 and all(len(row) == len(bvals) for row in bvecs)
    mismatch = not one_per_value or (n_volumes is not None and len(bvals) != n_volumes)
    shells = {}
    for i, b in enumerate(bvals):
        if b <= 50:
            continue
        found = shells.setdefault(int(round(b / 50.0) * 50), [])
        if not one_per_value:
            continue
        v = (bvecs[0][i], bvecs[1][i], bvecs[2][i])
        norm = math.sqrt(sum(x * x for x in v))
        if norm < 1e-6:
            continue  # a trace or derived volume: b > 0 with no direction
        u = tuple(x / norm for x in v)
        if not any(abs(sum(a * b2 for a, b2 in zip(u, w))) >= 0.995 for w in found):
            found.append(u)
    return {"n_volumes": len(bvals), "b0": sum(b <= 50 for b in bvals), "shells": sorted(shells),
            "b_max": max(shells) if shells else None,
            "n_dirs": max((len(d) for d in shells.values()), default=0), "mismatch": mismatch}


def gradients_lost(gradients, series):
    """True when the gradient files of a multi-volume series hold no b-value above 50 while its headers state
    no b-value at all: dcm2niix wrote zeros because the export lost the gradient table, so this is not a
    b0-only scan (R4-F-012). A record without has_b_value (older records) says nothing."""
    return bool(gradients) and gradients["n_volumes"] > 1 and not gradients["shells"] \
        and (series or {}).get("has_b_value") is False


def dwi_family(gradients, min_tensor_directions):
    if gradients is None:
        return "DWI_UNKNOWN"
    if not gradients["shells"]:
        return "DWI_B0_ONLY"
    return "DWI_TENSOR" if gradients["n_dirs"] >= min_tensor_directions else "DWI_TRACE"


def generic_family(role, mr_acq):
    return f"{'SWI' if role == 'SWI_PHASE' else role}_{mr_acq if mr_acq in ('2D', '3D') else 'UNKNOWN'}"


def _sequence_tokens(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v).upper() for v in value]
    return [t for t in re.split(r"[\\_ ]+", str(value).upper()) if t]


def _ms(seconds):
    return round(float(seconds) * 1000, 4) if isinstance(seconds, (int, float)) else None


@dataclass(eq=False)
class Volume:
    """One published volume (a .nii.gz with its sidecar) and what selection made of it."""
    relpath: str
    sha256: str
    folder: str
    token: str
    companions: list
    sidecar: dict
    dims: list
    gradients: dict | None
    series: dict | None
    json_sha256: str = ""
    vid: str = ""
    role: str | None = None
    family: str = ""
    role_rule: int = 6
    kind: str = "native"
    part: str = "mag"
    te: float | None = None
    image_type: list = field(default_factory=list)
    issues: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    acq: "Acquisition | None" = None
    group: "Group | None" = None
    t1_family: bool = False
    # 0.32.0: why the volume's images may hold text in their pixels (burned_in.REASONS; empty for an ordinary scan),
    # and whether prepare read BurnedInAnnotation for its session (metadata.mark_volumes).
    burned_in: list = field(default_factory=list)
    burned_in_tag_read: bool = True
    # 0.33.3: the signs of a capture it has (burned_in.SIGNS). They change no decision: a BIDS manifest names those of
    # an unmarked volume, and export lists it to be looked at.
    capture_signs: list = field(default_factory=list)

    @property
    def mixed(self):
        return bool(self.series and self.series.get("mixed"))

    def s(self, key, default=None):
        """A field of the series record (None for a missing or mixed record)."""
        return default if not self.series or self.series.get("mixed") else self.series.get(key, default)


@dataclass(eq=False)
class Acquisition:
    members: list
    id: str
    role: str
    primary: Volume
    n_echoes: int
    has_phase: bool
    phase_only: bool
    issues: list
    duplicate_of: set = field(default_factory=set)
    phase: str = "unknown"
    evidence: str = "none"
    warnings: list = field(default_factory=list)

    @property
    def family(self):
        return self.primary.family


@dataclass(eq=False)
class Group:
    """The derived volumes of one series, linked to a parent acquisition or not (5.6)."""
    members: list
    id: str
    role: str
    kind: str
    series: dict | None
    link_state: str = "no_parent"
    link_rung: str = ""
    parent: Acquisition | None = None
    candidates: list = field(default_factory=list)
    phase: str = "unknown"
    evidence: str = "none"


def setup_volume(v, min_tensor_directions):
    """Fill a volume's id, part, echo, kind, role and family (5.2, 5.4)."""
    v.vid = short_hash(f"{v.relpath}:{v.sha256}")
    s, sc = v.series, v.sidecar
    if v.burned_in:
        # A screenshot, secondary capture or scanned document (0.32.0). Its role and its place in a selection are
        # decided as before; the warning follows it into both reports, and a BIDS root never holds it (bids._entry).
        v.warnings.append("burned_in_text")
    if s is None:
        v.issues.append("metadata_unavailable")
    elif s.get("multiframe"):
        v.issues.append("metadata_unavailable")
    if v.mixed:
        v.issues.append("mixed_series")
    own = _sequence_tokens(sc.get("ImageType")) if sc.get("ImageType") else list(v.s("image_type", []))
    sidecar_parts = {PART_TOKENS[t] for t in own if t in PART_TOKENS}
    # Siemens XA keeps its distortion and normalization tokens in ImageTypeText, which the sidecar omits.
    v.image_type = own + [t for t in v.s("image_type", []) if t in VARIANT_TOKENS and t not in own]
    series_parts = {k for k, n in (v.s("parts") or {}).items() if n}
    if len(sidecar_parts) == 1:
        v.part = next(iter(sidecar_parts))
    elif len(series_parts) <= 1:
        v.part = next(iter(series_parts), "mag")
    else:
        v.part = "unknown"
        v.issues.append("metadata_unavailable")
    echoes = v.s("echoes") or []
    sidecar_te = _ms(sc.get("EchoTime"))
    if len(echoes) > 1:
        match = [e["te_ms"] for e in echoes if sidecar_te is not None and close(e["te_ms"], sidecar_te)]
        v.te = match[0] if match else None
        if not match:
            v.issues.append("metadata_unavailable")
    elif v.series and not v.mixed:
        v.te = v.s("te_ms")
    else:
        v.te = sidecar_te
    if v.mixed or v.series is None:
        params = {"mr_acq": sc.get("MRAcquisitionType"), "scan_seq": _sequence_tokens(sc.get("ScanningSequence")),
                  "seq_var": _sequence_tokens(sc.get("SequenceVariant")), "scan_opt": [],
                  "tr": _ms(sc.get("RepetitionTime")), "te": v.te, "ti": _ms(sc.get("InversionTime")),
                  "single_echo": sc.get("EchoNumber") in (None, 1)}
    else:
        params = {"mr_acq": v.s("mr_acq"), "scan_seq": v.s("scan_seq"), "seq_var": v.s("seq_var"),
                  "scan_opt": v.s("scan_opt"), "tr": v.s("tr_ms"), "te": v.te, "ti": v.s("ti_ms"),
                  "single_echo": len(echoes) <= 1}
    mr_acq = params["mr_acq"]
    structural = structural_family(params)
    label = v.folder
    labelled = None
    if label == "LOCALIZER" or v.s("localizer") or "LOCALIZER" in v.image_type:
        v.role, v.role_rule = "LOCALIZER", 1
    elif label in SPECIALIZED:
        v.role, v.role_rule = label, 2
        if structural:
            v.warnings.append("label_parameter_conflict")
    elif v.gradients is not None or "DIFFUSION" in v.image_type:
        v.role, v.role_rule = "DWI", 3
    elif structural:
        v.role, v.role_rule = family_role(structural), 4
        v.t1_family = v.role == "T1"
        label_role = "T1" if label == "T1_POST" else label
        if label in STRUCTURAL_LABELS and label_role != v.role and (label, structural) not in LABEL_FAMILY_AGREES:
            v.warnings.append("label_parameter_conflict")
    elif label in STRUCTURAL_LABELS:
        # T1_POST is a T1 that split_t1 finds post: the folder's label may be an older classifier's (revision 13).
        v.role, v.role_rule = "T1" if label == "T1_POST" else label, 5
        v.t1_family = v.role == "T1"
        labelled = label_family(label, params)
        if labelled:
            v.warnings.append("family_by_label")
    if v.role in (None, "LOCALIZER"):
        v.family = v.role or ""
    elif v.role == "DWI":
        lost = gradients_lost(v.gradients, None if v.mixed else v.series)
        v.family = ("UNCLASSIFIED" if v.role_rule != 3 else "DWI_UNKNOWN" if lost
                    else dwi_family(v.gradients, min_tensor_directions))
    elif v.role in ("T1", "T1_POST", "T2", "FLAIR"):
        v.family = structural or labelled or "UNCLASSIFIED"
    else:
        v.family = generic_family(v.role, mr_acq)
    derived = (bool(v.image_type) and v.image_type[0] == "DERIVED") or bool(DERIVED_TOKENS & set(v.image_type))
    if v.role in DERIVED_ROLES:
        if not derived and v.image_type and v.image_type[0] == "ORIGINAL":
            v.warnings.append("derived_by_role")
        derived = True
    if derived:
        tokens = set(v.image_type)
        v.kind = ("reformat" if tokens & REFORMAT_TOKENS else
                  "projection" if tokens & PROJECTION_TOKENS or v.role == "SWI_MINIP" else "map")


def _same_series(a, b):
    """True for two volumes of one series, also when it is in two uploads (command.visit_series: KEY and KEY@k)."""
    return a.series["series_key"].split("@")[0] == b.series["series_key"].split("@")[0]


def _identity_match(a, b):
    """True when two native volumes of different series share one acquisition's identity (5.5, rule 2).

    The frames of reference must match, except between volumes from different sessions of one sitting, whose
    exports rename them (rules revision 7). One series in two such sessions was acquired once, so it needs no time
    (revision 12).
    """
    other_upload = _other_session_of_sitting(a.series, b.series)
    if not other_upload and (a.s("for_hash") is None or a.s("for_hash") != b.s("for_hash")):
        return False
    if not (other_upload and _same_series(a, b)):
        apart = seconds_between(a.series, b.series)
        if apart is None or abs(apart) > 1:
            return False
    if a.s("orientation") is None or a.s("orientation") != b.s("orientation"):
        return False
    if (a.s("rows"), a.s("cols"), a.s("n_positions")) != (b.s("rows"), b.s("cols"), b.s("n_positions")):
        return False
    for key in ("pos_min", "pos_max"):
        if a.s(key) is None or b.s(key) is None or abs(a.s(key) - b.s(key)) > 0.1:
            return False
    return all(close(a.s(key), b.s(key)) for key in ("tr_ms", "ti_ms", "flip_deg"))


def _clash(xs, ys):
    """True when two groups hold volumes of different series with the same TE and part: duplicates (5.5)."""
    return any(x.series["series_key"] != y.series["series_key"] and x.part == y.part and close(x.te, y.te)
               for x in xs for y in ys)


def _join_order(xs, ys):
    """Rule 2 joins series pair by series pair: the most shared echo times first, then by series number (5.5)."""
    shared = {x.te for x in xs if x.te is not None and any(y.te is not None and close(x.te, y.te) for y in ys)}
    numbers = sorted((n is None, n or 0) for n in (xs[0].s("series_number"), ys[0].s("series_number")))
    return -len(shared), numbers, sorted((min(v.relpath for v in xs), min(v.relpath for v in ys)))


def build_acquisitions(volumes):
    """Group native volumes into acquisitions and record duplicates (5.5).

    Rule 1 joins the outputs of each series first. Rule 2 then joins series pair by series pair and never puts
    two volumes of different series with the same TE and part into one acquisition, even when each of them
    matches a third series: such an acquisition would list itself in duplicate_of (R4-F-019, R4-F-020). Two
    such series are duplicates when they also have the same role; otherwise each is its own acquisition.
    """
    natives = [v for v in volumes if v.kind == "native" and v.role and v.role not in KEPT_ROLES]
    parent = list(range(len(natives)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    duplicates, joins = [], []
    for i, a in enumerate(natives):
        for j in range(i + 1, len(natives)):
            b = natives[j]
            if a.series is None or b.series is None or a.mixed or b.mixed:
                continue
            same_series = a.series["series_key"] == b.series["series_key"]
            if not same_series and not _identity_match(a, b):
                continue
            if a.part != b.part or not close(a.te, b.te):
                if same_series:
                    parent[find(i)] = find(j)
                else:
                    joins.append((i, j))
            elif same_series:
                for v in (a, b):
                    if "multiple_outputs_same_series" not in v.issues:
                        v.issues.append("multiple_outputs_same_series")
            elif a.role == b.role:
                # Duplicates also need the same role: GE's SWAN phase series has no phase marker in its headers,
                # and only its description (role SWI_PHASE) tells it from the magnitude (R4-F-021; header-only, D10).
                duplicates.append((a, b))
    groups = {}
    for i, v in enumerate(natives):
        groups.setdefault(find(i), []).append(v)
    pairs = {tuple(sorted((find(i), find(j)))) for i, j in joins}
    for x, y in sorted(pairs, key=lambda pair: _join_order(groups[pair[0]], groups[pair[1]])):
        x, y = find(x), find(y)
        if x != y and not _clash(groups[x], groups[y]):
            parent[x] = y
            groups[y] += groups.pop(x)
    acquisitions = []
    for members in groups.values():
        members.sort(key=lambda v: v.relpath)
        mags = [v for v in members if v.part != "phase"] or members
        roles = Counter(v.role for v in mags)
        role = sorted(roles, key=lambda r: (-roles[r], r))[0]
        issues = sorted({issue for v in members for issue in v.issues})
        if len(roles) > 1:
            issues.append("role_conflict")
        # Family, tiers and native sampling come from the first-echo magnitude member (5.5), also when its
        # parameters name no family, as the PD echo of a dual-echo PD/T2 series (R4-F-016, the HC-08 ruling).
        primary = sorted(mags, key=lambda v: (v.te is None, v.te or 0, v.relpath))[0]
        acq = Acquisition(members=members, id=short_hash("\n".join(sorted(v.vid for v in members))), role=role,
                          primary=primary, n_echoes=len({round(v.te, 1) for v in mags if v.te is not None}) or 1,
                          has_phase=any(v.part == "phase" for v in members),
                          phase_only=all(v.part == "phase" for v in members), issues=issues)
        for v in members:
            v.acq = acq
        acquisitions.append(acq)
    for a, b in duplicates:
        a.acq.duplicate_of.add(b.acq.id)
        b.acq.duplicate_of.add(a.acq.id)
    return sorted(acquisitions, key=lambda acq: acq.id)


def build_groups(volumes):
    """Derived volumes of one series form a group (5.6)."""
    found = {}
    for v in volumes:
        if v.kind != "native" and v.role and v.role not in KEPT_ROLES:
            key = v.series["series_key"] if v.series else v.vid
            found.setdefault(key, []).append(v)
    groups = []
    for members in found.values():
        members.sort(key=lambda v: v.relpath)
        first = members[0]
        group = Group(members=members, id=short_hash("\n".join(sorted(v.vid for v in members))), role=first.role,
                      kind=first.kind, series=None if first.mixed else first.series)
        for v in members:
            v.group = group
        groups.append(group)
    return sorted(groups, key=lambda g: g.id)


def _rung_filter(rung, s, candidates):
    """Candidates kept by one ladder rung, or None when the derived series lacks the field (skip)."""
    def p(acq, key):
        return acq.primary.s(key)

    if rung == "reference":
        refs = set(s.get("ref_series_keys") or ())
        if not refs:
            return None
        return [a for a in candidates if any(m.series and m.series["series_key"] in refs for m in a.members)]
    if rung == "frame_of_reference":
        if not s.get("for_hash"):
            return None
        # A candidate from another session of the same sitting passes: its export renamed the frame (revision 7).
        return [a for a in candidates
                if p(a, "for_hash") == s["for_hash"] or _other_session_of_sitting(s, a.primary.series)]
    if rung == "geometry":
        if s.get("orientation") is None or s.get("pos_min") is None:
            return None
        return [a for a in candidates if p(a, "orientation") == s["orientation"]
                and (p(a, "rows"), p(a, "cols"), p(a, "n_positions")) == (s.get("rows"), s.get("cols"), s.get("n_positions"))
                and p(a, "pos_min") is not None and abs(p(a, "pos_min") - s["pos_min"]) <= 0.5
                and abs(p(a, "pos_max") - s["pos_max"]) <= 0.5]
    if rung == "z_range":
        if s.get("orientation") is None or s.get("pos_min") is None:
            return None
        return [a for a in candidates if p(a, "orientation") == s["orientation"] and p(a, "pos_min") is not None
                and s["pos_min"] >= p(a, "pos_min") - 1 and s["pos_max"] <= p(a, "pos_max") + 1]
    if rung == "parameters":
        fields = [k for k in ("tr_ms", "ti_ms", "flip_deg", "te_ms") if s.get(k) is not None]
        if not fields:
            return None

        def matches(a):
            for key in fields:
                if key == "te_ms":
                    tes = [m.te for m in a.members if m.te is not None] or [p(a, "te_ms")]
                    if any(t is not None for t in tes) and not any(t is not None and close(t, s[key]) for t in tes):
                        return False
                elif p(a, key) is not None and not close(p(a, key), s[key]):
                    return False
            return True
        return [a for a in candidates if matches(a)]
    if rung == "acquisition_time":
        if s.get("acq_rel_s") is None and s.get("own_rel_s") is None:
            return None
        apart = [(a, seconds_between(s, a.primary.series)) for a in candidates]
        if s.get("acq_rel_s") is None and all(t is None for _, t in apart):
            return None
        return [a for a, t in apart if t is not None and abs(t) <= 1]
    if rung == "series_order":
        if s.get("series_number") is None:
            return None
        return [a for a in candidates if p(a, "series_number") is not None and p(a, "series_number") < s["series_number"]]
    raise ValueError(rung)


def link_group(group, acquisitions):
    """Run the linking ladder for one derived group (5.6)."""
    roles = PARENT_ROLES.get(group.role, set())
    candidates = [a for a in acquisitions if a.role in roles and not a.primary.mixed]
    if not candidates or group.series is None:
        group.link_state, group.candidates = "no_parent" if not candidates else "unlinked", [a.id for a in candidates]
        return
    for rung in RUNGS[group.kind]:
        kept = _rung_filter(rung, group.series, candidates)
        if kept is None:
            continue
        if not kept:
            group.link_state, group.link_rung, group.candidates = "unlinked", rung, [a.id for a in candidates]
            return
        candidates = kept
        if len(candidates) == 1:
            group.link_state, group.link_rung, group.parent = "linked", rung, candidates[0]
            group.candidates = [candidates[0].id]
            return
    # The copies of one scan in two uploads of the exam: the map goes with the one of its own (revision 12). One
    # candidate alone is no such pair: a map that nothing links to it stays ambiguous.
    own = [a for a in candidates if a.primary.s("visit_part") == group.series.get("visit_part")]
    if len(own) == 1 < len(candidates) and all(copy_in_other_upload(own[0], a) for a in candidates if a is not own[0]):
        group.link_state, group.link_rung, group.parent = "linked", "own_upload", own[0]
        group.candidates = [own[0].id]
        return
    group.link_state, group.candidates = "ambiguous", sorted(a.id for a in candidates)


def series_phases(series_records):
    """Contrast rules 1-3 for every series (5.7): {series_key: (phase, evidence)}."""
    records = [s for s in series_records if not s.get("mixed")]
    # An agent tag on every series of an exam says nothing per series, so there the names decide, as without the tag
    # (rules revision 16); in a visit, each sitting is an exam (rules revision 7: the sessions of one sitting are one).
    exams = {}
    for s in records:
        exams.setdefault(sitting_of(s), []).append(s)
    exam_wide = {sitting: all(s.get("contrast_agent") for s in exam) for sitting, exam in exams.items()}
    phases = {}
    for s in records:
        if s.get("bolus_rel_s") is not None and s.get("acq_rel_s") is not None:
            phases[s["series_key"]] = (bolus_phase(s), "bolus_time")
        elif s.get("bolus_phase"):  # its upload's clock can't be compared with the exam's (command.visit_series)
            phases[s["series_key"]] = (s["bolus_phase"], "bolus_time")
        elif s.get("contrast_agent") and not exam_wide[sitting_of(s)]:
            phases[s["series_key"]] = ("post", "agent_tag")
        elif s.get("desc_phase"):
            phases[s["series_key"]] = (s["desc_phase"], "description")
        elif s.get("contrast_agent"):
            phases[s["series_key"]] = ("unknown", "agent_tag_exam_wide")
    return phases


def acquired_series(s):
    """True for a series acquired on the scanner, which rule 5 can time against (5.7, rules revision 5): no
    secondary image (ImageType value 1 or 2 SECONDARY: screen saves, scanned documents, secondary reformats, whose
    time is not a scan time) and acquisition parameters (an MR acquisition type or a scanning sequence; old Philips
    headers give the sequence without the type)."""
    return "SECONDARY" not in (s.get("image_type") or [])[:2] and bool(s.get("mr_acq") or s.get("scan_seq"))


def usable_numbers(series_records, spread_s=NUMBER_SPREAD_S):
    """{series_key: series number, or None when it cannot order series} for rule 5 (5.7, rules revision 5).

    A number is unusable when it is missing, 0 (a placeholder: real exports give it to many series) or shared with
    a series of the same sitting acquired more than spread_s apart (the numbering restarted). Copies acquired at one
    time keep their number, also in two sessions of one sitting.
    """
    times = {}
    for s in series_records:
        times.setdefault((sitting_of(s), s.get("series_number")), []).append(s.get("acq_rel_s"))
    usable = {}
    for s in series_records:
        number, sitting = s.get("series_number"), sitting_of(s)
        known = [t for t in times[(sitting, number)] if t is not None]
        unusable = number is None or number - sitting * VISIT_NUMBER_GAP == 0 or (
            len(known) > 1 and max(known) - min(known) > spread_s)
        usable[s["series_key"]] = None if unusable else number
    return usable


def post_word(s):
    """True when a series' own description says post: a description phase of post (classify.contrast_words) or the
    vocabulary token C, unless the description says pre (W/O C)."""
    s = s or {}
    return s.get("desc_phase") == "post" or s.get("desc_phase") is None and "C" in (s.get("desc_tokens") or [])


# The warning on a volume whose contrast tags and name disagree (0.33.4).
TAG_NAME_DISAGREE = "contrast_tag_name_disagree"


def tag_name_disagree(s, found):
    """True when the header's contrast tags (an agent, or the time of the bolus) gave a series its phase and its own
    name says the other one: an agent tag on a "T1 W/O CONTRAST". found: series_phases' (phase, evidence). The tags
    decide (5.7), but one of the two is wrong. A tag that decides nothing (on every series of the exam) says nothing
    to disagree with."""
    phase, evidence = found
    return evidence in ("agent_tag", "bolus_time") and phase in ("pre", "post") \
        and s.get("desc_phase") in ("pre", "post") and s["desc_phase"] != phase


def assign_phases(acquisitions, groups, series_records, contrast_unknown):
    """Contrast phase of every acquisition and derived group (5.7, rules 1-7; rule 5 as of rules revision 5)."""
    first = series_phases(series_records)
    for v in (m for item in [*acquisitions, *groups] for m in item.members):
        if v.series and not v.mixed and tag_name_disagree(v.series, first.get(v.series["series_key"], ("", ""))):
            v.warnings.append(TAG_NAME_DISAGREE)
    for acq in acquisitions:
        found = {first[m.series["series_key"]] for m in acq.members
                 if m.series and not m.mixed and m.series["series_key"] in first}
        if any(evidence == "description" for _, evidence in found):
            # A member that only has the tag that every series has doesn't contradict another's name (revision 16).
            found = {(phase, evidence) for phase, evidence in found if phase != "unknown"}
        phases = {p for p, _ in found}
        if len(phases) > 1:
            acq.phase, acq.evidence = "unknown", "members_disagree"
            acq.warnings.append("contrast_members_disagree")
        elif found:
            acq.phase, acq.evidence = sorted(found)[0]
        else:
            reformat = sorted({g.series.get("desc_phase") for g in groups if g.parent is acq and g.kind == "reformat"
                               and g.series and g.series.get("desc_phase")})
            if len(reformat) == 1:
                acq.phase, acq.evidence = reformat[0], "reformat_description"
    # A copy in another upload of the exam is the same scan, though the reformat is in one upload (revision 10).
    known = [acq for acq in acquisitions if acq.phase != "unknown"]
    for acq in acquisitions:
        same = {(a.phase, a.evidence) for a in known if copy_in_other_upload(acq, a)}
        if acq.evidence == "none" and len({phase for phase, _ in same}) == 1:
            acq.phase, acq.evidence = sorted(same)[0]
    # Rule 5 times against the series with post evidence from rules 1-4 (rules revision 5): only those acquired on
    # the scanner, by their time and their usable series number.
    every = [(s.get("acq_rel_s"), s.get("series_number"), s["series_key"], acquired_series(s), post_word(s))
             for s in series_records if not s.get("mixed") and first.get(s["series_key"], ("",))[0] == "post"]
    for a in acquisitions:
        if a.phase == "post" and a.evidence == "reformat_description":
            series = None if a.primary.mixed else a.primary.series
            every.append((a.primary.s("acq_rel_s"), a.primary.s("series_number"), (series or {}).get("series_key"),
                          True, post_word(series)))
    # Any post evidence at all, acquired or not, rules out presuming pre: a scanned contrast form is a reason to doubt.
    any_post = any(t is not None and n is not None for t, n, *_ in every) or any(p == "post" for p, _ in first.values())
    numbers = usable_numbers(series_records)
    posts = [{"t": t, "n": numbers.get(key), "named": named} for t, _, key, acquired, named in every if acquired]
    timed_posts = [(p["t"], p["n"]) for p in posts if p["t"] is not None and p["n"] is not None]
    anchor = min(timed_posts) if timed_posts else None

    def named_exam(own_named):
        """The naming condition: every acquired post series says post in its own description, the scan does not."""
        return bool(posts) and not own_named and all(p["named"] for p in posts)

    def by_timing(t, number, own_named):
        """(phase, evidence) by rule 5, or None."""
        if anchor is not None and t is not None and number is not None:
            if t > anchor[0] and number > anchor[1]:
                return "post", "timing"
            if t < anchor[0] and number < anchor[1]:
                return "pre", "timing"
        # Where the anchor gives nothing, compare with every post series on each measure both have; any
        # contradiction, equal value or series with nothing to compare leaves the phase unknown.
        if not posts:
            return None
        after = False
        for p in posts:
            pairs = [(x, y) for x, y in ((t, p["t"]), (number, p["n"])) if x is not None and y is not None]
            if not pairs:
                return None
            if all(x < y for x, y in pairs):
                continue
            if all(x > y for x, y in pairs):
                after = True
                continue
            return None
        alone = not all(number is not None and p["n"] is not None for p in posts)
        evidence = "time_order" if alone else "timing"
        if after:
            return "post", evidence
        if alone:
            # A pre by time alone could be the first post series without evidence of its own: it must lie well
            # before every post series, in an exam that names its post series (the blind spot, 5.7).
            times = [p["t"] for p in posts if p["t"] is not None]
            if t is None or not times or min(times) - t < TIMING_MIN_GAP_S or not named_exam(own_named):
                return None
        return "pre", evidence

    def fallback(item, t, number, own_named):
        timed = by_timing(t, number, own_named)
        if timed:
            item.phase, item.evidence = timed
        elif not any_post and contrast_unknown == "presume_pre":
            item.phase, item.evidence = "pre", "presumed"
        else:
            item.phase, item.evidence = "unknown", "none"

    for acq in acquisitions:
        if acq.evidence == "none" and acq.phase == "unknown":
            series = None if acq.primary.mixed else acq.primary.series
            fallback(acq, acq.primary.s("acq_rel_s"), numbers.get((series or {}).get("series_key")), post_word(series))
            if acq.phase == "pre" and acq.evidence in ("timing", "time_order") and not named_exam(post_word(series)):
                # Pre by timing in an exam that doesn't name its post series: a list to spot-check (rules revision 5).
                acq.warnings.append("contrast_timing_unconfirmed")
    for group in groups:
        # Each series gets its own phase (5.7), a linked reformat too: its link gives it its parent's role
        # (split_t1), not its parent's phase (R4-F-005).
        if group.series and group.series["series_key"] in first:
            group.phase, group.evidence = first[group.series["series_key"]]
        else:
            fallback(group, (group.series or {}).get("acq_rel_s"),
                     numbers.get((group.series or {}).get("series_key")), post_word(group.series))


def split_t1(acquisitions, groups):
    """T1-family acquisitions with a post phase become T1_POST; linked groups take their parent's role. So does a scan
    that only its label names a T1, when its description says post and nothing settles its phase (its members' tags
    disagree): it goes to review as a T1_POST."""
    def named_post(acq):
        return acq.phase == "unknown" and all(
            m.role_rule == 5 and m.folder == "T1_POST" and m.s("desc_phase") == "post" for m in acq.members)

    for acq in acquisitions:
        if acq.role == "T1" and all(m.t1_family for m in acq.members) and (acq.phase == "post" or named_post(acq)):
            acq.role = "T1_POST"
            for m in acq.members:
                m.role = "T1_POST"
    for group in groups:
        if group.role in ("T1", "T1_POST"):
            role = group.parent.role if group.parent is not None and group.parent.role in ("T1", "T1_POST") else (
                "T1_POST" if group.phase == "post" and all(m.t1_family for m in group.members) else group.role)
            group.role = role
            for m in group.members:
                m.role = role


@dataclass
class Session:
    volumes: list
    acquisitions: list
    groups: list


def analyze(series, volumes, min_tensor_directions=6, contrast_unknown="presume_pre"):
    """Identity of one session's volumes: roles, acquisitions, links and phases (section 5).

    series: {series_key: record}; volumes: list of Volume (series filled in by the caller).
    """
    for v in volumes:
        setup_volume(v, min_tensor_directions)
    acquisitions = build_acquisitions(volumes)
    groups = build_groups(volumes)
    for group in groups:
        link_group(group, acquisitions)
    assign_phases(acquisitions, groups, list(series.values()), contrast_unknown)
    split_t1(acquisitions, groups)
    return Session(volumes=sorted(volumes, key=lambda v: v.relpath), acquisitions=acquisitions, groups=groups)

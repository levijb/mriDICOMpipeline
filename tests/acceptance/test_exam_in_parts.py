"""One exam exported as one ZIP per series, every ZIP with the exam's own StudyInstanceUID (0.33.0).

A made-up visit of 36 series, built from the exam catalog's protocols: scouts, 3D T1 and FLAIR with their reformats,
three diffusion scans with their maps (trace, ADC, eADC, FA), SWI, QSM, angiography, perfusion, scans after contrast,
an orbit slab and a screenshot. It goes through prepare, convert and select twice: as 36 ZIPs and as one ZIP. SOURCE is
the scan each map or reformat was made from, as this module writes it; the exam in one ZIP is the reference for the
rest.
"""

from __future__ import annotations

import copy
import csv
import io
import os
import re
import zipfile

import pytest
from pydicom.uid import SecondaryCaptureImageStorage

from helpers import catalog, dicom_builder, e2e
from helpers.project import TempProject

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

SCANNER = {"Manufacturer": "SIEMENS", "ManufacturerModelName": "Aera", "MagneticFieldStrength": 1.5,
           "SoftwareVersions": ["syngo MR E11"]}
SESSION = {"study_date": "20260725", "study_time": "090000", "patient_id": "MADEUPPATIENT"}
SCREENSHOT, ORBITS = 36, 34
# map or reformat -> the scan it was made from
SOURCE = {3: 2, 4: 2, 6: 5, 10: 9, 11: 9, 12: 9, 14: 13, 15: 13, 16: 13, 19: 18, 20: 18, 23: 21, 24: 21, 26: 25,
          29: 28, 32: 31}
PROJECTION = 29  # select keeps an angiogram's projection as it is, with no link

AXIAL = {"iop": [1, 0, 0, 0, 1, 0], "first_position": [-128.0, -128.0, -60.0]}
CORONAL = {"iop": [1, 0, 0, 0, 0, -1], "first_position": [-128.0, -70.0, 128.0]}
REFORMAT = ["DERIVED", "SECONDARY", "MPR", "CSA MPR", "ND", "NORM"]
AGENT = {"ContrastBolusAgent": "GADOBUTROL"}
TRACE = {"bvals": [0, 1000, 1000, 1000], "bvecs": [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]]}
_D = 0.70710678
DTI = {"bvals": [0] + [1000] * 12,
       "bvecs": [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [_D, _D, 0], [_D, 0, _D], [0, _D, _D], [_D, -_D, 0],
                 [_D, 0, -_D], [0, _D, -_D], [0.57735, 0.57735, 0.57735], [-0.57735, 0.57735, 0.57735],
                 [0.57735, -0.57735, 0.57735]]}


def scan_list(maps_keep_their_time):
    """The visit's 35 image series. A map or reformat names three images of its source, as scanners write them;
    maps_keep_their_time: its AcquisitionTime is its source's, else the time it was computed."""
    protocols, sources = {}, {}
    for name in ("structural", "diffusion", "susceptibility", "kept_roles"):
        raw = catalog._raw(name)
        protocols.update(raw["protocols"])
        sources.update(raw["sources"])
    out = {}

    def scan(n, protocol, time, description=None, image_type=None, tags=None, geometry=None, acquired=None, **fields):
        s = copy.deepcopy(catalog.expand_series({"protocol": protocol, "uid_series": n}, protocols, sources, f"s{n}"))
        s["tags"].update(SCANNER, SeriesNumber=n, SeriesTime=time, AcquisitionTime=acquired or time[:4] + "10")
        if description:
            s["tags"].update(SeriesDescription=description, ProtocolName=description)
        if image_type:
            s["tags"]["ImageType"] = image_type
        s["tags"].update(tags or {})
        s["geometry"].update(geometry or {}, frame=1)
        if n in SOURCE:
            s["references"] = [{"series": SOURCE[n], "instance": i} for i in (1, 2, 3)]
            s["tags"]["AcquisitionTime"] = (out[SOURCE[n]]["tags"]["AcquisitionTime"] if maps_keep_their_time else time)
        s.update(fields)
        out[n] = s

    def diffusion_map(n, time, description, kind):
        one = {"bvals": [1000], "bvecs": [[0, 0, 0]]} if kind == "TRACEW" else None
        scan(n, "SIEMENS_DWI", time, f"{description}_{kind}", ["DERIVED", "PRIMARY", "DIFFUSION", kind, "ND"],
             **({"gradients": one} if one else {}))

    scan(1, "GE_LOCALIZER", "090000", "localizer", ["ORIGINAL", "PRIMARY", "M", "ND", "NORM"])
    scan(2, "AERA_MPRAGE", "090500")
    scan(3, "AERA_MPRAGE", "091100", "t1_mprage_mpr_tra", REFORMAT, geometry=AXIAL)
    scan(4, "AERA_MPRAGE", "091110", "t1_mprage_mpr_cor", REFORMAT, geometry=CORONAL, slices=140)
    scan(5, "AERA_SPACE_FLAIR", "091200")
    scan(6, "AERA_SPACE_FLAIR", "091700", "t2_space_flair_mpr_tra", REFORMAT, geometry=AXIAL)
    scan(7, "AERA_T2_TSE", "091800")
    scan(8, "AERA_T2_TSE", "092000", "t2_tse_cor", slices=34,
         geometry={"iop": [1, 0, 0, 0, 0, -1], "first_position": [-115.0, -60.0, 115.0]})
    scan(9, "SIEMENS_DWI", "092200", "ep2d_diff_3scan_trace_tra", gradients=TRACE)
    diffusion_map(10, "092300", "ep2d_diff_3scan_trace_tra", "TRACEW")
    diffusion_map(11, "092301", "ep2d_diff_3scan_trace_tra", "ADC")
    diffusion_map(12, "092302", "ep2d_diff_3scan_trace_tra", "EADC")
    scan(13, "SIEMENS_DWI_PE", "092600", "ep2d_diff_DTI_12dir_tra", tags={"RepetitionTime": 6000}, gradients=DTI)
    diffusion_map(14, "093000", "ep2d_diff_DTI_12dir_tra", "TRACEW")
    diffusion_map(15, "093001", "ep2d_diff_DTI_12dir_tra", "ADC")
    diffusion_map(16, "093002", "ep2d_diff_DTI_12dir_tra", "FA")
    scan(17, "SIEMENS_B0_REV", "093200", "ep2d_diff_b0_PA")
    scan(18, "SIEMENS_DWI", "093500", "ep2d_diff_3scan_trace_tra_repeat", gradients=TRACE)
    diffusion_map(19, "093600", "ep2d_diff_3scan_trace_tra_repeat", "TRACEW")
    diffusion_map(20, "093601", "ep2d_diff_3scan_trace_tra_repeat", "ADC")
    scan(21, "AERA_SWI", "094000")
    scan(22, "AERA_SWI", "094001", "t2_swi_tra_p2_2mm_Pha", acquired="094010", parts=["phase"])
    scan(23, "AERA_SWI", "094002", "t2_swi_tra_p2_2mm_SWI", ["DERIVED", "PRIMARY", "{part}", "SWI", "ND"])
    scan(24, "AERA_SWI", "094003", "t2_swi_tra_p2_2mm_mIP", ["DERIVED", "PRIMARY", "MNIP", "{part}", "ND"],
         {"SliceThickness": 8.0}, {"step_mm": 4.0}, slices=30)
    scan(25, "AERA_QSM_ME", "094500")
    scan(26, "AERA_QSM_ME", "094900", "qsm_map", ["DERIVED", "PRIMARY", "QSM", "ND"], parts=["mag"], echoes=[12])
    scan(27, "GE_GRE_2D", "095100", "t2_star_gre_tra", ["ORIGINAL", "PRIMARY", "M", "ND"], {"SequenceName": "*fl2d1"})
    scan(28, "GE_TOF", "095500", "TOF_3D_multi-slab", ["ORIGINAL", "PRIMARY", "M", "ND"])
    scan(29, "GE_TOF", "095900", "TOF_3D_multi-slab_MIP_TRA", ["DERIVED", "PRIMARY", "PROJECTION IMAGE", "MIP"],
         geometry={"step_mm": 6.0}, slices=10)
    scan(30, "SIEMENS_DWI", "100200", "ep2d_perf_p2", ["ORIGINAL", "PRIMARY", "M", "ND"], dict(AGENT, EchoTime=30),
         volumes=20)
    scan(31, "AERA_MPRAGE", "100600", "t1_mprage_sag_p2_iso_post", tags=AGENT)
    scan(32, "AERA_MPRAGE", "101200", "t1_mprage_mpr_tra_post", REFORMAT, AGENT, AXIAL)
    scan(33, "ESPREE_T1_SE", "101400", "t1_se_tra_post", tags=dict(AGENT, MRAcquisitionType="2D"))
    scan(ORBITS, "ESPREE_T1_SE", "101800", "t1_se_cor_fs_orbits_post", slices=15,
         tags=dict(AGENT, MRAcquisitionType="2D", SliceThickness=3.0, SpacingBetweenSlices=3.3),
         geometry={"iop": [1, 0, 0, 0, 0, -1], "first_position": [-90.0, -80.0, 90.0], "step_mm": 3.3,
                   "pixel_spacing": [5.6, 5.6]})
    scan(35, "AERA_T2_TSE", "102200", "t2_tse_sag", slices=34,
         geometry={"iop": [0, 1, 0, 0, 0, -1], "first_position": [66.0, -115.0, 115.0]})
    scan(SCREENSHOT, "GE_GRE_2D", "103000", "Screen Save", ["DERIVED", "SECONDARY", "SCREEN SAVE"], slices=1)
    return out


def objects(exam, series):
    """The DICOM objects of one series, as (member name, bytes)."""
    out = []
    for name, ds in dicom_builder.series_instances(exam, SESSION, series):
        if series["uid_series"] == SCREENSHOT:  # one Secondary Capture object, with no position
            ds.SOPClassUID = ds.file_meta.MediaStorageSOPClassUID = SecondaryCaptureImageStorage
            ds.ConversionType = "WSD"
            for keyword in ("ImagePositionPatient", "ImageOrientationPatient", "SliceLocation", "MRAcquisitionType",
                            "ScanningSequence", "SequenceVariant", "RepetitionTime", "EchoTime", "FlipAngle",
                            "FrameOfReferenceUID"):
                if keyword in ds:
                    delattr(ds, keyword)
        data = io.BytesIO()
        ds.save_as(data, enforce_file_format=True)
        out.append((name, data.getvalue()))
    return out


def write_zip(path, members):
    """A portal's ZIP: the objects, a DICOMDIR, a version file and a preview."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        for name, data in members:
            z.writestr(name, data)
        z.writestr("DICOMDIR", b"x" * 400)
        z.writestr("VERSION", b"1")
        z.writestr("preview/0001.jpg", b"preview")


class Visit:
    """The visit after prepare, convert and select, and what select wrote about it."""

    def __init__(self, base, exam, members, converter, in_parts):
        self.project = TempProject(os.path.join(str(base), "project"))
        self.project.write_roster([["S901", "20260725"]])
        folder = os.path.join(self.project.root, "DicomUploads", "Uploads", "batch", "S901")
        if in_parts:
            for n, items in members.items():
                write_zip(os.path.join(folder, f"export_{n:02d}.zip"), items)
        else:
            write_zip(os.path.join(folder, "exam.zip"), [m for items in members.values() for m in items])
        args, env = e2e.converter_args(base, exam, converter)
        self.steps = {"prepare": self.project.run("prepare", "--workers", "2")}
        self.steps["convert"] = self.project.run("convert", "--workers", "2", *args, env=env)
        self.steps["select"] = self.project.run("select", "--publish")
        self.volumes, self.scans = [], {}
        for row in self._csv("selection_volumes.csv"):
            self.volumes.append(row)
            if row["acquisition_id"]:
                self.scans.setdefault(row["acquisition_id"], set()).add(int(row["series_number"]))
        self.roles = self._csv("selection.csv")

    def _csv(self, name):
        with open(os.path.join(self.project.root, "Selected", name), newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def codes(self):
        return {name: result.code for name, result in self.steps.items()}

    def linked(self):
        """{map or reformat: the series of the scan select linked it to}, for those it linked."""
        return {int(r["series_number"]): self.scans[r["link_parent"]] for r in self.volumes
                if int(r["series_number"]) in SOURCE and r["link_parent"]}

    def choices(self):
        """{role: (outcome, series, tier, contrast)} of selection.csv."""
        return {r["role"]: (r["outcome"], r["series_numbers"], r["tier"], r["contrast_phase"]) for r in self.roles}

    def uses(self):
        """{series: {(role, fate, contrast)}} of selection_volumes.csv."""
        out = {}
        for r in self.volumes:
            out.setdefault(int(r["series_number"]), set()).add((r["role"], r["fate"], r["contrast_phase"]))
        return out

    def partial(self):
        """The series that convert set aside for covering part of the brain."""
        return {int(r["series_number"]) for r in self.volumes if "/partial_coverage/" in r["source"]}


def run(base, converter, maps_keep_their_time=True, only=None):
    """(the visit from one ZIP per series, the visit from one ZIP)"""
    exam = {"uid_exam": 950 if maps_keep_their_time else 951, "id": "EXAM-IN-PARTS", "sessions": []}
    scans = scan_list(maps_keep_their_time)
    members = {n: objects(exam, s) for n, s in scans.items() if only is None or n in only}
    return tuple(Visit(os.path.join(str(base), name), exam, members, converter, name == "parts")
                 for name in ("parts", "whole"))


@pytest.fixture(scope="module")
def visits(tmp_path_factory):
    if not os.environ.get("MRI_PIPELINE_DCM2NIIX"):
        pytest.skip("set MRI_PIPELINE_DCM2NIIX")
    return run(tmp_path_factory.mktemp("exam"), "real")


@pytest.mark.real_converter
def test_every_zip_of_the_exam_is_prepared_and_converted(visits):
    parts, whole = visits
    assert parts.codes() == whole.codes() == {"prepare": 0, "convert": 0, "select": 0}, parts.steps["select"].stdout
    status = {r["session"]: r for r in parts.project.session_status()}
    assert set(status) == {"20260725"} | {f"20260725_{n}" for n in range(2, 37)}
    assert {(r["prepare_status"], r["conversion_status"]) for r in status.values()} == {("ready", "converted")}
    aside = [f for _dir, _folders, files in os.walk(os.path.join(parts.project.root, "DicomUploads"))
             for f in files if f.endswith(".zip") and not re.fullmatch(r"S901_20260725(_\d+)?\.zip", f)]
    assert aside == []


@pytest.mark.real_converter
def test_every_map_is_matched_to_the_scan_it_was_made_from(visits):
    for visit in visits:
        linked = visit.linked()
        assert set(linked) == set(SOURCE) - {PROJECTION}
        assert {n: s for n, s in linked.items() if SOURCE[n] not in s} == {}


@pytest.mark.real_converter
def test_the_choices_are_those_of_the_exam_in_one_zip(visits):
    parts, whole = visits
    assert parts.choices() == whole.choices()
    assert parts.uses() == whole.uses()


@pytest.mark.real_converter
def test_only_the_orbit_scan_is_short_of_the_brain(visits):
    for visit in visits:
        assert visit.partial() == {ORBITS}


def test_a_map_with_a_time_of_its_own_is_never_matched_to_another_scan(tmp_path):
    """The one thing that then tells the source is the map's reference to its images, which select follows within one
    ZIP: from one ZIP per series such a map waits for review, and is not guessed."""
    diffusion = set(range(9, 21))
    parts, whole = run(tmp_path, "fake", maps_keep_their_time=False, only=diffusion | {2, 5, 7})
    assert parts.codes()["prepare"] == parts.codes()["convert"] == 0
    maps = {n: s for n, s in SOURCE.items() if n in diffusion}
    assert {n: s for n, s in whole.linked().items() if maps[n] in s}.keys() == maps.keys()
    wrong = {n: s for n, s in parts.linked().items() if maps[n] not in s}
    assert wrong == {}
    assert parts.choices()["ADC"][0] == "review_required" and whole.choices()["ADC"][0] == "selected"

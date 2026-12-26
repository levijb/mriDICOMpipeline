"""TG-PRV: privacy and security (plan section 5, TG-PRV; R-PRV-1 to R-PRV-6).

The sentinel exam (HC-10, every identifying field set to an R4SENT_ value, plan 3.2) is uploaded
unnamed below Uploads/R4SENT_FOLDER_b1/S210/R4SENT_ZIP_x.zip, then processed by prepare and convert,
followed by `select --publish` and then `select --bids --publish`, with the tier 2 converter and (real_converter) the real
dcm2niix. Expected values: guide "Privacy" and plan 3.2's exceptions (P); the scan itself is the
testing agent's (C).
"""

from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path
import re
import zipfile

import pytest

from helpers import catalog, e2e, listing, sentinels
from helpers.project import TempProject

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")
UPLOAD = "Uploads/R4SENT_FOLDER_b1/S210/R4SENT_ZIP_x.zip"
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
GUIDE = os.path.join(REPO, "docs", "guide.md")


def _sentinel_exam():
    exam = json.loads(json.dumps(next(e for e in catalog.load_file("hard_cases")["exams"] if e["id"] == "HC-10-SENTINELS")))
    session = exam["sessions"][0]
    session.pop("zip_name", None)
    session["upload_path"] = UPLOAD
    return exam


def run_sentinel_project(base, converter):
    exam = _sentinel_exam()
    project = TempProject(os.path.join(str(base), "project"))
    project.place_exam(exam)
    steps = {"prepare": project.run("prepare").code}
    args, env = e2e.converter_args(base, exam, converter)
    steps["convert"] = project.run("convert", *args, env=env).code
    selected, bids_root = os.path.join(str(base), "Selected"), os.path.join(str(base), "BIDS")
    steps["select"] = project.run("select", "--output-root", selected, "--publish", "--extras").code
    steps["bids"] = project.run("select", "--output-root", bids_root, "--bids", "--publish").code
    # summarize --output-root (0.12.0; cohort in 0.9.0-0.11.0) with criteria and every path option absolute: none may
    # reach its files (criteria.json records only that they were given).
    result = project.run("summarize", "--output-root", selected, "--report-root", os.path.join(project.root, "Reports"),
                         "--min-sessions", "1")
    steps["selected"], steps["selected_out"] = result.code, result.stdout
    # summarize (0.10.0), with every root option absolute; its folder goes to the default Reports/summary/.
    result = project.run("summarize", "--report-root", os.path.join(project.root, "Reports"),
                         "--dicom-root", os.path.join(project.root, "DicomExtracted"),
                         "--nifti-root", os.path.join(project.root, "Niftis"))
    steps["summarize"], steps["summarize_out"] = result.code, result.stdout
    return project, selected, bids_root, steps


@pytest.fixture(scope="module", params=["fake", pytest.param("real", marks=pytest.mark.real_converter)])
def sentinel_run(request, tmp_path_factory):
    if request.param == "real" and not os.environ.get("MRI_PIPELINE_DCM2NIIX"):
        pytest.skip("set MRI_PIPELINE_DCM2NIIX")
    base = tmp_path_factory.mktemp("prv-" + request.param)
    return run_sentinel_project(base, request.param)


def _new_feature_files(project, selected, bids_root):
    """Published conversions, selected outputs and report trees, including summaries and caches."""
    out = {}
    for root, tag in ((selected, "Selected"), (bids_root, "BIDS"),
                      (os.path.join(project.root, "Niftis"), "Niftis"),
                      (os.path.join(project.root, "Reports"), "Reports")):
        for dirpath, _d, files in os.walk(root):
            for f in files:
                path = os.path.join(dirpath, f)
                out[f"{tag}/" + os.path.relpath(path, root).replace(os.sep, "/")] = path
    return out


def test_r4_prv_01_no_sentinel_in_new_outputs(sentinel_run):
    project, selected, bids_root, steps = sentinel_run
    assert steps["prepare"] == 0 and steps["convert"] == 0, steps
    assert steps["summarize"] == 0, steps["summarize_out"][-2000:]
    files = _new_feature_files(project, selected, bids_root)
    assert any(k.startswith("Selected/") for k in files) and any(k.startswith("BIDS/") for k in files)
    assert any(k.startswith("Reports/summary/") for k in files)
    hits = {}
    for rel, path in files.items():
        found = sentinels.forbidden_output_values(rel, path)
        if found:
            hits[rel] = found
    e2e.record("sentinel_scan", {"test": "R4-PRV-01", "files": len(files), "hits": hits})
    assert not hits, hits
    csv_paths = [k for k in files if k.startswith("Niftis/Subjects/") and k.endswith("/sessions_scan_info.csv")]
    assert csv_paths
    for path in ("Niftis/sessions_scan_info.csv", *csv_paths):
        assert sentinels.scan_file(files[path], sentinels.DESCRIPTION_CHANNELS)


def test_description_sentinels_are_forbidden_outside_their_published_fields(tmp_path):
    values = {json_key: marker for marker, (json_key, _) in sentinels.DESCRIPTION_CHANNELS.items()}
    for rel in ("Reports/latest_convert.log", "Reports/.state/index.json", "Reports/issues.csv",
                "Reports/.selection_cache/S001/date.json", "Reports/.set_aside_record.json",
                "Reports/summary/run/summary.txt", "Reports/summary/run/tables/counts.csv",
                "Reports/summary/run/plots/deidentified/panel.svg", "Reports/summary/run/data/scans.csv",
                "Reports/review/run/rows/R001.html", "Selected/selection.csv", "Selected/selection_volumes.csv",
                "BIDS/selection_run.json", "Export/sub-label/ses-01/anat/image.json",
                "Niftis/.pending/S001/date/attempt/T1/scan.json"):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(values), encoding="utf-8")
        assert set(sentinels.forbidden_output_values(rel, path)) == set(values.values()), rel

    for rel in ("Niftis/Subjects/S001/date/T1/scan.json", "Niftis/Subjects/S001/date/partial_coverage/T1/scan.json",
                "Selected/Subjects/S001/date/T1/scan.json",
                "Selected/Subjects/S001/date/OTHER/T1/scan.json",
                "BIDS/sub-S001/ses-date/anat/scan.json"):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.with_suffix(".nii.gz").touch()
        path.write_text(json.dumps(values), encoding="utf-8")
        assert not sentinels.forbidden_output_values(rel, path)
        wrong_field = {"WrongField": values["StudyDescription"], "PatientID": "R4SENT_PatientID"}
        path.write_text(json.dumps(dict(values, **wrong_field)), encoding="utf-8")
        assert sentinels.forbidden_output_values(rel, path) == ["R4SENT_PatientID", values["StudyDescription"]]

    for rel in ("Niftis/sessions_scan_info.csv", "Niftis/Subjects/S001/sessions_scan_info.csv"):
        path = tmp_path / rel
        cell_values = {column: marker for marker, (_, column) in sentinels.DESCRIPTION_CHANNELS.items()}
        with path.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=[*cell_values, "file"])
            writer.writeheader()
            writer.writerow(cell_values)
            f.flush()
            assert not sentinels.forbidden_output_values(rel, path)
            writer.writerow(dict(cell_values, file=values["ProtocolName"]))
        assert sentinels.forbidden_output_values(rel, path) == [values["ProtocolName"]]

    # 0.28.0: summarize's data/protocol_names.csv holds a scan's raw name (its SeriesDescription, else its
    # ProtocolName) in raw_name, on the master data and a select folder; no other field, column or file may.
    series, protocol, study = (next(hit for hit, (field, _) in sentinels.DESCRIPTION_CHANNELS.items() if field == name)
                               for name in ("SeriesDescription", "ProtocolName", "StudyDescription"))
    header = "modality,raw_name,cleaned_name,acquisitions,sessions,subjects\n"
    for rel in ("Reports/summary/run/data/protocol_names.csv", "Selected/summary/run/data/protocol_names.csv",
                "BIDS/summary/run/data/protocol_names.csv"):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(header + f"T2,{series},x,1,1,1\nT2,{protocol},x,1,1,1\n", encoding="utf-8")
        assert not sentinels.forbidden_output_values(rel, path), rel
        path.write_text(header + f"T2,x,{series},1,1,1\nT2,{study},x,1,1,1\n", encoding="utf-8")
        assert sentinels.forbidden_output_values(rel, path) == sorted([series, study]), rel
    for rel in ("Reports/summary/run/tables/protocol_names_t2.csv", "Reports/summary/run/data/scans.csv",
                "Reports/summary/run/protocol_names.csv"):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(header + f"T2,{series},x,1,1,1\n", encoding="utf-8")
        assert sentinels.forbidden_output_values(rel, path) == [series], rel
    # data/protocol_names.txt (0.28.0), the same as a text table: a raw name on a raw name's line only (six spaces in
    # after its counts); never as a final or cleaned name (two and four spaces in), nor anywhere for another field.
    head = "T2: 2 raw names, 1 cleaned, 1 final; 2 acquisitions, 2 sessions, 2 subjects\n" \
        "  acquisitions  sessions  subjects  final name\n"

    def table_text(final, cleaned, raws):
        counts = " " * 13 + "2" + " " * 9 + "2" + " " * 9 + "2"
        return head + f"{counts}  {final}\n{counts}    {cleaned}\n" + \
            "".join(f"             1         1         1      {raw}\n" for raw in raws)

    for rel in ("Reports/summary/run/data/protocol_names.txt", "Selected/summary/run/data/protocol_names.txt",
                "BIDS/summary/run/data/protocol_names.txt"):
        path = tmp_path / rel
        path.write_text(table_text("x", "x", [series, protocol]), encoding="utf-8")
        assert not sentinels.forbidden_output_values(rel, path), rel
        for text in (table_text(series, "x", ["x"]), table_text("x", series, ["x"]), head + f"{series}\n",
                     table_text("x", "x", [series, study])):
            path.write_text(text, encoding="utf-8")
            assert sentinels.forbidden_output_values(rel, path), (rel, text)
    rel = "Reports/summary/run/tables/protocol_names.txt"
    path = tmp_path / rel
    path.write_text(table_text("x", "x", [series]), encoding="utf-8")
    assert sentinels.forbidden_output_values(rel, path) == [series]


def test_description_sentinels_in_converter_diagnostics_only(tmp_path):
    values = " ".join(sentinels.DESCRIPTION_CHANNELS)
    rel = "Reports/latest_convert.log"
    path = tmp_path / rel
    path.parent.mkdir()
    diagnostic = f"20260725 12:00:00 INFO dcm2niix: {values}\n"
    path.write_text(diagnostic, encoding="utf-8")
    assert not sentinels.forbidden_output_values(rel, path)
    assert set(sentinels.forbidden_output_values("Reports/pipeline.log", path)) == set(sentinels.DESCRIPTION_CHANNELS)
    path.write_text(diagnostic + f"20260725 12:00:01 INFO Converted {values}\n", encoding="utf-8")
    assert set(sentinels.forbidden_output_values(rel, path)) == set(sentinels.DESCRIPTION_CHANNELS)
    path.write_text(diagnostic + "20260725 12:00:02 INFO dcm2niix: R4SENT_PatientID\n", encoding="utf-8")
    assert sentinels.forbidden_output_values(rel, path) == ["R4SENT_PatientID"]
    uid = sentinels.UID_ROOT + "3.1.1"
    output = f"20260725 12:00:00 INFO dcm2niix: Convert 1 DICOM as raw/series_{uid}_2_0 (1x1x1x1)\n"
    path.write_text(output, encoding="utf-8")
    assert not sentinels.forbidden_output_values(rel, path)
    assert sentinels.forbidden_output_values("Reports/pipeline.log", path) == [sentinels.UID_ROOT]
    path.write_text(output + f"20260725 12:00:01 INFO dcm2niix: Unexpected UID {uid}\n", encoding="utf-8")
    assert sentinels.forbidden_output_values(rel, path) == [sentinels.UID_ROOT]


def test_a_partial_scan_keeps_its_description_in_its_own_fields(tmp_path):
    """0.29.0: the sentinel exam with an orbit stack (18 coronal slices of 3 mm, its description the sentinel and then
    COR T1 FS ORBITS). convert files it in partial_coverage/T1/; its sidecar's coverage block, the scan CSVs' coverage
    columns and the convert log hold no description sentinel, while its own fields and columns keep them."""
    exam = _sentinel_exam()
    orbit = json.loads(json.dumps(exam["sessions"][0]["series"][0]))
    orbit.update(uid_series=4, slices=18, sentinel_description_suffix=" COR T1 FS ORBITS",
                 geometry={"iop": [1, 0, 0, 0, 0, -1], "first_position": [-77.5, -98.5, 77.5], "step_mm": 3.0,
                           "pixel_spacing": [5.0, 5.0], "rows": 32, "cols": 32})
    orbit["tags"].update(SeriesNumber=4, SeriesTime="102000", AcquisitionTime="102010", SliceThickness=3.0,
                         SpacingBetweenSlices=3.0)
    exam["sessions"][0]["series"].append(orbit)
    project = TempProject(os.path.join(str(tmp_path), "project"))
    project.place_exam(exam)
    assert project.run("prepare").code == 0
    args, env = e2e.converter_args(tmp_path, exam, "fake")
    assert project.run("convert", *args, env=env).code == 0
    files = {}
    for tag in ("Niftis", "Reports"):
        for dirpath, _d, names in os.walk(os.path.join(project.root, tag)):
            for name in names:
                path = os.path.join(dirpath, name)
                files[f"{tag}/" + os.path.relpath(path, os.path.join(project.root, tag)).replace(os.sep, "/")] = path
    [partial] = [rel for rel in files if "/partial_coverage/T1/" in rel and rel.endswith(".json")]
    assert sentinels.SCAN_SIDECAR.fullmatch(partial)
    sidecar = json.load(open(files[partial], encoding="utf-8"))
    assert sidecar["coverage"]["partial"] is True and "orbit_name" in sidecar["coverage"]["clues"]
    assert any(hit in sidecar["SeriesDescription"] for hit in sentinels.DESCRIPTION_CHANNELS)
    hits = {rel: found for rel, path in files.items() if (found := sentinels.forbidden_output_values(rel, path))}
    assert not hits, hits
    for rel in ("Niftis/sessions_scan_info.csv", "Niftis/Subjects/S210/sessions_scan_info.csv"):
        with open(files[rel], newline="", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        assert any(row["partial_coverage"] for row in rows)
        cells = " ".join(row[c] for row in rows for c in ("coverage_mm", "slice_plane", "fov_mm", "t1_fraction",
                                                          "partial_coverage", "coverage_clues"))
        assert "R4SENT" not in cells and any("R4SENT" in row["series_description"] for row in rows)


def test_review_sentinels_are_allowed_only_in_private_page_names(tmp_path):
    rel = "Reports/review/run/rows/R001.html"
    path = tmp_path / rel
    path.parent.mkdir(parents=True)
    names = " ".join(sorted(sentinels.REVIEW_SENTINELS)).replace("_", "_&#8203;")
    name_cell = f'<span class="series-description">{names}</span>'
    path.write_text(name_cell, encoding="utf-8")
    assert not sentinels.forbidden_output_values(rel, path)
    assert set(sentinels.forbidden_output_values("Reports/review/run/index.html", path)) == sentinels.REVIEW_SENTINELS
    path.write_text(name_cell + f"<p>{names}</p>", encoding="utf-8")
    assert set(sentinels.forbidden_output_values(rel, path)) == sentinels.REVIEW_SENTINELS
    study = next(hit for hit, (field, _) in sentinels.DESCRIPTION_CHANNELS.items() if field == "StudyDescription")
    path.write_text(name_cell + f'<span class="series-description">{study}</span>', encoding="utf-8")
    assert sentinels.forbidden_output_values(rel, path) == [study]


def test_a_select_folders_summary_holds_no_identifier_and_no_file_a_path(sentinel_run):
    """The summary of a select folder (summarize --output-root, the cohort command until 0.11.0), on stdout and in
    summary.txt, holds counts only: none of the subject IDs or visit dates in selection.csv, and neither the project
    nor the base folder. No file in its folder, data/ included, and not selection_run.json, holds the base folder's
    path in any spelling."""
    project, selected, _bids_root, steps = sentinel_run
    assert steps["selected"] == 0, steps["selected_out"][-2000:]
    with open(os.path.join(selected, "selection.csv"), newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert rows
    needles = set()
    for r in rows:
        needles |= {r["subject_id"], r["session"], f"{r['session'][:4]}-{r['session'][4:6]}-{r['session'][6:]}"}
        needles |= {s for s in r["sessions"].split(";") if s}
    base = os.path.dirname(project.root)
    paths = set()
    for root in (project.root, base):
        paths |= {root, root.replace(os.sep, "/"), root.replace("\\", "\\\\")}
    folders = os.listdir(os.path.join(selected, "summary"))
    assert len(folders) == 1, folders
    folder = os.path.join(selected, "summary", folders[0])
    with open(os.path.join(folder, "summary.txt"), encoding="utf-8") as f:
        summary = f.read()
    for text in (steps["selected_out"], summary):
        found = sorted(n for n in needles | paths if n in text)
        assert not found, found
    # Every file of the folder, its plots, tables and data/ too, and selection_run.json.
    files = [os.path.join(d, name) for d, _dirs, names in os.walk(folder) for name in names]
    for path in files + [os.path.join(selected, "selection_run.json")]:
        with open(path, "rb") as f:
            data = f.read()
        assert not [p for p in paths if p.encode("utf-8") in data], os.path.basename(path)


def _identifiers(selected, project):
    """The sentinel project's subject IDs and visit dates (YYYYMMDD and YYYY-MM-DD), and the project and base folder
    in each spelling."""
    with open(os.path.join(selected, "selection.csv"), newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert rows
    needles = set()
    for r in rows:
        needles |= {r["subject_id"], r["session"], f"{r['session'][:4]}-{r['session'][4:6]}-{r['session'][6:]}"}
        needles |= {s for s in r["sessions"].split(";") if s}
    for root in (project.root, os.path.dirname(project.root)):
        needles |= {root, root.replace(os.sep, "/"), root.replace("\\", "\\\\")}
    return needles


def _searchable(path):
    """A file's bytes, but a PNG's compressed pixels (IDAT), where a short ID can occur by chance; the figures' text is
    checked before they are saved."""
    with open(path, "rb") as f:
        data = f.read()
    if not path.lower().endswith(".png"):
        return data
    kept, pos = [], 8
    while pos < len(data):
        length = int.from_bytes(data[pos:pos + 4], "big")
        if data[pos + 4:pos + 8] != b"IDAT":
            kept.append(data[pos + 4:pos + 8 + length])
        pos += 12 + length
    return b"".join(kept)


def test_plots_and_tables_hold_no_identifier(sentinel_run, monkeypatch, capsys):
    """summarize, on the master data and (0.12.0) on a select folder with criteria, run again in this process with
    every root option absolute: the text of every artist of every figure saved but plots/'s timelines, collected
    before it is saved (titles, tick labels, legends, annotations), every file of plots/deidentified/, and every
    table, summary.txt, criteria.json and the console text hold no subject ID, no visit date and no path. The IDs and
    dates are in data/ (0.10.1), which holds CSV files (0.17.0; and protocol_names.txt, 0.28.0) and no path of the
    project, and in plots/'s timelines, labelled with the subject IDs on calendar years (0.17.0; a copy in data/ from
    0.12.1 to 0.16.1), which show no path."""
    pytest.importorskip("matplotlib")
    from matplotlib.text import Text
    from mri_dicom_pipeline import runner
    from mri_dicom_pipeline.plots import style
    project, selected, _bids_root, steps = sentinel_run
    texts, id_texts = [], []
    png, pdf = style.save_png, style.save_pdf

    def collect(fig, path):
        fig.canvas.draw()
        where, name = os.path.basename(os.path.dirname(str(path))), os.path.basename(str(path))
        found = id_texts if where == "plots" and name.startswith("timelines") else texts
        found.extend(t.get_text() for t in fig.findobj(Text))

    monkeypatch.setattr(style, "save_png", lambda fig, path: (collect(fig, path), png(fig, path)))
    monkeypatch.setattr(style, "save_pdf", lambda figures, path: ([collect(f, path) for f in figures],
                                                                  pdf(figures, path)))
    reports = os.path.join(project.root, "Reports")
    summaries, selected_summaries = os.path.join(os.path.dirname(project.root), "summaries"), \
        os.path.join(selected, "summary")
    capsys.readouterr()
    assert runner.main("summarize", ["--project-root", project.root, "--report-root", reports,
                                     "--dicom-root", os.path.join(project.root, "DicomExtracted"),
                                     "--nifti-root", os.path.join(project.root, "Niftis"),
                                     "--summary-root", summaries, "--modalities", "all"]) == 0
    before = set(os.listdir(selected_summaries))
    assert runner.main("summarize", ["--project-root", project.root, "--output-root", selected, "--report-root",
                                     reports, "--require", "T1", "--min-sessions", "1"]) == 0
    out = capsys.readouterr().out
    assert len(texts) > 100, len(texts)  # every plot drew
    summary = os.path.join(summaries, os.listdir(summaries)[0])
    selected_folders = [os.path.join(selected_summaries, name) for name in set(os.listdir(selected_summaries)) - before]
    assert len(selected_folders) == 1
    # Where IDs are allowed: data/ (0.10.1), on both data sets.
    data = os.path.join(summary, "data")
    files = [os.path.join(d, f) for folder in [summary] + selected_folders for d, _dirs, names in os.walk(folder)
             for f in names if f.endswith((".csv", ".txt", ".json")) and os.path.basename(d) != "data"]
    assert any(f.endswith(os.path.join("tables", "funnel.csv")) for f in files)
    assert any(f.endswith(os.path.join("tables", "chain_quality.csv")) for f in files)
    assert any(f.endswith(os.path.join("tables", "scan_sets.csv")) for f in files)
    corpus = {"console": out, "figures": "\n".join(texts)}
    for path in files:
        with open(path, encoding="utf-8") as f:
            corpus[os.path.relpath(path, os.path.dirname(project.root))] = f.read()
    shared = [os.path.join(folder, "plots", "deidentified") for folder in [summary] + selected_folders]
    for folder in shared:  # 0.17.0: the copy to share, every file of it
        assert len(os.listdir(folder)) > 10, folder
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            corpus[os.path.relpath(path, os.path.dirname(project.root))] = _searchable(path).decode("utf-8", "replace")
    needles = _identifiers(selected, project)
    hits = {name: sorted(n for n in needles if n in text) for name, text in corpus.items()}
    assert not {name: found for name, found in hits.items() if found}
    # data/ holds the subject IDs and visit dates, as the guide says, and no path of the project: its CSV files
    # (0.17.0) and protocol_names.txt (0.28.0) only, as criteria.json lists. plots/ holds the timelines labelled with
    # the subject IDs (0.17.0; data/ from 0.12.1 to 0.16.1): the subject timelines, the seven-modality timeline
    # (0.15.0) and each scan set's timeline drawn (0.13.0), and plots/deidentified/ the same names labelled "row N".
    listed = sorted(os.listdir(data))
    with open(os.path.join(summary, "criteria.json"), encoding="utf-8") as f:
        assert listed == sorted(name.split("/", 1)[1] for name in json.load(f)["data"]["files"])
    # shared_sittings.csv (0.21.0): the pairs of sessions under two subjects with one sitting key; listed_sessions.csv
    # (0.26.0): the reference CSV's sessions and their status, with subject IDs and dates; protocol_names.csv and .txt
    # (0.28.0): the scanner's protocol names, raw, cleaned and final (test_protocol_names_reach_only_data_and_plots);
    # protocol_odd_scans.csv and protocol_settings.csv (0.30.0): the scans with an odd setting, by subject ID, date and
    # path, and every scan type's values.
    # flagged_scans.csv and image_measures.csv (0.31.0): the image check's sheet and numbers, with subject IDs, dates
    # and NIfTI paths.
    assert listed == ["flagged_scans.csv", "image_measures.csv", "listed_sessions.csv", "pipeline_uploads.csv",
                      "protocol_names.csv", "protocol_names.txt", "protocol_odd_scans.csv", "protocol_settings.csv",
                      "scans.csv", "sessions.csv", "shared_sittings.csv", "subjects.csv"]
    figures = [n for n in os.listdir(os.path.join(summary, "plots")) if n.startswith("timelines")]
    assert {"timelines.pdf", "timelines_p1.png", "timelines_modalities.pdf", "timelines_modalities_p1.png"} <= \
        set(figures)
    assert all(re.fullmatch(r"timelines(_modalities|_problems|_not_processed|"
                            r"_t1(_flair(_t2|_swi|_dwi|_qsm|_t1post)?)?)?(\.pdf|_p1\.png)", n) for n in figures)
    assert set(figures) <= set(os.listdir(shared[0]))
    held = ""
    for name in sorted(os.listdir(data)):
        if name.endswith((".csv", ".txt")):
            with open(os.path.join(data, name), encoding="utf-8") as f:
                held += f.read()
    with open(os.path.join(selected, "selection.csv"), newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    ids = {r["subject_id"] for r in rows} | {f"{r['session'][:4]}-{r['session'][4:6]}-{r['session'][6:]}" for r in rows}
    assert ids and not [n for n in ids if n not in held]
    # The timelines labelled by subject ID (plots/'s since 0.17.0, data/'s from 0.12.1), on both data sets, show the
    # subject IDs and no path.
    assert {r["subject_id"] for r in rows} <= set(id_texts)
    assert not [n for n in needles if (os.sep in n or "/" in n) and any(n in t for t in id_texts)]
    roots = {n for n in needles if os.sep in n or "/" in n}
    assert roots and not [n for n in roots if n in held]


def test_protocol_names_reach_only_data_and_plots(sentinel_run, monkeypatch, capsys):
    """0.28.0: the sentinel exam's SeriesDescription (R4SENT_SeriesDescription, on every scan) is each scan's protocol
    name. summarize, on the master data and on the select folder, run again in this process: data/protocol_names.csv
    holds it raw, cleaned and final (r4sent seriesdescription: no synonym), data/protocol_names.txt the same on a raw
    name's line, and plots/'s protocol_names figures draw the final name. Nothing else holds the sentinel token in any
    letter case: not the console or summary.txt (their Protocol names block counts the names only), criteria.json,
    tables/, any file of plots/deidentified/ or plots/ (a PNG's text chunks), nor the text of any other figure. The
    exam has one subject, so the copy to share folds the name into "other (rare names)"."""
    pytest.importorskip("matplotlib")
    from matplotlib.text import Text
    from mri_dicom_pipeline import runner
    from mri_dicom_pipeline.plots import style
    project, selected, _bids_root, _steps = sentinel_run
    series = next(hit for hit, (field, _) in sentinels.DESCRIPTION_CHANNELS.items() if field == "SeriesDescription")
    token = series.split("_")[0].lower()  # r4sent
    cleaned = series.replace("_", " ").lower()
    saved = []
    png, pdf = style.save_png, style.save_pdf

    def collect(fig, target):
        fig.canvas.draw()
        saved.append((os.path.basename(os.path.dirname(str(target))), os.path.basename(str(target)),
                      [t.get_text() for t in fig.findobj(Text)]))

    monkeypatch.setattr(style, "save_png", lambda fig, target: (collect(fig, target), png(fig, target)))
    monkeypatch.setattr(style, "save_pdf", lambda figures, target: ([collect(f, target) for f in figures],
                                                                    pdf(figures, target)))
    base = os.path.dirname(project.root)
    summaries = os.path.join(base, "names_summaries")
    selected_summaries = os.path.join(selected, "summary")
    before = set(os.listdir(selected_summaries))
    capsys.readouterr()
    assert runner.main("summarize", ["--project-root", project.root, "--summary-root", summaries]) == 0
    assert runner.main("summarize", ["--project-root", project.root, "--output-root", selected]) == 0
    captured = capsys.readouterr()
    folders = [os.path.join(summaries, os.listdir(summaries)[0])] + [
        os.path.join(selected_summaries, name) for name in set(os.listdir(selected_summaries)) - before]
    assert len(folders) == 2
    for folder in folders:
        with open(os.path.join(folder, "data", "protocol_names.csv"), newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        assert "T2" in [r["modality"] for r in rows], folder
        assert {(r["raw_name"], r["cleaned_name"], r["final_name"]) for r in rows} == {(series, cleaned, cleaned)}
        with open(os.path.join(folder, "data", "protocol_names.txt"), encoding="utf-8") as f:
            lines = f.read().split("\n")
        assert [line for line in lines if series in line] and \
            all(sentinels.RAW_NAME_LINE.fullmatch(line) for line in lines if series in line), folder
        with open(os.path.join(folder, "summary.txt"), encoding="utf-8") as f:
            assert "\nProtocol names, distinct per modality (each raw -> cleaned -> final in " \
                   "data/protocol_names.txt)\n  " in f.read()
        for modality in {r["modality"].lower() for r in rows}:
            assert os.path.isfile(os.path.join(folder, "plots", f"protocol_names_{modality}.png"))
            with open(os.path.join(folder, "tables", f"protocol_names_{modality}.csv"), newline="",
                      encoding="utf-8") as f:
                assert [r["name"] for r in csv.DictReader(f) if r["panel"] == "names"] == ["other (rare names)"]
    private = [t for where, name, texts in saved if where == "plots" and name.startswith("protocol_names")
               for t in texts]
    assert cleaned in private
    corpus = {"console": captured.out + captured.err,
              "figures": "\n".join(t for where, name, texts in saved
                                   if where != "plots" or not name.startswith("protocol_names") for t in texts)}
    for folder in folders:
        for dirpath, _dirs, names in os.walk(folder):
            if os.path.basename(dirpath) == "data":
                continue
            for name in names:
                path = os.path.join(dirpath, name)
                corpus[os.path.relpath(path, base)] = _searchable(path).decode("utf-8", "replace")
    assert len(corpus) > 40
    assert not [name for name, text in corpus.items() if token in text.lower()]


def test_measure_values_ids_dates_and_file_name_stay_in_data(sentinel_run, monkeypatch, capsys):
    """summarize --measure (0.11.0) on the sentinel project. A file named with sentinel tokens, in a sentinel-named
    folder, has one row per visit of the project: the subject's ID, the day ten days later, and an R4SENT_ value of
    its own. Outside data/, nothing holds a value, the file's name or its path; nor an ID or a date (either spelling)
    but plots/'s timelines: the console, the text of every other figure, summary.txt, criteria.json and tables/. The
    measure timeline is in plots/ only (0.17.0; data/ until 0.16.1), beside the timelines labelled by subject ID,
    never in plots/deidentified/, and shows no value; data/ holds neither the file's name nor its path, and the
    timeline's PDF has no creation date."""
    pytest.importorskip("matplotlib")
    from datetime import date, timedelta
    from matplotlib.text import Text
    from mri_dicom_pipeline import runner
    from mri_dicom_pipeline.plots import style
    project, selected, _bids_root, _steps = sentinel_run
    with open(os.path.join(selected, "selection.csv"), newline="", encoding="utf-8") as f:
        visits = sorted({(r["subject_id"], r["session"][:8]) for r in csv.DictReader(f)})
    assert visits
    base = os.path.dirname(project.root)
    folder = os.path.join(base, "R4SENT_MEASURE_FOLDER")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "R4SENT_MEASURE_FILE.csv")
    values, tested, lines = [], set(), ["subject_id,date,score"]
    for k, (subject, day) in enumerate(visits):
        when = date(int(day[:4]), int(day[4:6]), int(day[6:])) + timedelta(days=10)
        values.append(f"R4SENT_VALUE_{k:02d}")
        tested |= {when.isoformat(), when.strftime("%Y%m%d")}
        lines.append(f"{subject},{when.isoformat()},{values[-1]}")
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write("\n".join(lines) + "\n")
    saved = []
    png, pdf = style.save_png, style.save_pdf

    def collect(fig, target):
        fig.canvas.draw()
        saved.append((os.path.dirname(str(target)), os.path.basename(str(target)),
                      [t.get_text() for t in fig.findobj(Text)]))

    monkeypatch.setattr(style, "save_png", lambda fig, target: (collect(fig, target), png(fig, target)))
    monkeypatch.setattr(style, "save_pdf", lambda figures, target: ([collect(f, target) for f in figures],
                                                                    pdf(figures, target)))
    summaries = os.path.join(base, "measure_summaries")
    capsys.readouterr()
    assert runner.main("summarize", ["--project-root", project.root, "--summary-root", summaries, "--measure", path,
                                     "--measure-column", "score"]) == 0
    captured = capsys.readouterr()
    summary = os.path.join(summaries, os.listdir(summaries)[0])
    data = os.path.join(summary, "data")
    plots_ = os.path.join(summary, "plots")
    assert "measure_timeline.pdf" in os.listdir(plots_)
    for sub in ("data", "tables", os.path.join("plots", "deidentified")):
        # 0.17.0: the measure timeline, which shows IDs and dates, is in plots/ only (in data/ until 0.16.1).
        assert not [n for n in os.listdir(os.path.join(summary, sub)) if n.startswith("measure_timeline")], sub
    # A figure is saved into the folder while it is built (.building_<name>), so plots/ is found by its name; the
    # measure timeline and (0.17.0) the subject timelines labelled with the IDs are saved there.
    assert {os.path.basename(os.path.normpath(where)) for where, *_ in saved} == {"plots", "deidentified"}
    private = [t for where, name, texts in saved if os.path.basename(os.path.normpath(where)) == "plots"
               and name.startswith(("timelines", "measure_timeline")) for t in texts]
    corpus = {"console": captured.out + captured.err,
              "figures": "\n".join(t for where, name, texts in saved
                                   if os.path.basename(os.path.normpath(where)) != "plots"
                                   or not name.startswith(("timelines", "measure_timeline")) for t in texts)}
    assert len(corpus["figures"]) > 100 and private
    for dirpath, _dirs, names in os.walk(summary):
        for name in names:
            if dirpath != data and name.endswith((".csv", ".txt", ".json")):
                with open(os.path.join(dirpath, name), encoding="utf-8") as f:
                    corpus[os.path.relpath(os.path.join(dirpath, name), base)] = f.read()
    names = {"R4SENT_MEASURE_FILE", "R4SENT_MEASURE_FOLDER", path, path.replace(os.sep, "/"), folder,
             folder.replace(os.sep, "/")}
    needles = _identifiers(selected, project) | set(values) | tested | names
    hits = {name: sorted(n for n in needles if n in text) for name, text in corpus.items()}
    assert not {name: found for name, found in hits.items() if found}
    assert not [n for n in set(values) | names if any(n in t for t in private)]  # no value or file in any figure
    held = {}
    for name in os.listdir(data):
        with open(os.path.join(data, name), "rb") as f:
            held[name] = f.read()
    assert not {name: [n for n in names if n.encode("utf-8") in raw] for name, raw in held.items()
                if any(n.encode("utf-8") in raw for n in names)}
    with open(os.path.join(plots_, "measure_timeline.pdf"), "rb") as f:
        assert b"/CreationDate" not in f.read()
    assert [v for v in values if v.encode() in held["measure_tests.csv"]] == values  # the values are in data/


# Reports/.naming_cache.json joined the listed channels by the owner's decision on R4-F-008 (2026-11-25): the guide's
# privacy section lists it as holding upload folder names, with no code change. Reports/.set_aside_record.json joined
# them in 0.20.0 (owner request 2026-12-14): the set-aside folders' record, kept in Reports/ like the naming cache,
# holds the upload folder each set-aside ZIP came from, and the guide's privacy section lists it; its backup,
# Reports/.set_aside_record.json.bak, the same content as the last finished run left it, joined in the 0.20.0 fix-up.
ALLOWED_PATH_CHANNELS = ("Reports/renamed_uploads.csv", "Reports/issues.csv", "Reports/.state/",
                         "Reports/.naming_cache.json", "Reports/.set_aside_record.json",
                         "Reports/.set_aside_record.json.bak")


def test_r4_prv_02a_upload_names_only_in_listed_channels(sentinel_run):
    project, selected, bids_root, _steps = sentinel_run
    needles = ["R4SENT_FOLDER", "R4SENT_ZIP"]
    hits = {}
    for root, tag in ((project.root, ""), (selected, "Selected/"), (bids_root, "BIDS/")):
        for rel, found in sentinels.scan_tree(root, needles).items():
            if tag == "" and rel.startswith(("DicomUploads/", "Selected/", "BIDS/")):
                continue
            hits[tag + rel] = found
    unlisted = {k: v for k, v in hits.items()
                if not (k.startswith(ALLOWED_PATH_CHANNELS) or re.match(r"Reports/[^/]*\.log(\.\d+)?$", k))}
    e2e.record("sentinel_scan", {"test": "R4-PRV-02a", "hits": hits, "unlisted": unlisted})
    assert "Reports/renamed_uploads.csv" in hits, hits
    assert not unlisted, unlisted
    text = open(GUIDE, encoding="utf-8").read()
    privacy = text[text.index("## Privacy"):text.index("## Where to look")]
    for channel in ("renamed_uploads.csv", "issues.csv", "state files", "logs", ".naming_cache.json",
                    ".set_aside_record.json", ".set_aside_record.json.bak"):
        assert channel in privacy, channel


def test_r4_prv_02b_dataset_name_is_listed_or_reported(sentinel_run):
    """dataset_description.json Name carries the project folder's name, which the user did not give
    to the export: listed in the guide's privacy section, or a finding."""
    _project, _selected, bids_root, _steps = sentinel_run
    desc = json.load(open(os.path.join(bids_root, "dataset_description.json"), encoding="utf-8"))
    name = desc.get("Name", "")
    text = open(GUIDE, encoding="utf-8").read()
    privacy = text[text.index("## Privacy"):text.index("## Where to look")]
    e2e.record("sentinel_scan", {"test": "R4-PRV-02b", "name_is_project_folder": name == "project"})
    if name == "project":
        assert "dataset_description" in privacy or "project folder" in privacy.lower(), \
            "dataset_description.json Name holds the project folder name; the guide's privacy section does not list it"


def test_damaged_zip_dates_stay_in_the_private_csv_and_record(tmp_path):
    import pydicom
    from pydicom.dataset import Dataset

    project = TempProject(tmp_path / "project")
    project.write_roster([("7701", "20310420")])
    folder = Path(project.root) / "DicomUploads" / "CORRUPTED_FILE"
    source = folder / "Subjects" / "7701" / "damaged.zip"
    source.parent.mkdir(parents=True)
    ds = Dataset()
    ds.StudyDate, ds.PatientID = "20310409", "S001"
    body = io.BytesIO()
    pydicom.dcmwrite(body, ds, implicit_vr=True, little_endian=True)
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as output:
        output.writestr("image", body.getvalue())
    data = archive.getvalue()
    source.write_bytes(data[:data.index(b"PK\x01\x02")])
    source.with_name("empty.zip").touch()

    result = project.run("prepare")
    assert result.code == 2
    counts = ("Damaged ZIPs: 1 with an exam date (0 already prepared, 0 to download again, 1 not in sessions.csv, "
              "0 without a subject), 1 without one")
    reports = Path(project.root) / "Reports"
    for log in [result.stdout, *(path.read_text(encoding="utf-8") for path in reports.glob("*.log"))]:
        lines = log.splitlines()
        [summary] = [i for i, line in enumerate(lines) if "Damaged ZIPs:" in line]
        assert lines[summary].endswith(" INFO " + counts)
        assert "Set-aside ZIPs listed" in lines[summary - 1]
        assert all(needle not in log for needle in ("20310409", "2031-04-09", "S001"))
    assert all(needle not in result.stderr for needle in ("20310409", "2031-04-09", "S001"))

    with (folder / "corrupted_file.csv").open(encoding="utf-8-sig", newline="") as table:
        assert [row["exam_date"] for row in csv.DictReader(table)] == ["2031-04-09", ""]
    assert sentinels.scan_tree(str(reports), ["20310409", "2031-04-09"]) == {
        ".set_aside_record.json": ["20310409"], ".set_aside_record.json.bak": ["20310409"]}


# ---------------------------------------------------------------------------- R4-PRV-03

def _fresh(tmp_path):
    return e2e.build(tmp_path / "b", "structural", "STR-03-SIEMENS-ESPREE-2D", "fake")


def _first(root, suffix):
    return next(os.path.join(d, f) for d, _s, fs in os.walk(root) for f in sorted(fs) if f.endswith(suffix)
                and not f.startswith("."))


@pytest.mark.parametrize("damage", ["unparseable_sidecar", "truncated_nifti", "unreadable_dicom"])
def test_r4_prv_03_malformed_session_is_never_used(tmp_path, damage):
    conv = _fresh(tmp_path)
    niftis = os.path.join(conv.root, "Niftis", "Subjects")
    if damage == "unparseable_sidecar":
        path = _first(niftis, ".json")
        with open(path, "w", encoding="utf-8") as f:
            f.write("{not json")
    elif damage == "truncated_nifti":
        path = _first(niftis, ".nii.gz")
        data = open(path, "rb").read()
        with open(path, "wb") as f:
            f.write(data[:200])
    else:
        dicom = os.path.join(conv.root, "DicomExtracted", "Subjects")
        path = next(os.path.join(d, f) for d, _s, fs in os.walk(dicom) for f in sorted(fs)
                    if not f.startswith(".") and not f.endswith(".json"))
        with open(path, "r+b") as f:
            f.seek(0)
            f.write(b"\0" * 64 + b"NOT DICOM" * 16)
    run = conv.select(tmp_path / "o")
    outcomes = {r["outcome"] for r in run.rows}
    reasons = {r["reasons"] for r in run.rows}
    e2e.record("malformed", {"damage": damage, "outcomes": sorted(outcomes), "reasons": sorted(reasons)})
    assert outcomes == {"source_not_ready"}, (outcomes, reasons)
    assert all(r.startswith("metadata_read_failed") for r in reasons), reasons


# ---------------------------------------------------------------------------- R4-PRV-04

CI = os.path.join(REPO, ".github", "workflows", "ci.yml")


def test_r4_prv_04_ci_downloads_are_checksum_verified():
    text = open(CI, encoding="utf-8").read()
    assert "digest != '${{ matrix.sha256 }}'" in text, "dcm2niix download not verified"
    assert "entry['archive_sha256']" in text, "vendor dataset download not verified"
    uses = sorted(set(re.findall(r"uses:\s*([^\s]+)", text)))
    pinned = {u: bool(re.search(r"@[0-9a-f]{40}$", u)) for u in uses}
    e2e.record("ci_actions", {"test": "R4-PRV-04", "actions": pinned})


@pytest.mark.slow
def test_r4_prv_04_pip_audit(tmp_path):
    pytest.importorskip("pip_audit")
    import subprocess
    import sys

    out = tmp_path / "audit.json"
    # pip-audit verifies TLS with certifi's bundle; pip verifies with the operating system's store
    # (truststore). On this machine only the latter verifies pypi.org, so the store pip uses is injected.
    code = 'import sys\ntry:\n    import pip._vendor.truststore as ts\n    ts.inject_into_ssl()\nexcept Exception:\n    pass\nfrom pip_audit._cli import audit\n'
    code += f"sys.argv = ['pip-audit', '--format', 'json', '--output', {str(out)!r}]\naudit()\n"
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=900)
    report = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
    deps = report.get("dependencies", [])
    vulns = {d["name"]: [v["id"] for v in d.get("vulns", [])] for d in deps if d.get("vulns")}
    e2e.record("pip_audit", {"exit": proc.returncode, "packages": len(deps), "vulnerable": vulns,
                             "skipped": [d["name"] for d in deps if d.get("skip_reason")]})
    assert deps, proc.stderr[-1500:]
    assert not vulns, vulns


# ---------------------------------------------------------------------------- R4-PRV-05

@pytest.fixture
def contained(fake_exam, tmp_path):
    conv = fake_exam("structural", "STR-03-SIEMENS-ESPREE-2D")
    parent = tmp_path / "outer"
    out = parent / "Selected"
    parent.mkdir()
    return conv, parent, out


def _check_refused(conv, parent, out, *args):
    before = listing.list_tree(str(parent))
    run = conv.select(out, "--publish", *args)
    after = listing.list_tree(str(parent))
    d = listing.diff(before, after, ["Selected/.mri_dicom_pipeline.lock"])
    return run.code, listing.unexplained(d)


def test_r4_prv_05_subject_list_traversal(contained, tmp_path):
    conv, parent, out = contained
    subjects = tmp_path / "subjects.csv"
    subjects.write_text("subject_id\n..\\..\\x\n", encoding="utf-8")
    code, changed = _check_refused(conv, parent, out, "--subjects", str(subjects))
    assert code == 2 and not changed, (code, changed)


def test_r4_prv_05_override_with_path_like_candidate(contained, tmp_path):
    conv, parent, out = contained
    ov = tmp_path / "ov.csv"
    ov.write_text("subject_id,session,role,action,candidate_id\nS103,20260802,T1,choose,../../../x\n", encoding="utf-8")
    code, changed = _check_refused(conv, parent, out, "--overrides", str(ov))
    assert code == 2 and not changed, (code, changed)


def test_r4_prv_05_profile_with_traversal_name(contained, tmp_path):
    conv, parent, out = contained
    profile = tmp_path / "p.json"
    profile.write_text(json.dumps({"name": "../../x"}), encoding="utf-8")
    code, changed = _check_refused(conv, parent, out, "--profile", str(profile))
    assert code == 2 and not changed, (code, changed)


# ---------------------------------------------------------------------------- R4-PRV-06

def test_r4_prv_06_pixel_sampler_output_holds_no_sentinel(sentinel_run, capsys):
    import pydicom

    from oracles import pixel_sampler

    project, _selected, _bids, _steps = sentinel_run
    exam = _sentinel_exam()
    dicom = os.path.join(project.root, "DicomExtracted", "Subjects")
    by_series = {}
    for dirpath, _d, files in os.walk(dicom):
        for f in files:
            p = os.path.join(dirpath, f)
            try:
                ds = pydicom.dcmread(p, stop_before_pixels=True, specific_tags=["SeriesInstanceUID"])
            except Exception:  # noqa: BLE001 - receipts and inventories
                continue
            by_series.setdefault(str(ds.get("SeriesInstanceUID", "")), []).append(p)
    niftis = {}
    for dirpath, _d, files in os.walk(os.path.join(project.root, "Niftis", "Subjects")):
        for f in files:
            if f.endswith(".json") and not f.startswith("."):
                side = json.load(open(os.path.join(dirpath, f), encoding="utf-8"))
                niftis[side.get("source_series_key")] = os.path.join(dirpath, f[:-5] + ".nii.gz")
    text = ""
    for series in exam["sessions"][0]["series"]:
        uid = e2e.dicom_builder.series_uid(exam["uid_exam"], series["uid_series"])
        key = e2e.series_key(exam, series["uid_series"])
        if key in niftis and uid in by_series:
            result = pixel_sampler.sample_series(sorted(by_series[uid]), [{"path": niftis[key], "echo_ms": None}],
                                                 "prv06-" + str(series["uid_series"]))
            text += json.dumps(result, default=str)
    text += capsys.readouterr().out
    assert text
    forbidden = ("R4SENT_", sentinels.UID_ROOT, sentinels.DATE_SENTINEL)
    assert not [f for f in forbidden if f in text]

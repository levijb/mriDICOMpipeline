# Tests

`python -m pytest` runs both suites. Install the extras first: `python -m pip install -e ".[test,acceptance]"`.

## tests/ — the original suite

Written with the package: synthetic DICOM ZIPs (`support.py`) and a simulated converter, covering
preparation, conversion, crash recovery, locks, selection, the BIDS export and the review sheet.
`docs/readme-checklist.md` maps each guarantee of the README and the guide (`docs/guide.md`) to the
tests that establish it; `acceptance/test_regression.py` fails if a test it names no longer exists.

## tests/acceptance/ — the acceptance suite

Written for the pre-release acceptance testing ("round 4"), independently of `support.py`. Expected
values come from `expected/` (an exam catalog, hand-worked cases, unit tables) and from `oracles/`
(independent calculations that import nothing from the package), never from the pipeline's output.
`helpers/` builds the catalog exams and runs the commands in child processes; `manual/` lists the
checks run by hand on Windows.

| Marker | Needs (skipped without it) |
|---|---|
| `real_converter` | `MRI_PIPELINE_DCM2NIIX` set to dcm2niix v1.0.20261029 |
| `bids_tools` | `bids-validator-deno` and PyBIDS |
| `calibration` | the dcm_qa vendor datasets (`R4_VENDOR_DIR`) |
| `slow` | builds and installs the package; network access |

Environment variables named `R4_*` keep their round 4 names.

## Test IDs

Test names carry the check they implement: `test_r4_pub_01_…` is R4-PUB-01 of group TG-PUB (see the
module docstring). Catalog exams have IDs such as `HC-07-XA-CLASSIC`; regression cases `REG-F028-…`.
Finding numbers such as R4-F-028 refer to the round's finding records, which are kept privately; the
IDs stay in the names so those records can cite them. Before the tidy-up this suite was `tests/round4/`
with files named `test_r4_<area>.py`.

## tools/realdata/

Scripts that check a real project's outputs, read-only, with the same oracles. Not tests; pytest does
not collect them.

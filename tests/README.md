# Tests

`python -m pytest` runs both suites. Install the extras first: `python -m pip install -e ".[test,acceptance]"`.

## Running in parallel

| Command | What it does |
|---|---|
| `python -m pytest` | one process, test after test |
| `python -m pytest -n auto --dist loadfile` | one worker per CPU (pytest-xdist, in the `test` and `dev` extras) |
| `python -m pytest -n 4 --dist loadfile` | four workers |
| add `--cov --cov-branch`, then `python -m coverage report` | branch coverage of every worker, combined (pytest-cov, in the `acceptance` extra) |

- `--dist loadfile` runs each file on one worker, so a module's shared fixture is built once. Without it the run is
  still correct, only slower.
- CI runs the whole suite with `-n auto --dist loadfile`, on every push, and lists every skipped test and the 50
  slowest.
- On a machine you are also working on, give a number of workers rather than `auto`: at most `-n 4`.
- Keep `-n` out of `PYTEST_ADDOPTS`: `acceptance/test_regression.py` runs pytest inside pytest, and the inner runs
  would inherit it.

**While you change something,** run the test files you changed, serially or with `-n 4`, and let CI run the rest.
Run the whole suite locally only in the foreground, with nothing else heavy running, and wait for it. A run that
competes with other work in the background can take several times as long.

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
| `real_fsl` | FSL's `flirt` and `FSLDIR`, and pydeface 2.1.0 (Linux or macOS) |
| `calibration` | the dcm_qa vendor datasets (`R4_VENDOR_DIR`) |
| `slow` | builds and installs the package; network access |

With `MRI_PIPELINE_NO_SKIPS=1` a skipped test is a failure. The CI jobs `joint` and `fsl` set it, so a missing tool
can't hide behind a green run.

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

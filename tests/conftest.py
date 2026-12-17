"""Shared pytest fixtures."""
import csv
import os

import pytest

from support import fake_converter_script


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """With MRI_PIPELINE_NO_SKIPS=1 a skipped test fails: for CI jobs that install every tool their tests need, where a
    skip would hide a missing tool behind a green run (0.25.0, finding F32)."""
    report = (yield).get_result()
    if report.skipped and not hasattr(report, 'wasxfail') and os.environ.get('MRI_PIPELINE_NO_SKIPS') == '1':
        reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else str(report.longrepr)
        report.outcome, report.longrepr = 'failed', f'MRI_PIPELINE_NO_SKIPS: {reason}'


@pytest.fixture
def real_dcm2niix():
    """Path of a real dcm2niix executable; the test is skipped unless one is configured."""
    path = os.environ.get('MRI_PIPELINE_DCM2NIIX')
    if not path:
        pytest.skip('set MRI_PIPELINE_DCM2NIIX to a dcm2niix executable to run real-converter tests')
    return path


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    with (root / "sessions.csv").open("w", newline="") as f:
        csv.writer(f).writerows([['subject_id', 'scan_date'], ['S001', '7/25/2026'], ['S001', '7/25/2026'],
                                ['S001', '8/1/2026'], ['S002', '7/25/2026'], ['', ''], ['`', '7/25/2026']])
    return root


@pytest.fixture
def converter(tmp_path):
    """A fake dcm2niix that names each output by the -f pattern (support.FAKE_CONVERTER)."""
    return fake_converter_script(tmp_path / 'fake_converter.py')

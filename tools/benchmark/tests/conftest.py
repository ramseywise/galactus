"""`--require-hidden`: a hidden-directory check that cannot run is a failure, not a skip.

Every check in this directory that needs the hidden directory skips with a reason holding
`HIDDEN_TESTS_NOT_READABLE` when it cannot be read. A skip is right for a routine run on a
machine with no hidden directory, and wrong for the run that closes a step: there, "skipped"
would read as "nothing wrong". With the option on, such a skip is reported as a failure.
"""

from __future__ import annotations

import pytest

from tools.benchmark import reasons

OPTION = "--require-hidden"


def pytest_addoption(parser):
    parser.addoption(
        OPTION,
        action="store_true",
        default=False,
        help="fail, instead of skip, every check that needs the benchmark's hidden directory",
    )


def _skip_reason(report) -> str:
    longrepr = report.longrepr
    if isinstance(longrepr, tuple) and len(longrepr) == 3:
        return str(longrepr[2])
    return str(longrepr)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if not report.skipped or hasattr(report, "wasxfail"):
        return
    if not item.config.getoption(OPTION):
        return
    reason = _skip_reason(report)
    if reasons.HIDDEN_TESTS_NOT_READABLE in reason:
        report.outcome = "failed"
        report.longrepr = f"{OPTION} is set and this check could not run: {reason}"

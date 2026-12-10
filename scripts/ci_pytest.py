"""Fail required CI suites if pytest skips, deselects, or xfails any tests."""

import pytest


@pytest.hookimpl
def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Preserve pytest errors and reject incomplete otherwise-successful runs."""
    if exitstatus != pytest.ExitCode.OK:
        return

    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is None:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
        return

    incomplete = {
        status: len(reporter.stats[status])
        for status in ("skipped", "deselected", "xfailed", "xpassed")
        if reporter.stats.get(status)
    }
    if incomplete or (not session.config.option.collectonly and not reporter.stats.get("passed")):
        reporter.write_line(f"Incomplete required suite: {incomplete or 'no passing tests'}")
        session.exitstatus = pytest.ExitCode.TESTS_FAILED

"""Exercise the CI pytest plugin in an isolated pytest subprocess."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PASSING_TEST = "def test_kept():\n    assert True\n"

PREFIX = {
    "skip": "import pytest\n@pytest.mark.skip(reason='intentional')\n",
    "xfail": "import pytest\n@pytest.mark.xfail(strict=False)\n",
}


@pytest.mark.parametrize(
    ("source", "args", "expected", "diagnostic"),
    [
        pytest.param(PASSING_TEST, (), pytest.ExitCode.OK, "1 passed", id="success"),
        pytest.param("def test_fails(): assert False\n", (), pytest.ExitCode.TESTS_FAILED, "1 failed", id="failure"),
        pytest.param("def broken(\n", (), pytest.ExitCode.INTERRUPTED, "SyntaxError", id="collection-error"),
        pytest.param("# Empty module\n", (), pytest.ExitCode.NO_TESTS_COLLECTED, "no tests ran", id="empty"),
        pytest.param(
            PASSING_TEST + PREFIX["skip"] + "def test_skipped(): pass\n",
            (), pytest.ExitCode.TESTS_FAILED, "'skipped': 1", id="skip",
        ),
        pytest.param(
            PASSING_TEST + "def test_deselected(): pass\n",
            ("-k", "test_kept"), pytest.ExitCode.TESTS_FAILED, "'deselected': 1", id="deselect",
        ),
        pytest.param(
            PASSING_TEST + PREFIX["xfail"] + "def test_xfail(): assert False\n",
            (), pytest.ExitCode.TESTS_FAILED, "'xfailed': 1", id="xfail",
        ),
        pytest.param(
            PASSING_TEST + PREFIX["xfail"] + "def test_xpass(): pass\n",
            (), pytest.ExitCode.TESTS_FAILED, "'xpassed': 1", id="xpass",
        ),
        pytest.param(PASSING_TEST, ("--collect-only",), pytest.ExitCode.OK, "1 test collected", id="collect-only"),
        pytest.param(PASSING_TEST, ("-p", "no:terminal"), pytest.ExitCode.TESTS_FAILED, "", id="no-reporter"),
    ],
)
def test_pytest_plugin(tmp_path, source, args, expected, diagnostic):
    (tmp_path / "test_fixture.py").write_text(source, encoding="utf-8")
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT),
        "PYTEST_ADDOPTS": "",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTEST_PLUGINS": "",
    }
    execution = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "scripts.ci_pytest", "-o", "addopts=", *args],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    output = execution.stdout + execution.stderr
    assert execution.returncode == expected, output
    if diagnostic:
        assert diagnostic in output

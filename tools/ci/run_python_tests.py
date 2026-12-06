"""Run the whole Python test suite the way the PC gate does, and fail if any test file goes missing.

Equivalent to `python -B -m unittest discover -s tests -v`, plus one guard: every tests/test_*.py file
must load as a test module. A file that fails to import, or that discovery stops matching, is named and
fails the run even though unittest alone could still report success for the files it did load.

Run from the repository root:  python -B tools/ci/run_python_tests.py
Exit status: 0 only when every test passed and every test file loaded.
"""

import sys
import unittest
from pathlib import Path


def loaded_modules(suite):
    """Names of the test modules that contributed at least one test (skipped modules count)."""
    names = set()
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            names |= loaded_modules(item)
        elif type(item).__name__ == "ModuleSkipped":  # whole module raised unittest.SkipTest
            names.add(item._testMethodName)
        elif type(item).__module__ != "unittest.loader":  # _FailedTest = import or load error
            names.add(type(item).__module__)
    return names


def main():
    root = Path.cwd()
    # `python -m unittest` puts the working directory first on sys.path, not this script's folder.
    sys.path[0] = str(root)
    expected = sorted(path.stem for path in (root / "tests").glob("test_*.py"))
    suite = unittest.TestLoader().discover("tests")  # same start, pattern and top level as -s tests
    loaded = loaded_modules(suite)  # counted before running: a finished suite drops its tests
    missing = [name for name in expected if name not in loaded]

    result = unittest.TextTestRunner(verbosity=2).run(suite)

    print(f"Python test modules loaded: {len(loaded)} of {len(expected)} tests/test_*.py files")
    if missing:
        print("Test files that did not load: " + ", ".join(missing))
    return 0 if result.wasSuccessful() and not missing and len(loaded) >= len(expected) else 1


if __name__ == "__main__":
    sys.exit(main())

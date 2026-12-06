"""The copied dashboard adapter must use an explicit Steward workspace."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import steward_gui


def short_spelling(path):
    """The Windows 8.3 spelling of an existing path when it differs, else None (no short names, or not Windows)."""
    if os.name != "nt":
        return None
    import ctypes
    get_short = ctypes.windll.kernel32.GetShortPathNameW
    size = get_short(str(path), None, 0)
    buffer = ctypes.create_unicode_buffer(size)
    if not size or not get_short(str(path), buffer, size):
        return None
    return buffer.value if buffer.value.casefold() != str(path).casefold() else None


class DashboardRoutingTests(unittest.TestCase):
    def setUp(self):
        self.previous_root = steward_gui.ROOT
        steward_gui.ROOT = None
        self.addCleanup(setattr, steward_gui, "ROOT", self.previous_root)

    def test_no_workspace_root_fails_before_reading_or_writing(self):
        with patch.object(sys, "argv", ["steward_gui.py", "--check"]), \
             patch.object(steward_gui, "build_snapshot") as snapshot, \
             redirect_stderr(StringIO()), self.assertRaises(SystemExit) as result:
            steward_gui.main()
        self.assertEqual(result.exception.code, 2)
        self.assertIsNone(steward_gui.ROOT)
        snapshot.assert_not_called()
        with self.assertRaisesRegex(ValueError, "--workspace-root"):
            steward_gui.make_server()

    def test_explicit_workspace_root_is_used_by_repo_adapter(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "tools").mkdir()
            (root / "tools/run_staging_cycle.py").touch()
            view = {"counts": {}, "updates": [], "test_counts": {}, "warnings": []}
            with patch.object(sys, "argv", ["steward_gui.py", "--workspace-root", str(root), "--check"]), \
                 patch.object(steward_gui.harness_state, "ROOT", root), \
                 patch.object(steward_gui.harness_state, "REPORTS", root / "reports"), \
                 patch.object(steward_gui.steward, "ROOT", root), \
                 patch.object(steward_gui.launch_brief, "ROOT", root), \
                 patch.object(steward_gui.ui_evidence, "ROOT", root), \
                 patch.object(steward_gui, "build_snapshot", return_value=view) as snapshot, \
                 redirect_stdout(StringIO()):
                self.assertEqual(steward_gui.main(), 0)
            self.assertEqual(steward_gui.ROOT, root)
            snapshot.assert_called_once_with(root)

    def test_subprocess_workspace_forms_and_rejected_alias(self):
        with tempfile.TemporaryDirectory() as directory:
            # Arguments keep the temp spelling a user would pass (on Windows runners an 8.3 form such as
            # RUNNER~1); every module resolves it, so expectations use the canonical form (KG-01b).
            base = Path(directory)
            root = base / "workspace"
            other = base / "other-workspace"
            for workspace in (root, other):
                (workspace / "tools").mkdir(parents=True)
                (workspace / "tools/run_staging_cycle.py").touch()
            canonical, canonical_other = root.resolve(), other.resolve()

            # sitecustomize observes the actual script process after its early argv scan.
            bootstrap = base / "bootstrap"
            bootstrap.mkdir()
            (bootstrap / "sitecustomize.py").write_text(
                "import atexit, json, sys\n"
                "def audit():\n"
                "    names = {'harness_state': ('ROOT', 'REPORTS'), 'steward': ('ROOT',), "
                "'launch_brief': ('ROOT',), 'ui_evidence': ('ROOT',)}\n"
                "    paths = {f'{name}.{attribute}': str(getattr(sys.modules[name], attribute)) "
                "for name, attributes in names.items() for attribute in attributes if name in sys.modules}\n"
                "    print('ROUTING_AUDIT=' + json.dumps(paths), file=sys.stderr)\n"
                "atexit.register(audit)\n", encoding="utf-8")
            environment = os.environ.copy()
            environment["PYTHONPATH"] = str(bootstrap)
            environment["ADDONWELL_STEWARD_ROOT"] = str(TOOLS.parent)  # Deliberately wrong until argv is scanned.

            def launch(*arguments):
                result = subprocess.run(
                    [sys.executable, "-B", str(TOOLS / "steward_gui.py"), *arguments, "--check"],
                    cwd=TOOLS.parent, env=environment, capture_output=True, text=True, timeout=20)
                audit = next(line.removeprefix("ROUTING_AUDIT=") for line in result.stderr.splitlines()
                             if line.startswith("ROUTING_AUDIT="))
                return result, json.loads(audit)

            expected = {name: str(canonical) for name in ("harness_state.ROOT", "steward.ROOT",
                        "launch_brief.ROOT", "ui_evidence.ROOT")}
            expected["harness_state.REPORTS"] = str(canonical / "reports")
            forms = [("--workspace-root", str(root)), (f"--workspace-root={root}",)]
            short = short_spelling(canonical)
            if short:  # Windows with 8.3 names: the short spelling must route to the same long workspace.
                forms += [("--workspace-root", short), (f"--workspace-root={short}",)]
            for arguments in forms:
                with self.subTest(arguments=arguments):
                    result, paths = launch(*arguments)
                    self.assertEqual(result.returncode, 1, result.stderr)  # Empty fixture has snapshot warnings.
                    self.assertEqual(paths, expected)
                    self.assertNotIn("Workspace routing mismatch", result.stderr)

            abbreviated, _ = launch("--workspace", str(root))
            self.assertEqual(abbreviated.returncode, 2)
            self.assertIn("--workspace-root", abbreviated.stderr)
            self.assertEqual(abbreviated.stdout, "")

            diverged, paths = launch("--workspace-root", str(other), f"--workspace-root={root}")
            self.assertEqual(diverged.returncode, 2)
            self.assertIn("Workspace routing mismatch", diverged.stderr)
            self.assertEqual(diverged.stdout, "")
            self.assertEqual(paths["harness_state.ROOT"], str(canonical_other))

    def test_exact_selection_helper_is_served_before_the_dashboard_script(self):
        # AW-05: app.js depends on the shared selection helper; it is a fixed route, not a directory listing.
        import threading
        from urllib.request import ProxyHandler, Request, build_opener
        with tempfile.TemporaryDirectory() as directory:
            server, url = steward_gui.make_server(root=Path(directory))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                opener = build_opener(ProxyHandler({}))
                with opener.open(Request(url + "update-selection.js"), timeout=5) as response:
                    self.assertEqual(response.headers["Content-Type"], "text/javascript; charset=utf-8")
                    self.assertIn(b"UpdateSelection", response.read())
                # AW-07: the typed-issue wording is a fixed route too.
                with opener.open(Request(url + "update-issues.js"), timeout=5) as response:
                    self.assertEqual(response.headers["Content-Type"], "text/javascript; charset=utf-8")
                    self.assertIn(b"UpdateIssues", response.read())
                with opener.open(Request(url), timeout=5) as response:
                    page = response.read().decode("utf-8")
                self.assertLess(page.index('src="update-selection.js"'), page.index('src="app.js"'))
                self.assertLess(page.index('src="update-issues.js"'), page.index('src="app.js"'))
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()

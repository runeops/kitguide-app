"""AW-11 fixup 2: plain test discovery imports test_aw11_scale where `resource` does not exist (Windows).

`resource` is Unix-only; the opt-in scale test imports it only while it runs, and records max RSS only
where it exists. Here `resource` is made unavailable (sys.modules['resource'] = None, so any import of it
raises ImportError, as on Windows), the module is imported fresh, discovered, and run without AW11_SCALE:
it imports cleanly and its one test is skipped.
"""

import importlib
import io
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))


class ScaleDiscoveryWithoutResourceTests(unittest.TestCase):
    def test_discovery_is_clean_and_the_scale_test_skips(self):
        saved = sys.modules.pop("test_aw11_scale", None)
        self.addCleanup(lambda: sys.modules.__setitem__("test_aw11_scale", saved) if saved
                        else sys.modules.pop("test_aw11_scale", None))
        environment = {key: value for key, value in os.environ.items() if key != "AW11_SCALE"}
        with patch.dict(sys.modules, {"resource": None}), patch.dict(os.environ, environment, clear=True):
            with self.assertRaises(ImportError):
                import resource  # noqa: F401  (unavailable, as on Windows)
            module = importlib.import_module("test_aw11_scale")
            self.assertIsNone(module.max_rss())
            suite = unittest.defaultTestLoader.loadTestsFromModule(module)
            result = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(suite)
        self.assertEqual(result.testsRun, 1)
        self.assertEqual((result.errors, result.failures), ([], []))
        self.assertEqual(len(result.skipped), 1)
        self.assertIn("AW11_SCALE", result.skipped[0][1])


if __name__ == "__main__":
    unittest.main()

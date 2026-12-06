"""APP-I2 fixup 1: collection import takes a version automatically only from a totally ordered release list.

The rows left after family filtering are ordered by the APP-I1 rank rule (`release_rank`). When any row has
no rank, when rows have a different number of `+` parts, or when no row is at least every other row in
every part, the order is unknown: the import refuses with ambiguous_identity and adds nothing.
"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError
import test_addon_workflow as fixtures
import test_app_i2_release_pagination as pagination

release = pagination.release


class CollectionImportOrderTests(unittest.TestCase):
    setUp = fixtures.WorkflowTests.setUp
    archive = fixtures.WorkflowTests.archive
    run_import = pagination.CollectionImportPaginationTests.run_import

    def refuses(self, tags):
        from portable_steward.publishers import highest_version
        with self.assertRaises(StewardError) as refused:
            highest_version([{"version": tag} for tag in tags])
        self.assertEqual(refused.exception.issue_kind, "ambiguous_identity")
        result, asset, _ = self.run_import([release(tag) for tag in tags])
        self.assertIsNone(asset, result)
        self.assertEqual(result["plans"], [])
        self.assertRegex(result["attention"][0]["reason"], "Choose the release")

    def test_conflicting_bundles_beside_plain_tags_add_nothing(self):
        # One `Example` ZIP family: the bundle rows rank above each other in different parts, so no
        # version is highest, whatever the plain tags beside them say.
        self.refuses(["v1.0", "v2.0", "bundle/1.2+3.4", "bundle/1.3+3.3"])

    def test_rows_with_a_different_number_of_parts_add_nothing(self):
        self.refuses(["v2.0", "bundle/1.2+3.4"])
        self.refuses(["bundle/1.2+3.4", "v2.0"])

    def test_any_row_without_a_rank_adds_nothing(self):
        self.refuses(["v2.0", "nightly-9999", "v1.0"])
        self.refuses(["nightly-2", "nightly-1"])

    def test_a_total_order_still_chooses(self):
        from portable_steward.publishers import highest_version
        pick = lambda tags: highest_version([{"version": tag} for tag in tags])  # noqa: E731
        self.assertEqual(pick(["v1.9", "v2.1", "v2.0"]), "v2.1")
        self.assertEqual(pick(["bundle/1.2+3.4", "bundle/1.3+3.4", "bundle/1.1+3.3"]), "bundle/1.3+3.4")
        # Equal ranks keep the tie rule: the newest-created of them.
        self.assertEqual(pick(["v2.1.0-forever", "v2.1.0", "v1.0"]), "v2.1.0-forever")
        # One release (several ZIP rows of one tag) needs no order, ranked or not.
        self.assertEqual(pick(["nightly", "nightly"]), "nightly")
        result, asset, _ = self.run_import([release("v1.0"), release("v2.0"), release("v1.5")])
        self.assertEqual(asset and asset["version"], "v2.0", result)


if __name__ == "__main__":
    unittest.main()

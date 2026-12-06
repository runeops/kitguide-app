"""APP-I2 fixup 2: an automatic collection-import version needs every pair of candidate releases ordered.

A greatest row is not enough. `bundle/1.4+3.5` is above both `bundle/1.2+3.4` and `bundle/1.3+3.3`, but
those two rank above each other in different parts, so the release list has no total order and the import
refuses with ambiguous_identity. The refusal's attention item carries that issue kind beside its reason.
"""
from itertools import permutations
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError
import test_addon_workflow as fixtures
import test_app_i2_release_pagination as pagination

release = pagination.release
UNORDERED = ["bundle/1.2+3.4", "bundle/1.3+3.3", "bundle/1.4+3.5"]


def pick(tags):
    from portable_steward.publishers import highest_version
    return highest_version([{"version": tag} for tag in tags])


class PairwiseOrderTests(unittest.TestCase):
    setUp = fixtures.WorkflowTests.setUp
    archive = fixtures.WorkflowTests.archive
    run_import = pagination.CollectionImportPaginationTests.run_import

    def test_a_greatest_row_over_an_unordered_pair_is_refused(self):
        for tags in permutations(UNORDERED):
            with self.subTest(tags=tags):
                with self.assertRaises(StewardError) as refused:
                    pick(list(tags))
                self.assertEqual(refused.exception.issue_kind, "ambiguous_identity")
        # The same unordered pair beneath a greatest row and beside lower ones.
        for tags in (UNORDERED + ["bundle/1.1+3.2"], ["bundle/9.9+9.9", "bundle/1.2+3.4", "bundle/1.3+3.3"]):
            with self.subTest(tags=tags), self.assertRaises(StewardError):
                pick(tags)

    def test_collection_import_of_an_unordered_family_adds_nothing_and_says_why(self):
        result, asset, _ = self.run_import([release(tag) for tag in UNORDERED])
        self.assertIsNone(asset, result)
        self.assertEqual(result["plans"], [])
        [item] = result["attention"]
        self.assertEqual(item["issue_kind"], "ambiguous_identity")
        self.assertRegex(item["reason"], "Choose the release")
        # The keys callers already read are unchanged.
        self.assertTrue({"name", "url", "reason", "family"} <= set(item), item)

    def test_every_typed_collection_refusal_keeps_its_issue_kind(self):
        # The other order refusals (fixup 1) and the several-packages refusal share the same catch.
        for rows, reason in (([release("v2.0"), release("bundle/1.2+3.4")], "Choose the release"),
                             ([release("v2.0"), release("nightly-9999")], "Choose the release"),
                             ([release("v1.0"), release("v1.1", "Other-1.1.zip")], "several separate packages")):
            with self.subTest(tags=[row["tag_name"] for row in rows]):
                result, asset, _ = self.run_import(rows)
                self.assertIsNone(asset, result)
                [item] = result["attention"]
                self.assertRegex(item["reason"], reason)
                self.assertEqual(item.get("issue_kind"), "ambiguous_identity", item)

    def test_a_chain_still_chooses_and_equal_ranks_keep_the_tie_rule(self):
        self.assertEqual(pick(["bundle/1.2+3.4", "bundle/1.4+3.5", "bundle/1.3+3.4"]), "bundle/1.4+3.5")
        self.assertEqual(pick(["v1.0", "v1.0.0", "v0.9"]), "v1.0")  # Equal ranks: the newest-created.
        self.assertEqual(pick(["bundle/1.4+3.5-forever", "bundle/1.4+3.5", "bundle/1.2+3.4"]), "bundle/1.4+3.5-forever")
        # Equal-rank rows above an unordered pair do not make the list ordered.
        with self.assertRaises(StewardError):
            pick(["bundle/2.0+4.0-forever", "bundle/2.0+4.0", "bundle/1.2+3.4", "bundle/1.3+3.3"])
        result, asset, _ = self.run_import([release(tag) for tag in ["bundle/1.2+3.4", "bundle/1.4+3.5", "bundle/1.3+3.4"]])
        self.assertEqual(asset and asset["version"], "bundle/1.4+3.5", result)


if __name__ == "__main__":
    unittest.main()

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

SITE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SITE / "scripts"))
import manage_character_presets as presets
from manage import CatalogueError, atomic_json, read_json


class CharacterPresetToolsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.document = {"schemaVersion": 1, "sourcePageId": "original-page", "characters": [
            {"id": "character-one", "name": "甲", "hint": "原有介绍甲", "group": "原分组",
             "source": "§1", "implied": True},
            {"id": "character-two", "name": "乙", "hint": "原有介绍乙", "group": "原分组",
             "source": "§2"}]}
        atomic_json(presets.live_path(self.root), self.document)
        atomic_json(self.root / "data" / "buildings.json", {"buildings": [
            {"id": "place-one", "status": "visible"},
            {"id": "place-two", "status": "visible"},
            {"id": "place-hidden", "status": "hidden"}]})
        self.mapping = {"character-one": ["place-one", "place-two"],
                        "character-two": ["place-two"]}

    def link(self, **kwargs):
        return presets.mutate(self.root, "link", 1, mapping=self.mapping, **kwargs)

    def test_versioned_links_preserve_original_metadata(self):
        result = self.link(actor="test", message="建立关联")
        actual = read_json(presets.live_path(self.root))
        self.assertEqual(2, result["revision"])
        self.assertEqual(2, actual["schemaVersion"])
        self.assertEqual(2, result["linkedCharacters"])
        self.assertEqual(3, result["placeAssociations"])
        for before, after in zip(self.document["characters"], actual["characters"]):
            self.assertEqual(before, {key: value for key, value in after.items() if key != "placeIds"})
        self.assertEqual(self.document, presets.read_record(self.root, 1)["snapshot"])
        self.assertEqual(actual, presets.read_record(self.root, 2)["snapshot"])
        self.assertEqual(2, len(presets.history(self.root)["records"]))

    def test_link_requires_every_existing_character_and_valid_places(self):
        bad_mappings = [
            {"character-one": ["place-one"]},
            {**self.mapping, "unexpected": ["place-one"]},
            {**self.mapping, "character-one": []},
            {**self.mapping, "character-one": ["missing"]},
            {**self.mapping, "character-one": ["place-hidden"]},
            {**self.mapping, "character-one": ["place-one", "place-one"]},
            {**self.mapping, "character-one": "place-one"},
            {**self.mapping, "character-one": [1]},
        ]
        for mapping in bad_mappings:
            with self.subTest(mapping=mapping), self.assertRaises(CatalogueError):
                presets.mutate(self.root, "link", 1, mapping=mapping)
            self.assertEqual(self.document, read_json(presets.live_path(self.root)))
        self.assertFalse((self.root / "history").exists())

    def test_revision_conflict_does_not_change_data(self):
        self.link()
        with self.assertRaisesRegex(CatalogueError, "Revision conflict"):
            self.link()
        self.assertEqual(2, presets.validate_document(self.root)["revision"])

    def test_noop_does_not_add_revision(self):
        self.link()
        result = presets.mutate(self.root, "link", 2, mapping=self.mapping)
        self.assertFalse(result["changed"])
        self.assertEqual(2, result["revision"])
        self.assertFalse(presets.revision_path(self.root, 3).exists())

    def test_rollback_restores_original_and_keeps_newer_snapshot(self):
        self.link()
        result = presets.mutate(self.root, "rollback", 2, target_revision=1)
        actual = read_json(presets.live_path(self.root))
        restored = {key: value for key, value in actual.items() if key not in {"revision", "updatedAt"}}
        self.assertEqual(self.document, restored)
        self.assertEqual(3, result["revision"])
        self.assertEqual(0, result["linkedCharacters"])
        self.assertEqual(self.mapping["character-one"],
                         presets.read_record(self.root, 2)["snapshot"]["characters"][0]["placeIds"])
        forward = presets.mutate(self.root, "rollback", 3, target_revision=2)
        self.assertEqual(4, forward["revision"])
        self.assertEqual(2, forward["linkedCharacters"])

    def test_history_corruption_is_rejected(self):
        self.link()
        record = read_json(presets.revision_path(self.root, 1))
        record["snapshot"]["characters"][0]["name"] = "被修改"
        atomic_json(presets.revision_path(self.root, 1), record)
        with self.assertRaisesRegex(CatalogueError, "checksum mismatch"):
            presets.mutate(self.root, "rollback", 2, target_revision=1)
        self.assertEqual(2, presets.validate_document(self.root)["revision"])

    def test_unmanaged_live_change_is_rejected(self):
        self.link()
        actual = read_json(presets.live_path(self.root))
        actual["characters"][0]["name"] = "外部修改"
        atomic_json(presets.live_path(self.root), actual)
        with self.assertRaisesRegex(CatalogueError, "committed checksum"):
            presets.mutate(self.root, "link", 2, mapping=self.mapping)

    def test_existing_hidden_links_validate_and_rollback_but_new_links_reject_them(self):
        self.link()
        catalogue_path = self.root / "data" / "buildings.json"
        catalogue = read_json(catalogue_path)
        catalogue["buildings"][0]["status"] = "hidden"
        atomic_json(catalogue_path, catalogue)
        summary = presets.validate_document(self.root)
        self.assertEqual(1, summary["inactivePlaceAssociations"])
        self.assertEqual(3, summary["placeAssociations"])
        with self.assertRaisesRegex(CatalogueError, "nonvisible"):
            presets.mutate(self.root, "link", 2, mapping=self.mapping)
        presets.mutate(self.root, "rollback", 2, target_revision=1)
        result = presets.mutate(self.root, "rollback", 3, target_revision=2)
        self.assertEqual(4, result["revision"])
        self.assertEqual(1, result["inactivePlaceAssociations"])
        self.assertEqual(3, result["placeAssociations"])

    def test_existing_link_to_removed_place_is_rejected(self):
        self.link()
        catalogue_path = self.root / "data" / "buildings.json"
        catalogue = read_json(catalogue_path)
        catalogue["buildings"] = catalogue["buildings"][1:]
        atomic_json(catalogue_path, catalogue)
        with self.assertRaisesRegex(CatalogueError, "unknown places"):
            presets.validate_document(self.root)

    def test_actual_default_mappings_cover_every_character_and_preserve_content(self):
        current = read_json(presets.live_path(SITE))
        summary = presets.validate_document(SITE, current)
        self.assertEqual(38, summary["characters"])
        self.assertEqual(38, summary["linkedCharacters"])
        self.assertEqual(0, summary["inactivePlaceAssociations"])
        mapping = read_json(SITE / "sources" / "character-place-links.json")
        self.assertEqual(mapping, {character["id"]: character["placeIds"] for character in current["characters"]})
        baseline = presets.read_record(SITE, 1)["snapshot"]
        expected = copy.deepcopy(current)
        for character in expected["characters"]:
            character.pop("placeIds")
        expected["schemaVersion"] = baseline["schemaVersion"]
        expected.pop("revision")
        expected.pop("updatedAt")
        self.assertEqual(baseline, expected)


if __name__ == "__main__":
    unittest.main()

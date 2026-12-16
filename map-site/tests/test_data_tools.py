"""Behavioral integration tests use disposable directories, never live map data."""
from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

SITE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SITE / "scripts"))
import manage
import build as build_tool

spec = importlib.util.spec_from_file_location("map_server", SITE / "server.py")
map_server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(map_server)


class SiteFixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix=".data-test-", dir=SITE / "tests")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        for directory in ("public/photos", "data", "sources", "history", "docs"):
            (self.root / directory).mkdir(parents=True, exist_ok=True)
        (self.root / "public/index.html").write_text("<!doctype html><title>test map</title>", encoding="utf-8")
        (self.root / "public/photos/test.png").write_bytes(b"fixture-image")
        (self.root / "sources/private.json").write_text('{"private":true}', encoding="utf-8")
        (self.root / "history/private.json").write_text('{"private":true}', encoding="utf-8")
        (self.root / "docs/AGENT-UPDATES.md").write_text("Local update instructions", encoding="utf-8")
        self.building = {"id": "notion-001", "name": "Test Hall", "section": "East", "description": "Original full text.",
                         "photos": [{"src": "/photos/test.png", "source": "https://notion.so/original-image"}],
                         "source": "https://notion.so/original-block", "position": {"x": 30, "y": 40},
                         "bounds": [20, 30, 40, 50], "status": "visible", "labelMode": "base",
                         "locationEvidence": {"method": "PSD text layer", "layerId": 7}}
        self.document = {"schemaVersion": 1, "revision": 1, "updatedAt": "2026-10-19T00:00:00Z",
                         "buildings": [self.building]}
        manage.atomic_json(self.root / "data/map.json", {"schemaVersion":1,"width": 100, "height": 80})
        manage.atomic_json(self.root / "data/buildings.json", self.document)

    def live(self):
        return manage.read_json(self.root / "data/buildings.json")


class CatalogueTests(SiteFixture):
    def test_valid_catalogue_and_unmatched_report(self):
        summary = manage.validate_document(self.root)
        self.assertEqual((summary["buildings"], summary["photos"], summary["positioned"]), (1, 1, 1))
        self.document["buildings"][0]["position"] = None
        self.assertEqual(manage.validate_document(self.root, self.document)["unmatchedIds"], ["notion-001"])
        with self.assertRaisesRegex(manage.CatalogueError, "no verified map position"):
            manage.validate_document(self.root, self.document, strict_locations=True)

    def test_bad_patch_is_rejected_without_data_or_history_writes(self):
        original = (self.root / "data/buildings.json").read_bytes()
        for payload in ({"position": {"x": 101, "y": 10}},
                        {"position": {"x": float("nan"), "y": 10}},
                        {"bounds": [10, 20, 5, 30]},
                        {"photos": [{"src": "https://example.com/a.png", "source": "original"}]},
                        {"photos": [{"src": "/photos/missing.png", "source": "original"}]},
                        {"photos": [{"src": "/photos/../test.png", "source": "original"}]},
                        {"id": "changed-id"}, {"positon": {"x": 1, "y": 2}}):
            with self.subTest(payload=payload):
                with self.assertRaises(manage.CatalogueError):
                    manage.mutate(self.root, "update", 1, identity="notion-001", payload=payload)
                self.assertEqual((self.root / "data/buildings.json").read_bytes(), original)
                self.assertEqual(list((self.root / "history").rglob("*.json")), [self.root / "history/private.json"])

    def test_optimistic_conflict_and_stable_id_uniqueness(self):
        manage.mutate(self.root, "update", 1, identity="notion-001", payload={"description": "Changed once."})
        with self.assertRaisesRegex(manage.CatalogueError, "Revision conflict"):
            manage.mutate(self.root, "update", 1, identity="notion-001", payload={"name": "Stale overwrite"})
        with self.assertRaisesRegex(manage.CatalogueError, "already exists"):
            manage.mutate(self.root, "add", 2, payload=self.building)
        self.assertEqual(self.live()["buildings"][0]["description"], "Changed once.")
        self.assertEqual(self.live()["revision"], 2)

    def test_region_overviews_are_not_unmatched_physical_sites(self):
        region = copy.deepcopy(self.building)
        region.update(id="region-001", kind="region", position=None, bounds=None, focusBounds=[0, 0, 100, 80])
        self.document["buildings"].append(region)
        summary = manage.validate_document(self.root, self.document, strict_locations=True)
        self.assertEqual(summary["entries"], 2)
        self.assertEqual(summary["buildings"], 1)
        self.assertEqual(summary["regions"], 1)
        self.assertEqual(summary["regionOverviewsWithoutPoint"], 1)
        self.assertEqual(summary["unmatchedIds"], [])

    def test_all_anchor_and_focus_coordinates_are_checked(self):
        anchor = {"key": "psd-1", "position": {"x": 50, "y": 40}, "bounds": [40, 30, 60, 50], "labelBounds": [50, 50, 60, 60]}
        self.document["buildings"][0]["anchors"] = [copy.deepcopy(anchor)]
        self.assertEqual(manage.validate_document(self.root, self.document)["anchors"], 1)
        invalid_cases = [({"anchors": [dict(anchor, position={"x": -1, "y": 40})]}, "position"),
                         ({"anchors": [dict(anchor, bounds=[40, 30, 150, 50])]}, "bounds"),
                         ({"anchors": [dict(anchor, labelBounds=[50, 70, 60, 90])]}, "labelBounds"),
                         ({"anchors": [anchor, anchor]}, "duplicates"),
                         ({"focusBounds": [0, 0, 101, 80]}, "focusBounds")]
        for patch, expected in invalid_cases:
            candidate = copy.deepcopy(self.document)
            candidate["buildings"][0].update(patch)
            with self.subTest(patch=patch), self.assertRaisesRegex(manage.CatalogueError, expected):
                manage.validate_document(self.root, candidate)

    def test_photo_variants_and_reference_maps_are_checked_and_deduplicated(self):
        self.document["referenceMaps"] = [copy.deepcopy(self.building["photos"][0])]
        self.document["buildings"][0]["photos"][0]["thumbSrc"] = "/photos/test.png"
        summary = manage.validate_document(self.root, self.document)
        self.assertEqual(summary["photos"], 1)
        self.assertEqual(summary["referenceMaps"], 1)
        self.assertEqual(summary["imageVariants"], 1)
        self.document["referenceMaps"][0]["displaySrc"] = "/photos/missing.webp"
        with self.assertRaisesRegex(manage.CatalogueError, r"referenceMaps\[0\].displaySrc"):
            manage.validate_document(self.root, self.document)

    def test_soft_delete_hard_delete_and_monotonic_rollback(self):
        manage.mutate(self.root, "delete", 1, identity="notion-001")
        self.assertEqual(self.live()["buildings"][0]["status"], "hidden")
        manage.mutate(self.root, "delete", 2, identity="notion-001", hard=True)
        self.assertEqual(self.live()["buildings"], [])
        manage.mutate(self.root, "rollback", 3, target_revision=1)
        self.assertEqual(self.live()["revision"], 4)
        self.assertEqual(self.live()["buildings"], self.document["buildings"])
        records = manage.history(self.root)["records"]
        self.assertEqual([record["revision"] for record in records], [1, 2, 3, 4])
        self.assertEqual(records[-1]["event"]["restoredRevision"], 1)
        self.assertTrue((self.root / "public/photos/test.png").exists())

    def test_add_and_field_replacement_keep_full_text_and_metadata(self):
        second = copy.deepcopy(self.building)
        second.update(id="notion-002", position=None, locationEvidence={"method": "unmatched"}, importMetadata={"block": "b2"})
        manage.mutate(self.root, "add", 1, payload=second)
        manage.mutate(self.root, "update", 2, identity="notion-002", payload={"position": {"x": 60, "y": 70}, "description": "第一段\n\n第二段"})
        actual = self.live()["buildings"][1]
        self.assertEqual(actual["position"], {"x": 60, "y": 70})
        self.assertEqual(actual["description"], "第一段\n\n第二段")
        self.assertEqual(actual["importMetadata"], {"block": "b2"})

    def test_uncommitted_record_after_interrupted_write_is_not_history(self):
        real_write = manage.atomic_json
        def interrupt_live(path, value):
            if Path(path) == self.root / "data/buildings.json":
                raise OSError("Simulated crash before live commit")
            return real_write(path, value)
        with mock.patch.object(manage, "atomic_json", side_effect=interrupt_live):
            with self.assertRaisesRegex(OSError, "Simulated crash"):
                manage.mutate(self.root, "update", 1, identity="notion-001", payload={"name": "Not committed"})
        self.assertEqual(self.live(), self.document)
        self.assertEqual([record["revision"] for record in manage.history(self.root)["records"]], [1])
        manage.mutate(self.root, "update", 1, identity="notion-001", payload={"name": "Committed retry"})
        self.assertEqual(manage.read_record(self.root, 2)["snapshot"]["buildings"][0]["name"], "Committed retry")

    def test_history_checksum_detects_tampering(self):
        manage.mutate(self.root, "update", 1, identity="notion-001", payload={"name": "Changed"})
        historic = manage.read_json(manage.revision_path(self.root, 1))
        historic["snapshot"]["buildings"][0]["name"] = "Tampered"
        manage.atomic_json(manage.revision_path(self.root, 1), historic)
        with self.assertRaisesRegex(manage.CatalogueError, "checksum"):
            manage.mutate(self.root, "rollback", 2, target_revision=1)
        self.assertEqual(self.live()["revision"], 2)

    def test_direct_live_edit_is_detected(self):
        manage.mutate(self.root, "update", 1, identity="notion-001", payload={"name": "Managed"})
        direct = self.live()
        direct["buildings"][0]["name"] = "Untracked manual edit"
        manage.atomic_json(self.root / "data/buildings.json", direct)
        with self.assertRaisesRegex(manage.CatalogueError, "outside manage.py"):
            manage.mutate(self.root, "delete", 2, identity="notion-001")

    def test_process_lock_prevents_concurrent_writer(self):
        patch_path = self.root / "patch.json"
        patch_path.write_text('{"name":"Concurrent"}', encoding="utf-8")
        command = [sys.executable, str(SITE / "scripts/manage.py"), "--root", str(self.root),
                   "update", "notion-001", "--file", str(patch_path), "--expected-revision", "1", "--lock-timeout", "0"]
        with manage.CatalogueLock(self.root):
            result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 2)
        self.assertIn("holds the lock", result.stderr)
        self.assertEqual(self.live()["revision"], 1)
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.live()["revision"], 2)


class BuildTests(SiteFixture):
    def test_build_contains_public_site_data_and_one_doc_only(self):
        result = build_tool.build(self.root)
        dist = self.root / "dist"
        self.assertEqual(result["revision"], 1)
        self.assertTrue((dist / "index.html").exists())
        self.assertTrue((dist / "photos/test.png").exists())
        self.assertTrue((dist / "docs/AGENT-UPDATES.md").exists())
        self.assertEqual(manage.read_json(dist / "data/buildings.json"), self.document)
        self.assertFalse((dist / "sources").exists())
        self.assertFalse((dist / "history").exists())
        # Replacement removes stale generated assets without touching source files.
        (dist / "stale.txt").write_text("stale", encoding="utf-8")
        build_tool.build(self.root)
        self.assertFalse((dist / "stale.txt").exists())
        self.assertTrue((self.root / "sources/private.json").exists())

    def test_failed_build_preserves_last_successful_output(self):
        build_tool.build(self.root)
        sentinel = self.root / "dist/keep.txt"
        sentinel.write_text("last successful build", encoding="utf-8")
        (self.root / "public/photos/test.png").unlink()
        with self.assertRaises(manage.CatalogueError):
            build_tool.build(self.root)
        self.assertTrue(sentinel.exists())
        with self.assertRaisesRegex(manage.CatalogueError, "direct child"):
            build_tool.build(self.root, self.root.parent / "outside")


class ServerTests(SiteFixture):
    def setUp(self):
        super().setUp()
        self.server = map_server.make_server(self.root, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        _, token = self.server.accounts.register({"username": "地图回归测试", "password": "map-test-password"}, "fixture")
        original_urlopen = urlopen
        def authenticated_open(request, *args, **kwargs):
            if isinstance(request, str):
                request = Request(request)
            request.add_header("Cookie", "tk_session=" + token)
            return original_urlopen(request, *args, **kwargs)
        patch = mock.patch(__name__ + ".urlopen", side_effect=authenticated_open)
        patch.start()
        self.addCleanup(patch.stop)

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def test_serves_assets_data_and_help_with_fresh_data(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        for route in ("/", "/photos/test.png", "/data/map.json", "/docs/AGENT-UPDATES.md"):
            with self.subTest(route=route), urlopen(self.base + route) as response:
                self.assertEqual(response.status, 200)
        with urlopen(self.base + "/data/buildings.json") as response:
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(json.load(response)["revision"], 1)
        manage.mutate(self.root, "update", 1, identity="notion-001", payload={"name": "Refresh works"})
        with urlopen(self.base + "/data/buildings.json") as response:
            self.assertEqual(json.load(response)["buildings"][0]["name"], "Refresh works")

    def test_webp_head_has_image_mime_independent_of_windows_registry(self):
        (self.root / "public/photos/test.webp").write_bytes(b"RIFF-fixture-webp")
        with urlopen(Request(self.base + "/photos/test.webp", method="HEAD")) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(), "image/webp")
            self.assertEqual(response.read(), b"")

    def test_private_paths_and_directory_traversal_are_not_served(self):
        for route in ("/sources/private.json", "/history/private.json", "/server.py", "/package.json", "/data/",
                      "/data/../sources/private.json", "/%2e%2e/sources/private.json", "/.manage.lock", "/docs/other.md",
                      "/data/%2e%2e/history/private.json", "/photos/", "/photos/%5c..%5csources%5cprivate.json"):
            with self.subTest(route=route):
                with self.assertRaises(HTTPError) as response:
                    urlopen(self.base + route)
                self.assertEqual(response.exception.code, 404)

    def test_all_http_writes_rejected_and_catalogue_unchanged(self):
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            with self.subTest(method=method):
                request = Request(self.base + "/data/buildings.json", method=method, data=b'{"revision":900}')
                with self.assertRaises(HTTPError) as response:
                    urlopen(request)
                self.assertEqual(response.exception.code, 405)
        self.assertEqual(self.live(), self.document)

    def test_built_output_has_the_same_routes(self):
        build_tool.build(self.root)
        for route in ("/", "/photos/test.png", "/data/buildings.json", "/docs/AGENT-UPDATES.md"):
            self.assertIsNotNone(map_server.resolve_request(self.root / "dist", route))
        self.assertIsNone(map_server.resolve_request(self.root / "dist", "/history/private.json"))


if __name__ == "__main__":
    unittest.main()

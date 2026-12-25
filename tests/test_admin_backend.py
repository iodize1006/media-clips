"""Tests for /admin's backend: the speech model line and Remove model,
Hardware acceleration's switch-on test, Keep usage's group.
Run: python3 tools/run_tests.py test_admin_backend"""
import os
import tempfile
import unittest
from unittest import mock

import listen as L
import settings as S
from test_search_api import HAVE_HTTPX, setup_app

H = {"X-Media-Clips": "1"}


class ModelStatus(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="wm-")
        L._verified.clear()

    def snap(self):
        d = os.path.join(self.root, L.MODEL_REPO_DIR, "snapshots", L.MODEL_REVISION)
        os.makedirs(d, exist_ok=True)
        return d

    def test_none_downloading_downloaded(self):
        self.assertEqual(L.model_status(root=self.root)["state"], "none")
        os.makedirs(os.path.join(self.root, L.MODEL_REPO_DIR, "blobs"))
        with open(os.path.join(self.root, L.MODEL_REPO_DIR, "blobs", "partial.incomplete"), "wb") as f:
            f.write(b"x" * 1000)
        st = L.model_status(fetching=True, root=self.root)
        self.assertEqual((st["state"], st["bytes"], st["total"]), ("downloading", 1000, L.MODEL_BYTES))
        d = self.snap()
        with open(os.path.join(d, "model.bin"), "wb") as f:
            f.write(b"weights")
        good = {"model.bin": L.file_sha256(os.path.join(d, "model.bin"))}
        with mock.patch.object(L, "MODEL_SHA256", good):
            self.assertEqual(L.model_status(root=self.root)["state"], "downloaded")

    def shared_layout(self, other_repo=False):
        """huggingface_hub 2.x: the bytes in root/blobs/<2 hex>/<64 hex>, a
        .refs list, the repo's blobs/<etag> a symlink to it, the snapshot's
        model.bin a symlink to that."""
        d = self.snap()
        h = "e69fec6e40a2e2d94f4aa4d57d93cd238f81300502d7d86a9180621d75c2567b"
        store = os.path.join(self.root, "blobs")
        os.makedirs(os.path.join(store, "e6"))
        with open(os.path.join(store, ".huggingface-shared-blobs"), "w") as f:
            f.write("1\n")
        with open(os.path.join(store, "e6", h), "wb") as f:
            f.write(b"w" * 3000)
        refs = []
        for repo in [L.MODEL_REPO_DIR] + (["models--Other--thing"] if other_repo else []):
            rb = os.path.join(self.root, repo, "blobs")
            os.makedirs(rb, exist_ok=True)
            os.symlink(os.path.join("..", "..", "blobs", "e6", h), os.path.join(rb, "etag1"))
            refs.append(f"{repo}/blobs/etag1")
        with open(os.path.join(store, "e6", h + ".refs"), "w") as f:
            f.write("\n".join(refs) + "\n")
        os.symlink(os.path.join("..", "..", "blobs", "etag1"), os.path.join(d, "model.bin"))
        return os.path.join(store, "e6", h), d

    def test_shared_blobs_size_and_remove(self):
        # Deleting only the model's folder would leave its 462 MB in the shared
        # blob store; the size shown is the model's, not the whole folder's.
        blob, d = self.shared_layout()
        os.makedirs(os.path.join(self.root, "py", "faster_whisper"))     # other packages under the root: never touched
        good = {"model.bin": L.file_sha256(os.path.join(d, "model.bin"))}
        with mock.patch.object(L, "MODEL_SHA256", good):
            st = L.model_status(root=self.root)
        self.assertEqual((st["state"], st["bytes"]), ("downloaded", 3000))
        self.assertEqual(L.remove_model(self.root), 3000)
        self.assertFalse(os.path.exists(blob))
        self.assertFalse(L.model_on_disk(self.root))
        self.assertTrue(os.path.isdir(os.path.join(self.root, "py")))

    def test_shared_blob_in_use_elsewhere_stays(self):
        blob, _ = self.shared_layout(other_repo=True)
        self.assertEqual(L.remove_model(self.root), 0)
        self.assertTrue(os.path.exists(blob))

    def test_orphaned_shared_blob_is_swept(self):
        blob, _ = self.shared_layout()
        import shutil
        shutil.rmtree(os.path.join(self.root, L.MODEL_REPO_DIR))        # the folder gone, its shared blob left behind
        self.assertEqual(L.remove_model(self.root), 3000)
        self.assertFalse(os.path.exists(blob))

    def test_mismatch_is_an_error(self):
        d = self.snap()
        with open(os.path.join(d, "model.bin"), "wb") as f:
            f.write(b"tampered")
        st = L.model_status(root=self.root)
        self.assertEqual(st["state"], "error")
        self.assertIn("checksum mismatch", st["error"])

    def test_remove_only_the_model(self):
        self.snap()
        other = os.path.join(self.root, "media-clips.db")
        open(other, "w").close()
        L.remove_model(self.root)
        self.assertFalse(os.path.exists(os.path.join(self.root, L.MODEL_REPO_DIR)))
        self.assertTrue(os.path.exists(other))      # nothing else in the folder goes
        L.remove_model(self.root)                    # gone already: no error


class SettingsShape(unittest.TestCase):
    def test_groups_presets_and_unlimited(self):
        d = {x["key"]: x for x in S.describe()["settings"]}
        self.assertEqual(d["usage_days"]["group"], "diagnostics")
        self.assertTrue(d["usage_days"]["toggle"] and d["hardware_acceleration"]["toggle"] and d["apply_to_owner"]["toggle"])
        self.assertEqual(d["hardware_acceleration"]["label"], "Hardware acceleration")
        self.assertEqual(d["default_max_clip_seconds"]["zero"], "Unlimited")
        self.assertEqual(d["default_confirm_above_seconds"]["zero"], "Never ask")
        self.assertTrue(d["default_max_clip_seconds"]["custom"])
        self.assertFalse(d["quality"]["custom"])           # Encode quality: presets only
        self.assertFalse(d["default_max_height"]["custom"])
        self.assertIn(24, d["temp_clip_expiry_hours"]["presets"])
        self.assertEqual(S._coerce("default_max_clip_seconds", 0), 0)
        self.assertEqual(S._coerce("default_max_temp_clips", 0), 0)


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class AdminRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = setup_app(cls.tmp.name)
        S.DB_PATH = os.path.join(cls.tmp.name, "s.db")
        S._vals = None
        cls.cl = TestClient(cls.app.app, base_url="https://testserver")

    @classmethod
    def tearDownClass(cls):
        cls.app.IW._worker.stop()
        cls.tmp.cleanup()

    def test_hardware_failed_test_switches_off(self):
        S.update({"hardware_acceleration": 1})
        with mock.patch.object(self.app.ASY, "_hw_test", side_effect=RuntimeError("Test decode failed: no va display")):
            d = self.cl.put("/api/admin/hardware", json={"on": True}, headers=H).json()
        self.assertFalse(d["on"])
        self.assertIn("no va display", d["error"])
        self.assertEqual(S.get("hardware_acceleration"), 0)
        with mock.patch.object(self.app.ASY, "_hw_test"):
            d = self.cl.put("/api/admin/hardware", json={"on": True}, headers=H).json()
        self.assertTrue(d["on"])
        self.assertIsNone(d["error"])
        d = self.cl.get("/api/admin/hardware").json()
        self.assertIn("decode", d)
        self.assertIn("encode", d)

    def test_model_line_and_remove(self):
        root = tempfile.mkdtemp(prefix="wm-")
        with mock.patch.object(L, "MODELS_DIR", root), \
                mock.patch.object(L.remove_model, "__defaults__", (root,)), \
                mock.patch.object(L.model_status, "__defaults__", (False, root)):
            d = self.cl.get("/api/admin/index").json()
            self.assertEqual(d["model"]["state"], "none")
            w = self.app.IW._worker
            with mock.patch.object(w, "_match_on", True):
                r = self.cl.delete("/api/admin/index/model", headers=H)
            self.assertEqual(r.status_code, 409)
            with mock.patch.object(w, "_ear", object()):
                r = self.cl.delete("/api/admin/index/model", headers=H)
            self.assertEqual(r.status_code, 409)              # still loaded
            # Switched Off mid-download, the state reads "off" but the fetch
            # is still writing the folder.
            with mock.patch.object(w, "_model_busy", True), mock.patch.dict(w._match, {"state": "off"}):
                r = self.cl.delete("/api/admin/index/model", headers=H)
            self.assertEqual(r.status_code, 409)
            os.makedirs(os.path.join(root, L.MODEL_REPO_DIR))
            r = self.cl.delete("/api/admin/index/model", headers=H)
            self.assertEqual(r.status_code, 200)
            self.assertFalse(os.path.exists(os.path.join(root, L.MODEL_REPO_DIR)))


if __name__ == "__main__":
    unittest.main()

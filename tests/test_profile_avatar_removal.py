import importlib
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

import crypto
import database as db


class ProfileAvatarRemovalTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.previous_db_path = db.DB_PATH
        self.previous_keyfile = crypto.KEYFILE
        self.previous_master_key = crypto._MASTER_KEY
        db.DB_PATH = str(Path(self.temp_dir.name) / "chatconnect.db")
        crypto.KEYFILE = str(Path(self.temp_dir.name) / "chatconnect.key")
        crypto._MASTER_KEY = None
        db.init_db()

        self.app_module = importlib.import_module("app")
        self.app_module.app.config["TESTING"] = True
        ok, error = db.create_user("avatar_owner", "correct-horse-battery", "Avatar Owner")
        if not ok:
            raise AssertionError(error)
        self.user_id = db.authenticate("avatar_owner", "correct-horse-battery")["id"]
        self.session_token = db.create_session(self.user_id)
        self.client = self.app_module.app.test_client()
        self.client.set_cookie("chatconnect_session", self.session_token)
        self.csrf = self.app_module._csrf_for(self.session_token)
        db.update_profile(self.user_id, avatar_data=b"test-avatar")

    def tearDown(self):
        db.DB_PATH = self.previous_db_path
        crypto.KEYFILE = self.previous_keyfile
        crypto._MASTER_KEY = self.previous_master_key
        self.temp_dir.cleanup()

    def test_mobile_profile_tab_renders(self):
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="mobile-profile-screen"', response.data)
        self.assertIn(b'id="mobile-profile-avatar"', response.data)

    def test_chat_header_opens_contact_information_view(self):
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="contact-info-trigger"', response.data)
        self.assertIn(b'id="contact-info-screen"', response.data)
        self.assertIn(b'data-contact-media-tab="media"', response.data)

    def test_contact_search_reports_profile_photo_availability(self):
        ok, error = db.create_user("avatar_peer", "correct-horse-battery", "Avatar Peer")
        if not ok:
            raise AssertionError(error)
        peer_id = db.authenticate("avatar_peer", "correct-horse-battery")["id"]
        response = self.client.get("/api/contacts?q=avatar_peer")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.get_json()[0]["has_avatar"])
        db.update_profile(peer_id, avatar_data=b"test-avatar")

        response = self.client.get("/api/contacts?q=avatar_peer")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()[0]["has_avatar"])

    def test_remove_avatar_clears_only_the_profile_photo(self):
        response = self.client.post(
            "/api/profile",
            data={"remove_avatar": "true"},
            headers={"X-CSRF-Token": self.csrf},
        )

        self.assertEqual(response.status_code, 200)
        profile = db.get_profile(self.user_id)
        self.assertIsNone(profile["avatar_data"])
        self.assertEqual(profile["display_name"], "Avatar Owner")
        self.assertEqual(self.client.get(f"/api/avatar/{self.user_id}").status_code, 404)

    def test_removing_and_uploading_a_photo_together_is_rejected(self):
        response = self.client.post(
            "/api/profile",
            data={
                "remove_avatar": "true",
                "avatar": (BytesIO(b"new-avatar"), "new.png", "image/png"),
            },
            headers={"X-CSRF-Token": self.csrf},
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(db.get_profile(self.user_id)["avatar_data"], b"test-avatar")


if __name__ == "__main__":
    unittest.main()

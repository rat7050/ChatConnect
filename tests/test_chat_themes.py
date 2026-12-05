import importlib
import tempfile
import unittest
from pathlib import Path

import crypto
import database as db


class ConversationThemeTests(unittest.TestCase):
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
        self.owner_id = self._create_user("theme_owner")
        self.peer_id = self._create_user("theme_peer")
        self.client, self.csrf = self._client_for(self.owner_id)

    def tearDown(self):
        db.DB_PATH = self.previous_db_path
        crypto.KEYFILE = self.previous_keyfile
        crypto._MASTER_KEY = self.previous_master_key
        self.temp_dir.cleanup()

    def _create_user(self, username):
        ok, error = db.create_user(username, "correct-horse-battery")
        if not ok:
            raise AssertionError(error)
        return db.authenticate(username, "correct-horse-battery")["id"]

    def _client_for(self, user_id):
        token = db.create_session(user_id)
        client = self.app_module.app.test_client()
        client.set_cookie("chatconnect_session", token)
        return client, self.app_module._csrf_for(token)

    def test_theme_is_persisted_per_user_and_conversation(self):
        endpoint = f"/api/conversations/{self.peer_id}/theme"
        response = self.client.get(endpoint)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["theme_id"], "classic")

        response = self.client.put(
            endpoint,
            json={"theme_id": "love"},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["theme_id"], "love")
        self.assertEqual(self.client.get(endpoint).get_json()["theme_id"], "love")

        peer_client, _ = self._client_for(self.peer_id)
        peer_theme = peer_client.get(f"/api/conversations/{self.owner_id}/theme")
        self.assertEqual(peer_theme.status_code, 200)
        self.assertEqual(peer_theme.get_json()["theme_id"], "classic")

    def test_unknown_theme_is_rejected_without_changing_saved_theme(self):
        endpoint = f"/api/conversations/{self.peer_id}/theme"
        response = self.client.put(
            endpoint,
            json={"theme_id": "unknown"},
            headers={"X-CSRF-Token": self.csrf},
        )

        self.assertEqual(response.status_code, 400)
        response = self.client.put(
            endpoint,
            json=[],
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get(endpoint).get_json()["theme_id"], "classic")


if __name__ == "__main__":
    unittest.main()

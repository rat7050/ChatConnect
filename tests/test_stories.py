import tempfile
import unittest
from pathlib import Path

import crypto
import database as db
import messaging


class StoryTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.previous_db_path = db.DB_PATH
        self.previous_keyfile = crypto.KEYFILE
        self.previous_master_key = crypto._MASTER_KEY
        db.DB_PATH = str(Path(self.temp_dir.name) / "chatconnect.db")
        crypto.KEYFILE = str(Path(self.temp_dir.name) / "chatconnect.key")
        crypto._MASTER_KEY = None
        db.init_db()
        self.owner_id = self._create_user("story_owner")
        self.contact_id = self._create_user("story_contact")
        self.stranger_id = self._create_user("story_stranger")
        self.assertTrue(messaging.send_message(self.owner_id, self.contact_id, "Hello")[0])

    def tearDown(self):
        db.DB_PATH = self.previous_db_path
        crypto.KEYFILE = self.previous_keyfile
        crypto._MASTER_KEY = self.previous_master_key
        self.temp_dir.cleanup()

    @staticmethod
    def _create_user(username):
        ok, error = db.create_user(username, "correct-horse-battery")
        if not ok:
            raise AssertionError(error)
        return db.authenticate(username, "correct-horse-battery")["id"]

    def _upload_story(self, payload=b"fake image bytes", mime="image/jpeg"):
        ok, error, upload_id = messaging.create_story_upload(
            self.owner_id, "moment.jpg", mime, len(payload),
        )
        self.assertTrue(ok, error)
        self.assertEqual(
            messaging.store_story_upload_chunk(self.owner_id, upload_id, 0, payload),
            (True, ""),
        )
        self.assertEqual(messaging.complete_story_upload(self.owner_id, upload_id), (True, ""))
        return messaging.list_stories(self.owner_id)[0]

    def test_story_upload_is_visible_to_contacts_and_media_is_decrypted(self):
        payload = b"private story media"
        story = self._upload_story(payload)

        self.assertEqual(len(messaging.list_stories(self.contact_id)), 1)
        self.assertEqual(messaging.list_stories(self.stranger_id), [])
        self.assertEqual(
            messaging.get_story_media(self.contact_id, story["id"]),
            ("moment.jpg", "image/jpeg", payload),
        )
        self.assertIsNone(messaging.get_story_media(self.stranger_id, story["id"]))
        self.assertEqual(story["file_size"], len(payload))

    def test_expired_story_is_hidden_and_removed(self):
        story = self._upload_story()
        with db.get_conn() as conn:
            conn.execute(
                "UPDATE stories SET expires_at = ? WHERE id = ?",
                ("2000-01-01T00:00:00+00:00", story["id"]),
            )

        self.assertEqual(messaging.list_stories(self.contact_id), [])
        self.assertIsNone(messaging.get_story_media(self.owner_id, story["id"]))
        with db.get_conn() as conn:
            row = conn.execute("SELECT 1 FROM stories WHERE id = ?", (story["id"],)).fetchone()
        self.assertIsNone(row)

    def test_only_supported_images_and_videos_are_accepted(self):
        ok, error, upload_id = messaging.create_story_upload(
            self.owner_id, "document.pdf", "application/pdf", 10,
        )

        self.assertFalse(ok)
        self.assertIsNone(upload_id)
        self.assertIn("Choose a JPG", error)
        video_ok, video_error, video_upload_id = messaging.create_story_upload(
            self.owner_id, "clip.mp4", "video/mp4", 10,
        )
        self.assertTrue(video_ok, video_error)
        messaging.cancel_story_upload(self.owner_id, video_upload_id)

    def test_owner_can_delete_story(self):
        story = self._upload_story()

        self.assertFalse(messaging.delete_story(self.contact_id, story["id"]))
        self.assertTrue(messaging.delete_story(self.owner_id, story["id"]))
        self.assertEqual(messaging.list_stories(self.owner_id), [])


if __name__ == "__main__":
    unittest.main()

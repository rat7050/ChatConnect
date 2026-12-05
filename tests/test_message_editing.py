import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import crypto
import database as db
import messaging


class MessageEditingTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.previous_db_path = db.DB_PATH
        self.previous_keyfile = crypto.KEYFILE
        self.previous_master_key = crypto._MASTER_KEY
        db.DB_PATH = str(Path(self.temp_dir.name) / "chatconnect.db")
        crypto.KEYFILE = str(Path(self.temp_dir.name) / "chatconnect.key")
        crypto._MASTER_KEY = None
        db.init_db()
        self.sender_id = self._create_user("edit_sender")
        self.receiver_id = self._create_user("edit_receiver")
        self.other_id = self._create_user("edit_other")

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

    def _send_text(self):
        self.assertEqual(
            messaging.send_message(self.sender_id, self.receiver_id, "Original text"),
            (True, ""),
        )
        with db.get_conn() as conn:
            return conn.execute(
                "SELECT id, created_at FROM messages WHERE sender_id = ?",
                (self.sender_id,),
            ).fetchone()

    def test_owner_can_edit_text_without_resetting_original_timestamp(self):
        original = self._send_text()

        self.assertEqual(
            messaging.edit_message(self.sender_id, original["id"], "Updated text"),
            (True, ""),
        )

        with db.get_conn() as conn:
            updated = conn.execute(
                "SELECT body, created_at, edited_at FROM messages WHERE id = ?",
                (original["id"],),
            ).fetchone()
        self.assertEqual(updated["created_at"], original["created_at"])
        self.assertIsNotNone(updated["edited_at"])
        self.assertEqual(
            crypto.decrypt_text(updated["body"], self.sender_id, self.receiver_id),
            "Updated text",
        )
        visible = messaging.open_conversation(self.sender_id, self.receiver_id)
        self.assertTrue(visible[0]["can_edit"])
        self.assertIsNotNone(visible[0]["edited_at"])

    def test_edit_is_rejected_after_five_minutes(self):
        original = self._send_text()
        expired_at = (
            datetime.now(timezone.utc) - timedelta(minutes=5, seconds=1)
        ).isoformat(timespec="seconds")
        with db.get_conn() as conn:
            conn.execute(
                "UPDATE messages SET created_at = ? WHERE id = ?",
                (expired_at, original["id"]),
            )

        ok, error = messaging.edit_message(self.sender_id, original["id"], "Too late")

        self.assertFalse(ok)
        self.assertEqual(error, "Messages can only be edited within 5 minutes.")
        visible = messaging.open_conversation(self.sender_id, self.receiver_id)
        self.assertFalse(visible[0]["can_edit"])
        self.assertEqual(visible[0]["body"], "Original text")

    def test_another_user_cannot_edit_the_message(self):
        original = self._send_text()

        ok, error = messaging.edit_message(self.other_id, original["id"], "Not yours")

        self.assertFalse(ok)
        self.assertEqual(error, "You can only edit your own text messages.")

    def test_sticker_cannot_be_edited_as_text(self):
        self.assertEqual(
            messaging.send_sticker(self.sender_id, self.receiver_id, "party"),
            (True, ""),
        )
        with db.get_conn() as conn:
            message_id = conn.execute(
                "SELECT id FROM messages WHERE sender_id = ?",
                (self.sender_id,),
            ).fetchone()["id"]

        ok, error = messaging.edit_message(self.sender_id, message_id, "Not a sticker")

        self.assertFalse(ok)
        self.assertEqual(error, "You can only edit your own text messages.")


if __name__ == "__main__":
    unittest.main()

import tempfile
import unittest
import uuid
from pathlib import Path

import crypto
import database as db
import messaging


class MessageIdempotencyTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.previous_db_path = db.DB_PATH
        self.previous_keyfile = crypto.KEYFILE
        self.previous_master_key = crypto._MASTER_KEY
        db.DB_PATH = str(Path(self.temp_dir.name) / "chatconnect.db")
        crypto.KEYFILE = str(Path(self.temp_dir.name) / "chatconnect.key")
        crypto._MASTER_KEY = None
        db.init_db()
        self.sender_id = self._create_user("retry_sender")
        self.receiver_id = self._create_user("retry_receiver")
        self.other_receiver_id = self._create_user("retry_other")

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

    def test_retry_with_same_id_does_not_duplicate_message(self):
        client_message_id = str(uuid.uuid4())

        self.assertEqual(
            messaging.send_message(
                self.sender_id, self.receiver_id, "Hello",
                client_message_id=client_message_id,
            ),
            (True, ""),
        )
        self.assertEqual(
            messaging.send_message(
                self.sender_id, self.receiver_id, "Hello",
                client_message_id=client_message_id,
            ),
            (True, ""),
        )

        with db.get_conn() as conn:
            messages = conn.execute(
                "SELECT body, receiver_id FROM messages WHERE sender_id = ?",
                (self.sender_id,),
            ).fetchall()
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["receiver_id"], self.receiver_id)
        self.assertEqual(
            crypto.decrypt_text(messages[0]["body"], self.sender_id, self.receiver_id),
            "Hello",
        )

    def test_retry_id_cannot_be_reused_for_another_recipient(self):
        client_message_id = str(uuid.uuid4())
        self.assertTrue(
            messaging.send_message(
                self.sender_id, self.receiver_id, "Hello",
                client_message_id=client_message_id,
            )[0]
        )

        ok, error = messaging.send_message(
            self.sender_id, self.other_receiver_id, "Different chat",
            client_message_id=client_message_id,
        )

        self.assertFalse(ok)
        self.assertEqual(error, "This message ID was already used.")

    def test_invalid_client_message_id_is_rejected(self):
        ok, error = messaging.send_message(
            self.sender_id, self.receiver_id, "Hello", client_message_id="not-a-uuid",
        )

        self.assertFalse(ok)
        self.assertEqual(error, "Invalid message ID.")


if __name__ == "__main__":
    unittest.main()

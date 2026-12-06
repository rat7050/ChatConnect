import copy
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import crypto
import database as db
import firebase_store
import messaging


class _MemoryFirebaseTree:
    """Minimal in-memory Firebase RTDB store implementing firebase_store primitives."""

    def __init__(self):
        self.root = {}
        self._lock = threading.RLock()

    def _split(self, path):
        return [part for part in (path or "").strip("/").split("/") if part]

    def get(self, path, default=None):
        with self._lock:
            node = self.root
            for part in self._split(path):
                if not isinstance(node, dict) or part not in node:
                    return copy.deepcopy(default)
                node = node[part]
            return copy.deepcopy(default) if node is None else copy.deepcopy(node)

    def set_value(self, path, value):
        parts = self._split(path)
        if not parts:
            self.root = {} if value is None else copy.deepcopy(value)
            return
        if value is None:
            self.delete(path)
            return
        node = self.root
        for part in parts[:-1]:
            if not isinstance(node.get(part), dict):
                node[part] = {}
            node = node[part]
        node[parts[-1]] = copy.deepcopy(value)

    def delete(self, path):
        parts = self._split(path)
        if not parts:
            self.root = {}
            return
        node = self.root
        parents = []
        for part in parts[:-1]:
            if not isinstance(node, dict) or part not in node:
                return
            parents.append((node, part))
            node = node[part]
        if isinstance(node, dict):
            node.pop(parts[-1], None)
        for parent, key in reversed(parents):
            if isinstance(parent.get(key), dict) and not parent[key]:
                del parent[key]
            else:
                break

    def update_values(self, values):
        for path, value in (values or {}).items():
            self.set_value(path, value)

    def transaction(self, path, update_function):
        current = self.get(path)
        updated = update_function(current)
        self.set_value(path, updated)
        return updated


class ViewedMessageCleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.previous_db_path = db.DB_PATH
        self.previous_keyfile = crypto.KEYFILE
        self.previous_master_key = crypto._MASTER_KEY
        db.DB_PATH = str(Path(self.temp_dir.name) / "chatconnect.db")
        crypto.KEYFILE = str(Path(self.temp_dir.name) / "chatconnect.key")
        crypto._MASTER_KEY = None
        db.init_db()
        self.alice_id = self._create_sqlite_user("view_alice")
        self.bob_id = self._create_sqlite_user("view_bob")

    def tearDown(self):
        db.DB_PATH = self.previous_db_path
        crypto.KEYFILE = self.previous_keyfile
        crypto._MASTER_KEY = self.previous_master_key
        self.temp_dir.cleanup()

    @staticmethod
    def _create_sqlite_user(username):
        ok, error = db.create_user(username, "correct-horse-battery")
        if not ok:
            raise AssertionError(error)
        return db.authenticate(username, "correct-horse-battery")["id"]

    def test_sqlite_viewed_message_is_deleted_immediately_when_user_leaves(self):
        self.assertEqual(messaging.send_message(self.alice_id, self.bob_id, "Hello Bob"), (True, ""))
        # Alice keeps chat open, Bob opens and views the message
        messaging.open_conversation(self.alice_id, self.bob_id)
        bob_messages = messaging.open_conversation(self.bob_id, self.alice_id)
        self.assertEqual(len(bob_messages), 1)

        # Bob sends a new message that Alice has not viewed yet
        self.assertEqual(messaging.send_message(self.bob_id, self.alice_id, "Unread reply"), (True, ""))
        # Bob leaves the chat while Alice still has it open
        messaging.leave_chat(self.bob_id, self.alice_id)

        with db.get_conn() as conn:
            remaining = conn.execute("SELECT sender_id, viewed_at FROM messages").fetchall()
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["sender_id"], self.bob_id)
        self.assertIsNone(remaining[0]["viewed_at"])

    def test_firebase_viewed_message_is_deleted_immediately_when_user_leaves(self):
        tree = _MemoryFirebaseTree()
        with (
            mock.patch.object(firebase_store, "enabled", return_value=True),
            mock.patch.object(firebase_store, "get", side_effect=tree.get),
            mock.patch.object(firebase_store, "set_value", side_effect=tree.set_value),
            mock.patch.object(firebase_store, "update_values", side_effect=tree.update_values),
            mock.patch.object(firebase_store, "delete", side_effect=tree.delete),
            mock.patch.object(firebase_store, "transaction", side_effect=tree.transaction),
        ):
            self.assertEqual(db.create_user("fb_alice", "correct-horse-battery")[0], True)
            self.assertEqual(db.create_user("fb_bob", "correct-horse-battery")[0], True)
            fb_alice = db.authenticate("fb_alice", "correct-horse-battery")["id"]
            fb_bob = db.authenticate("fb_bob", "correct-horse-battery")["id"]

            self.assertEqual(messaging.send_message(fb_alice, fb_bob, "Secret Firebase note"), (True, ""))
            # Alice keeps chat open, Bob opens and views Alice's message
            messaging.open_conversation(fb_alice, fb_bob)
            bob_messages = messaging.open_conversation(fb_bob, fb_alice)
            self.assertEqual(len(bob_messages), 1)
            viewed_id = bob_messages[0]["id"]
            self.assertEqual(messaging.set_reaction(fb_bob, viewed_id, "❤️"), True)

            # Bob sends an unviewed reply, then Bob leaves the chat while Alice still has it open
            self.assertEqual(messaging.send_message(fb_bob, fb_alice, "Still unread"), (True, ""))
            messaging.leave_chat(fb_bob, fb_alice)

            pair = firebase_store.pair_key(fb_alice, fb_bob)
            stored = tree.get(f"messages/{pair}", {})
            self.assertEqual(len(stored), 1)
            remaining_id, remaining_msg = next(iter(stored.items()))
            self.assertNotEqual(remaining_id, viewed_id)
            self.assertEqual(remaining_msg["sender_id"], fb_bob)
            self.assertIsNone(remaining_msg.get("viewed_at"))
            self.assertIsNone(tree.get(f"message_index/{viewed_id}"))
            self.assertIsNone(tree.get(f"reactions/{viewed_id}"))
            self.assertIsNone(tree.get(f"user_messages/{fb_alice}/{viewed_id}"))
            self.assertIsNone(tree.get(f"user_messages/{fb_bob}/{viewed_id}"))
            self.assertEqual(tree.get("read_receipts", {}), {})

    def test_firebase_list_contacts_sweeps_abandoned_viewed_messages_after_timeout(self):
        tree = _MemoryFirebaseTree()
        with (
            mock.patch.object(firebase_store, "enabled", return_value=True),
            mock.patch.object(firebase_store, "get", side_effect=tree.get),
            mock.patch.object(firebase_store, "set_value", side_effect=tree.set_value),
            mock.patch.object(firebase_store, "update_values", side_effect=tree.update_values),
            mock.patch.object(firebase_store, "delete", side_effect=tree.delete),
            mock.patch.object(firebase_store, "transaction", side_effect=tree.transaction),
        ):
            db.create_user("fb_user1", "correct-horse-battery")
            db.create_user("fb_user2", "correct-horse-battery")
            u1 = db.authenticate("fb_user1", "correct-horse-battery")["id"]
            u2 = db.authenticate("fb_user2", "correct-horse-battery")["id"]

            self.assertEqual(messaging.send_message(u1, u2, "Ephemeral msg"), (True, ""))
            messaging.open_conversation(u2, u1)

            # Simulate abrupt disconnect (no leave_chat) whose presence expired
            tree.set_value(
                "presence/" + u2,
                {"peer_id": u1, "last_seen": time.time() - messaging.PRESENCE_TIMEOUT - 5},
            )
            contacts = messaging.list_contacts(u1)
            self.assertEqual(len(contacts), 1)
            self.assertEqual(contacts[0]["last_preview"], "")
            pair = firebase_store.pair_key(u1, u2)
            self.assertEqual(tree.get(f"messages/{pair}", {}), {})

    def test_firebase_contacts_deliver_reactions_and_leave_all_chats(self):
        tree = _MemoryFirebaseTree()
        with (
            mock.patch.object(firebase_store, "enabled", return_value=True),
            mock.patch.object(firebase_store, "get", side_effect=tree.get),
            mock.patch.object(firebase_store, "set_value", side_effect=tree.set_value),
            mock.patch.object(firebase_store, "update_values", side_effect=tree.update_values),
            mock.patch.object(firebase_store, "delete", side_effect=tree.delete),
            mock.patch.object(firebase_store, "transaction", side_effect=tree.transaction),
        ):
            db.create_user("fb_d1", "correct-horse-battery")
            db.create_user("fb_d2", "correct-horse-battery")
            u1 = db.authenticate("fb_d1", "correct-horse-battery")["id"]
            u2 = db.authenticate("fb_d2", "correct-horse-battery")["id"]

            self.assertEqual(messaging.send_message(u1, u2, "Ping"), (True, ""))
            contacts = messaging.list_contacts(u2, deliver=True)
            self.assertEqual(len(contacts), 1)
            self.assertEqual(contacts[0]["unread"], 1)

            msgs = messaging.open_conversation(u2, u1)
            self.assertEqual(len(msgs), 1)
            self.assertEqual(msgs[0]["status"], "delivered")
            self.assertIsNotNone(msgs[0]["viewed_at"])

            self.assertTrue(messaging.set_reaction(u2, msgs[0]["id"], "👍"))
            reactions = messaging.get_reactions([msgs[0]["id"]])
            self.assertEqual(reactions[msgs[0]["id"]]["counts"], {"👍": 1})

            messaging.leave_all_chats(u2)
            pair = firebase_store.pair_key(u1, u2)
            self.assertEqual(tree.get(f"messages/{pair}", {}), {})
            self.assertEqual(tree.get("reactions", {}), {})


if __name__ == "__main__":
    unittest.main()

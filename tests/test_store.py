from __future__ import annotations

import stat
import tempfile
import unittest
from pathlib import Path

from xredeem.store import SessionStore


class SessionStoreTests(unittest.TestCase):
    def test_roundtrip_and_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "session.json"
            store = SessionStore(path)
            store.save({"epic": {"account_id": "acc"}})

            self.assertTrue(path.is_file())
            mode = stat.S_IMODE(path.stat().st_mode)
            self.assertEqual(mode & 0o077, 0, f"insecure mode {oct(mode)}")
            self.assertEqual(store.load()["epic"]["account_id"], "acc")

    def test_missing_file_is_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(SessionStore(Path(tmp) / "none.json").load(), {})

    def test_update_merges_sections(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp) / "session.json")
            store.save({"epic": {"account_id": "acc", "client": "x"}})
            store.update(epic={"client": "y"}, xbox={"gamertag": "gt"})
            data = store.load()
            self.assertEqual(data["epic"], {"account_id": "acc", "client": "y"})
            self.assertEqual(data["xbox"]["gamertag"], "gt")

    def test_update_none_removes_section(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp) / "session.json")
            store.save({"epic": {"account_id": "acc"}, "xbox": {"a": 1}})
            store.update(xbox=None)
            self.assertNotIn("xbox", store.load())

    def test_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp) / "session.json")
            store.save({"a": 1})
            store.clear()
            self.assertFalse(store.exists())

    def test_invalid_json_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(Exception):
                SessionStore(path).load()


if __name__ == "__main__":
    unittest.main()

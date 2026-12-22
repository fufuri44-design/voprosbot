import tempfile
import unittest
from pathlib import Path

from database import Database


class DatabaseTribuneTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "questions.db"))
        await self.db.init()

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_question_lifecycle_and_duplicate_guard(self):
        qid = await self.db.add_question(101, "Test_Nick", False, "Проверочный вопрос?")
        self.assertGreater(qid, 0)
        with self.assertRaises(RuntimeError):
            await self.db.add_question(101, "Test_Nick", False, "Второй вопрос?")
        self.assertTrue(await self.db.publish(qid))
        self.assertEqual(await self.db.mark_read(qid, 9001), 101)
        stats = await self.db.get_stats()
        self.assertEqual(stats["reviewed"], 1)
        self.assertEqual(stats["pending"], 0)

    async def test_block_expires_with_next_tribune(self):
        qid = await self.db.add_question(202, "Blocked_User", False, "Вопрос для проверки блокировки?")
        self.assertEqual(await self.db.block_user(qid, 9001), 202)
        active = await self.db.get_active_tribune()
        self.assertTrue(await self.db.is_blocked(202, active["id"]))
        with self.assertRaises(PermissionError):
            await self.db.add_question(202, "Blocked_User", False, "Ещё один вопрос?")
        self.assertIsNotNone(await self.db.close_tribune())
        tid = await self.db.create_tribune("Следующая трибуна")
        opened, result = await self.db.open_tribune()
        self.assertTrue(opened)
        self.assertEqual(result, tid)
        self.assertFalse(await self.db.is_blocked(202, tid))
        self.assertGreater(await self.db.add_question(202, "Blocked_User", False, "Новый вопрос на новой трибуне?"), 0)

    async def test_closing_tribune_finalizes_waiting_questions(self):
        qid = await self.db.add_question(303, "Waiting_User", False, "Вопрос до закрытия трибуны?")
        closed = await self.db.close_tribune()
        self.assertEqual(closed, [(303, "pending")])
        row = await self.db.get_question(qid)
        self.assertEqual(row[5], "rejected")
        stats = await self.db.get_stats()
        self.assertEqual(stats["reviewed"], 1)
        self.assertEqual(stats["pending"], 0)
        state = await self.db.get_site_state()
        self.assertFalse(state["tribune_open"])
        self.assertEqual(state["mode"], "closed")


if __name__ == "__main__":
    unittest.main()

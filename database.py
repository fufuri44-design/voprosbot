import aiosqlite
from datetime import datetime, timezone
from pathlib import Path

class Database:
    def __init__(self, path="questions.db"):
        self.path = path

    async def init(self):
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.path) as db:
            await db.execute("""
                CREATE TABLE IF NOT EXISTS questions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    sender_name TEXT,
                    anonymous INTEGER NOT NULL DEFAULT 0,
                    question TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL
                )
            """)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS site_state (
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    mode TEXT NOT NULL DEFAULT 'wait',
                    headline TEXT,
                    current_question_id INTEGER
                )
            """)
            await db.execute("""
                INSERT OR IGNORE INTO site_state(id, mode, headline, current_question_id)
                VALUES(1, 'wait', 'Ожидаем открытие просмотра', NULL)
            """)
            await db.commit()

    async def add_question(self, user_id, sender_name, anonymous, question):
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute(
                "INSERT INTO questions(user_id,sender_name,anonymous,question,status,created_at) VALUES(?,?,?,?,?,?)",
                (user_id, sender_name, int(anonymous), question, "pending",
                 datetime.now(timezone.utc).isoformat())
            )
            await db.commit()
            return cur.lastrowid

    async def get_pending(self):
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute(
                "SELECT id, CASE WHEN anonymous=1 THEN 'Анонимно' ELSE sender_name END, question, created_at "
                "FROM questions WHERE status='pending' ORDER BY id ASC"
            )
            return await cur.fetchall()

    async def get_question(self, qid):
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute(
                "SELECT id, CASE WHEN anonymous=1 THEN 'Анонимный вопрос' ELSE sender_name END, "
                "question, created_at, status FROM questions WHERE id=?", (qid,)
            )
            return await cur.fetchone()

    async def publish(self, qid):
        async with aiosqlite.connect(self.path) as db:
            # Одновременно на сайте может быть только один активный вопрос.
            cur = await db.execute(
                "SELECT current_question_id, mode FROM site_state WHERE id=1"
            )
            site = await cur.fetchone()
            if site and site[0] is not None and site[1] == "question":
                return False
            cur = await db.execute("SELECT status FROM questions WHERE id=?", (qid,))
            row = await cur.fetchone()
            if not row or row[0] != "pending":
                return False
            await db.execute("UPDATE questions SET status='published' WHERE id=?", (qid,))
            await db.execute(
                "UPDATE site_state SET mode='question', headline=NULL, current_question_id=? WHERE id=1",
                (qid,)
            )
            await db.commit()
            return True

    async def reject(self, qid):
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute("UPDATE questions SET status='rejected' WHERE id=? AND status='pending'", (qid,))
            await db.commit()
            return cur.rowcount > 0

    async def mark_read(self, qid):
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute("UPDATE questions SET status='read' WHERE id=? AND status='published'", (qid,))
            if cur.rowcount:
                await db.execute(
                    "UPDATE site_state SET mode='next', headline='Ждём следующий вопрос..', current_question_id=NULL WHERE id=1"
                )
            await db.commit()
            return cur.rowcount > 0

    async def unpublish(self, qid):
        async with aiosqlite.connect(self.path) as db:
            await db.execute("UPDATE questions SET status='pending' WHERE id=? AND status='published'", (qid,))
            await db.execute(
                "UPDATE site_state SET mode='next', headline='Ждём следующий вопрос..', current_question_id=NULL WHERE id=1"
            )
            await db.commit()

    async def set_site_mode(self, mode):
        headline = "Ожидаем открытие просмотра" if mode == "wait" else "Ждём следующий вопрос.."
        async with aiosqlite.connect(self.path) as db:
            # Если администратор вручную меняет экран, текущий вопрос возвращается в очередь.
            await db.execute(
                "UPDATE questions SET status='pending' WHERE status='published'"
            )
            await db.execute(
                "UPDATE site_state SET mode=?, headline=?, current_question_id=NULL WHERE id=1",
                (mode, headline)
            )
            await db.commit()

    async def set_custom_headline(self, headline):
        async with aiosqlite.connect(self.path) as db:
            await db.execute(
                "UPDATE site_state SET mode='custom', headline=?, current_question_id=NULL WHERE id=1",
                (headline,)
            )
            await db.commit()

    async def clear_current(self):
        await self.set_site_mode("next")

    async def get_site_state(self):
        async with aiosqlite.connect(self.path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT mode, headline, current_question_id FROM site_state WHERE id=1"
            )
            state = dict(await cur.fetchone())
            if state["current_question_id"]:
                q = await self.get_question(state["current_question_id"])
                state["question"] = q[2] if q else None
                state["sender"] = "Анонимный вопрос" if q and q[1] == "Анонимный вопрос" else (q[1] if q else None)
            else:
                state["question"] = None
                state["sender"] = None
            return state

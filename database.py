import aiosqlite
from datetime import datetime, timezone
from pathlib import Path


def now_iso():
    return datetime.now(timezone.utc).isoformat()


class Database:
    def __init__(self, path="questions.db"):
        self.path = path

    async def init(self):
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.path) as db:
            await db.execute("PRAGMA foreign_keys=ON")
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
                CREATE TABLE IF NOT EXISTS tribunes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'draft',
                    created_at TEXT NOT NULL,
                    opened_at TEXT,
                    closed_at TEXT
                )
            """)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS moderation_actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tribune_id INTEGER NOT NULL,
                    question_id INTEGER,
                    user_id INTEGER,
                    moderator_id INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    comment TEXT,
                    created_at TEXT NOT NULL
                )
            """)
            columns = {row[1] for row in await (await db.execute("PRAGMA table_info(questions)")).fetchall()}
            for name, declaration in (
                ("tribune_id", "INTEGER"),
                ("review_comment", "TEXT"),
                ("reviewed_at", "TEXT"),
            ):
                if name not in columns:
                    await db.execute(f"ALTER TABLE questions ADD COLUMN {name} {declaration}")
            site_columns = {row[1] for row in await (await db.execute("PRAGMA table_info(site_state)")).fetchall()}
            if "tribune_id" not in site_columns:
                await db.execute("ALTER TABLE site_state ADD COLUMN tribune_id INTEGER")
            await db.execute("""
                INSERT OR IGNORE INTO site_state(id, mode, headline, current_question_id)
                VALUES(1, 'wait', 'Ожидаем открытие трибуны', NULL)
            """)
            tribune = await (await db.execute("SELECT id FROM tribunes ORDER BY id DESC LIMIT 1")).fetchone()
            if not tribune:
                cur = await db.execute(
                    "INSERT INTO tribunes(title,status,created_at,opened_at) VALUES(?,?,?,?)",
                    ("Первая трибуна", "open", now_iso(), now_iso())
                )
                tribune_id = cur.lastrowid
            else:
                tribune_id = tribune[0]
            await db.execute("UPDATE questions SET tribune_id=? WHERE tribune_id IS NULL", (tribune_id,))
            await db.execute("UPDATE site_state SET tribune_id=? WHERE id=1 AND tribune_id IS NULL", (tribune_id,))
            await db.execute("CREATE INDEX IF NOT EXISTS idx_questions_tribune_status ON questions(tribune_id,status)")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_questions_user_status ON questions(user_id,status)")
            await db.commit()

    async def get_active_tribune(self):
        async with aiosqlite.connect(self.path) as db:
            db.row_factory = aiosqlite.Row
            row = await (await db.execute(
                "SELECT * FROM tribunes WHERE status='open' ORDER BY id DESC LIMIT 1"
            )).fetchone()
            return dict(row) if row else None

    async def list_tribunes(self, limit=10):
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute(
                "SELECT id,title,status,created_at,opened_at,closed_at FROM tribunes ORDER BY id DESC LIMIT ?",
                (limit,)
            )
            return await cur.fetchall()

    async def create_tribune(self, title):
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute(
                "INSERT INTO tribunes(title,status,created_at) VALUES(?,?,?)",
                (title[:100], "draft", now_iso())
            )
            await db.commit()
            return cur.lastrowid

    async def open_tribune(self):
        async with aiosqlite.connect(self.path) as db:
            active = await (await db.execute("SELECT id FROM tribunes WHERE status='open' LIMIT 1")).fetchone()
            if active:
                return False, "Сначала закройте текущую трибуну."
            draft = await (await db.execute(
                "SELECT id FROM tribunes WHERE status='draft' ORDER BY id DESC LIMIT 1"
            )).fetchone()
            if not draft:
                return False, "Сначала создайте новую трибуну."
            tid = draft[0]
            await db.execute(
                "UPDATE tribunes SET status='open',opened_at=? WHERE id=?",
                (now_iso(), tid)
            )
            await db.execute(
                "UPDATE site_state SET tribune_id=?,mode='wait',headline='Ожидаем вопросы',current_question_id=NULL WHERE id=1",
                (tid,)
            )
            await db.commit()
            return True, tid

    async def close_tribune(self):
        async with aiosqlite.connect(self.path) as db:
            row = await (await db.execute("SELECT id FROM tribunes WHERE status='open' ORDER BY id DESC LIMIT 1")).fetchone()
            if not row:
                return None
            tid = row[0]
            unresolved = await (await db.execute(
                "SELECT user_id,status FROM questions WHERE tribune_id=? AND status IN ('pending','published')",
                (tid,)
            )).fetchall()
            stamp = now_iso()
            # At closure, the remaining queue is finalized instead of being stranded forever.
            await db.execute(
                "UPDATE questions SET status='rejected',review_comment='Трибуна завершена до рассмотрения вопроса.',reviewed_at=? WHERE tribune_id=? AND status='pending'",
                (stamp, tid)
            )
            await db.execute(
                "UPDATE questions SET status='read',reviewed_at=? WHERE tribune_id=? AND status='published'",
                (stamp, tid)
            )
            await db.execute(
                "UPDATE tribunes SET status='closed',closed_at=? WHERE id=?",
                (stamp, tid)
            )
            await db.execute(
                "UPDATE site_state SET mode='closed',headline='Приём вопросов завершён',current_question_id=NULL WHERE id=1"
            )
            await db.commit()
            return unresolved

    async def is_blocked(self, user_id, tribune_id=None):
        if tribune_id is None:
            active = await self.get_active_tribune()
            if not active:
                return False
            tribune_id = active["id"]
        async with aiosqlite.connect(self.path) as db:
            row = await (await db.execute(
                "SELECT 1 FROM moderation_actions WHERE tribune_id=? AND user_id=? AND action='block' LIMIT 1",
                (tribune_id, user_id)
            )).fetchone()
            return row is not None

    async def has_unresolved_question(self, user_id, tribune_id):
        async with aiosqlite.connect(self.path) as db:
            row = await (await db.execute(
                "SELECT 1 FROM questions WHERE user_id=? AND tribune_id=? AND status IN ('pending','published') LIMIT 1",
                (user_id, tribune_id)
            )).fetchone()
            return row is not None

    async def add_question(self, user_id, sender_name, anonymous, question):
        # Serialize submissions so rapid double taps cannot create duplicate pending questions.
        async with aiosqlite.connect(self.path) as db:
            await db.execute("BEGIN IMMEDIATE")
            active = await (await db.execute(
                "SELECT id FROM tribunes WHERE status='open' ORDER BY id DESC LIMIT 1"
            )).fetchone()
            if not active:
                await db.rollback()
                raise ValueError("Приём вопросов сейчас закрыт.")
            tribune_id = active[0]
            blocked = await (await db.execute(
                "SELECT 1 FROM moderation_actions WHERE tribune_id=? AND user_id=? AND action='block' LIMIT 1",
                (tribune_id, user_id)
            )).fetchone()
            if blocked:
                await db.rollback()
                raise PermissionError("Вам ограничен доступ к вопросам на данной трибуне.")
            unresolved = await (await db.execute(
                "SELECT 1 FROM questions WHERE user_id=? AND tribune_id=? AND status IN ('pending','published') LIMIT 1",
                (user_id, tribune_id)
            )).fetchone()
            if unresolved:
                await db.rollback()
                raise RuntimeError("У вас уже есть вопрос, который ожидает рассмотрения.")
            cur = await db.execute(
                """INSERT INTO questions
                (user_id,sender_name,anonymous,question,status,created_at,tribune_id)
                VALUES(?,?,?,?,?,?,?)""",
                (user_id, sender_name, int(anonymous), question, "pending", now_iso(), tribune_id)
            )
            await db.commit()
            return cur.lastrowid

    async def get_pending(self, tribune_id=None):
        if tribune_id is None:
            active = await self.get_active_tribune()
            if not active:
                return []
            tribune_id = active["id"]
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute(
                """SELECT id, CASE WHEN anonymous=1 THEN 'Анонимно' ELSE sender_name END,
                question, created_at FROM questions
                WHERE status='pending' AND tribune_id=? ORDER BY id ASC""",
                (tribune_id,)
            )
            return await cur.fetchall()

    async def get_question(self, qid):
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute(
                """SELECT id,user_id,
                CASE WHEN anonymous=1 THEN 'Анонимный вопрос' ELSE sender_name END,
                question,created_at,status,tribune_id,review_comment
                FROM questions WHERE id=?""", (qid,)
            )
            return await cur.fetchone()

    async def publish(self, qid):
        async with aiosqlite.connect(self.path) as db:
            site = await (await db.execute(
                "SELECT current_question_id,mode,tribune_id FROM site_state WHERE id=1"
            )).fetchone()
            if not site or site[0] is not None and site[1] == "question":
                return False
            cur = await db.execute(
                "UPDATE questions SET status='published' WHERE id=? AND status='pending' AND tribune_id=?",
                (qid, site[2])
            )
            if cur.rowcount != 1:
                return False
            await db.execute(
                "UPDATE site_state SET mode='question',headline=NULL,current_question_id=? WHERE id=1",
                (qid,)
            )
            await db.commit()
            return True

    async def reject(self, qid, moderator_id, comment=""):
        async with aiosqlite.connect(self.path) as db:
            row = await (await db.execute(
                "SELECT user_id,tribune_id FROM questions WHERE id=? AND status='pending'", (qid,)
            )).fetchone()
            if not row:
                return None
            user_id, tid = row
            cur = await db.execute(
                "UPDATE questions SET status='rejected',review_comment=?,reviewed_at=? WHERE id=? AND status='pending'",
                (comment, now_iso(), qid)
            )
            if cur.rowcount != 1:
                return None
            await db.execute(
                """INSERT INTO moderation_actions
                (tribune_id,question_id,user_id,moderator_id,action,comment,created_at)
                VALUES(?,?,?,?,?,?,?)""",
                (tid, qid, user_id, moderator_id, "reject", comment, now_iso())
            )
            await db.commit()
            return user_id

    async def block_user(self, qid, moderator_id):
        async with aiosqlite.connect(self.path) as db:
            row = await (await db.execute(
                "SELECT user_id,tribune_id FROM questions WHERE id=? AND status='pending'", (qid,)
            )).fetchone()
            if not row:
                return None
            user_id, tid = row
            await db.execute(
                "INSERT INTO moderation_actions(tribune_id,question_id,user_id,moderator_id,action,created_at) VALUES(?,?,?,?,?,?)",
                (tid, qid, user_id, moderator_id, "block", now_iso())
            )
            await db.execute(
                "UPDATE questions SET status='rejected',review_comment='Доступ ограничен на эту трибуну',reviewed_at=? WHERE id=?",
                (now_iso(), qid)
            )
            await db.execute(
                "INSERT INTO moderation_actions(tribune_id,question_id,user_id,moderator_id,action,created_at) VALUES(?,?,?,?,?,?)",
                (tid, qid, user_id, moderator_id, "reject", now_iso())
            )
            await db.commit()
            return user_id

    async def mark_read(self, qid, moderator_id=None):
        async with aiosqlite.connect(self.path) as db:
            row = await (await db.execute(
                "SELECT user_id,tribune_id FROM questions WHERE id=? AND status='published'", (qid,)
            )).fetchone()
            if not row:
                return None
            user_id, tid = row
            await db.execute(
                "UPDATE questions SET status='read',reviewed_at=? WHERE id=?",
                (now_iso(), qid)
            )
            await db.execute(
                "UPDATE site_state SET mode='next',headline='Ждём следующий вопрос',current_question_id=NULL WHERE id=1 AND current_question_id=?",
                (qid,)
            )
            if moderator_id:
                await db.execute(
                    "INSERT INTO moderation_actions(tribune_id,question_id,user_id,moderator_id,action,created_at) VALUES(?,?,?,?,?,?)",
                    (tid, qid, user_id, moderator_id, "read", now_iso())
                )
            await db.commit()
            return user_id

    async def unpublish(self, qid):
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute(
                "UPDATE questions SET status='pending' WHERE id=? AND status='published'", (qid,)
            )
            if cur.rowcount:
                await db.execute(
                    "UPDATE site_state SET mode='next',headline='Ждём следующий вопрос',current_question_id=NULL WHERE id=1 AND current_question_id=?",
                    (qid,)
                )
            await db.commit()
            return cur.rowcount > 0

    async def set_site_mode(self, mode):
        headline = "Ожидаем вопросы" if mode == "wait" else "Ждём следующий вопрос"
        async with aiosqlite.connect(self.path) as db:
            await db.execute(
                "UPDATE questions SET status='pending' WHERE status='published' AND tribune_id=(SELECT tribune_id FROM site_state WHERE id=1)"
            )
            await db.execute(
                "UPDATE site_state SET mode=?,headline=?,current_question_id=NULL WHERE id=1",
                (mode, headline)
            )
            await db.commit()

    async def set_custom_headline(self, headline):
        async with aiosqlite.connect(self.path) as db:
            await db.execute(
                "UPDATE site_state SET mode='custom',headline=?,current_question_id=NULL WHERE id=1",
                (headline,)
            )
            await db.commit()

    async def clear_current(self):
        await self.set_site_mode("next")

    async def get_stats(self, tribune_id=None):
        if tribune_id is None:
            active = await self.get_active_tribune()
            if active:
                tribune_id = active["id"]
            else:
                async with aiosqlite.connect(self.path) as db:
                    row = await (await db.execute("SELECT tribune_id FROM site_state WHERE id=1")).fetchone()
                    tribune_id = row[0] if row else None
        if tribune_id is None:
            return {"reviewed": 0, "pending": 0}
        async with aiosqlite.connect(self.path) as db:
            row = await (await db.execute(
                """SELECT
                SUM(CASE WHEN status IN ('read','rejected') THEN 1 ELSE 0 END),
                SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END)
                FROM questions WHERE tribune_id=?""", (tribune_id,)
            )).fetchone()
            return {"reviewed": row[0] or 0, "pending": row[1] or 0}

    async def get_site_state(self):
        async with aiosqlite.connect(self.path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                """SELECT mode,headline,current_question_id,tribune_id
                FROM site_state WHERE id=1"""
            )
            row = await cur.fetchone()
            state = dict(row) if row else {"mode": "closed", "headline": "Приём вопросов закрыт", "current_question_id": None, "tribune_id": None}
            if state["current_question_id"]:
                q = await self.get_question(state["current_question_id"])
                state["question"] = q[3] if q else None
                state["sender"] = q[2] if q else None
            else:
                state["question"] = None
                state["sender"] = None
            state["stats"] = await self.get_stats(state.get("tribune_id"))
            active = await self.get_active_tribune()
            state["tribune_open"] = bool(active)
            return state

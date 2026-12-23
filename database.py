import aiosqlite
from datetime import datetime, timezone
from pathlib import Path

def now():
    return datetime.now(timezone.utc).isoformat()

class Database:
    def __init__(self, path="questions.db"):
        self.path = path

    async def init(self):
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.path) as db:
            await db.execute("""CREATE TABLE IF NOT EXISTS user_registry (
                user_id INTEGER PRIMARY KEY, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL)""")
            await db.execute("""CREATE TABLE IF NOT EXISTS questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
                sender_name TEXT, anonymous INTEGER NOT NULL DEFAULT 0,
                question TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL)""")
            await db.execute("""CREATE TABLE IF NOT EXISTS site_state (
                id INTEGER PRIMARY KEY CHECK(id=1), mode TEXT NOT NULL DEFAULT 'wait',
                headline TEXT, current_question_id INTEGER)""")
            site_cols = {r[1] for r in await (await db.execute("PRAGMA table_info(site_state)")).fetchall()}
            if "theme" not in site_cols:
                await db.execute("ALTER TABLE site_state ADD COLUMN theme TEXT NOT NULL DEFAULT 'standard'")
            await db.execute("""CREATE TABLE IF NOT EXISTS tribunes (
                id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active', intake_open INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL, closed_at TEXT, archived_at TEXT)""")
            await db.execute("""CREATE TABLE IF NOT EXISTS user_blocks (
                user_id INTEGER NOT NULL, tribune_id INTEGER NOT NULL, created_at TEXT NOT NULL,
                PRIMARY KEY(user_id,tribune_id))""")
            cols = {r[1] for r in await (await db.execute("PRAGMA table_info(questions)")).fetchall()}
            if "tribune_id" not in cols:
                await db.execute("ALTER TABLE questions ADD COLUMN tribune_id INTEGER")
            if "rejection_reason" not in cols:
                await db.execute("ALTER TABLE questions ADD COLUMN rejection_reason TEXT")
            if "is_test" not in cols:
                await db.execute("ALTER TABLE questions ADD COLUMN is_test INTEGER NOT NULL DEFAULT 0")
            await db.execute("""CREATE TABLE IF NOT EXISTS moderator_messages (
                question_id INTEGER NOT NULL, chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
                PRIMARY KEY(question_id,chat_id,message_id))""")
            await db.execute("""CREATE TABLE IF NOT EXISTS action_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT, question_id INTEGER, tribune_id INTEGER,
                actor_id INTEGER NOT NULL, action TEXT NOT NULL, details TEXT,
                created_at TEXT NOT NULL)""")
            await db.execute("INSERT OR IGNORE INTO site_state(id,mode,headline,current_question_id) VALUES(1,'wait','Ожидаем открытие просмотра',NULL)")
            row = await (await db.execute("SELECT id FROM tribunes WHERE status='active' ORDER BY id DESC LIMIT 1")).fetchone()
            if not row:
                cur = await db.execute("INSERT INTO tribunes(title,status,intake_open,created_at) VALUES('Трибуна #1','active',1,?)", (now(),))
                tid = cur.lastrowid
            else:
                tid = row[0]
            await db.execute("UPDATE questions SET tribune_id=? WHERE tribune_id IS NULL", (tid,))
            await db.execute(
                "INSERT OR IGNORE INTO user_registry(user_id,first_seen,last_seen) "
                "SELECT user_id,MIN(created_at),MAX(created_at) FROM questions WHERE is_test=0 GROUP BY user_id"
            )
            await db.commit()

    async def register_user(self, user_id):
        stamp = now()
        async with aiosqlite.connect(self.path) as db:
            await db.execute(
                "INSERT INTO user_registry(user_id,first_seen,last_seen) VALUES(?,?,?) "
                "ON CONFLICT(user_id) DO UPDATE SET last_seen=excluded.last_seen",
                (user_id, stamp, stamp)
            )
            await db.commit()

    async def get_bstat(self, active_since):
        async with aiosqlite.connect(self.path) as db:
            total_users = (await (await db.execute("SELECT COUNT(*) FROM user_registry")).fetchone())[0]
            active_users = (await (await db.execute("SELECT COUNT(*) FROM user_registry WHERE last_seen>=?", (active_since,))).fetchone())[0]
            submitters = (await (await db.execute("SELECT COUNT(DISTINCT user_id) FROM questions WHERE is_test=0")).fetchone())[0]
            total_questions = (await (await db.execute("SELECT COUNT(*) FROM questions WHERE is_test=0")).fetchone())[0]
            pending = (await (await db.execute("SELECT COUNT(*) FROM questions WHERE is_test=0 AND status='pending'")).fetchone())[0]
            last = await (await db.execute(
                "SELECT id,title,COALESCE(archived_at,closed_at,created_at) FROM tribunes "
                "WHERE status!='active' ORDER BY COALESCE(archived_at,closed_at,created_at) DESC,id DESC LIMIT 1"
            )).fetchone()
            if not last:
                last = await (await db.execute(
                    "SELECT id,title,created_at FROM tribunes ORDER BY id DESC LIMIT 1"
                )).fetchone()
            last_count = 0
            if last:
                last_count = (await (await db.execute(
                    "SELECT COUNT(*) FROM questions WHERE tribune_id=? AND is_test=0", (last[0],)
                )).fetchone())[0]
            tribune_count = (await (await db.execute("SELECT COUNT(*) FROM tribunes")).fetchone())[0]
            average_questions = round(total_questions / tribune_count, 1) if tribune_count else 0
            return {
                "total_users": total_users, "active_users": active_users,
                "submitters": submitters, "total_questions": total_questions,
                "pending": pending, "last_tribune": last, "last_count": last_count,
                "tribune_count": tribune_count, "average_questions": average_questions
            }

    async def get_broadcast_user_ids(self):
        async with aiosqlite.connect(self.path) as db:
            rows = await (await db.execute("SELECT user_id FROM user_registry ORDER BY user_id")).fetchall()
            return [row[0] for row in rows]

    async def active_tribune(self):
        async with aiosqlite.connect(self.path) as db:
            return await (await db.execute("SELECT id,title,status,intake_open FROM tribunes WHERE status='active' ORDER BY id DESC LIMIT 1")).fetchone()

    async def add_question(self, user_id, sender_name, anonymous, question):
        async with aiosqlite.connect(self.path) as db:
            t = await (await db.execute("SELECT id FROM tribunes WHERE status='active' AND intake_open=1 ORDER BY id DESC LIMIT 1")).fetchone()
            if not t: raise ValueError("intake_closed")
            tid = t[0]
            if await (await db.execute("SELECT 1 FROM user_blocks WHERE user_id=? AND tribune_id=?", (user_id,tid))).fetchone():
                raise ValueError("user_blocked")
            if await (await db.execute("SELECT 1 FROM questions WHERE user_id=? AND tribune_id=? AND status='pending'", (user_id,tid))).fetchone():
                raise ValueError("question_pending")
            cur = await db.execute("INSERT INTO questions(user_id,sender_name,anonymous,question,status,created_at,tribune_id) VALUES(?,?,?,?,?,?,?)",
                (user_id,sender_name,int(anonymous),question,"pending",now(),tid))
            await db.commit()
            return cur.lastrowid

    async def get_pending(self):
        async with aiosqlite.connect(self.path) as db:
            return await (await db.execute("SELECT id,CASE WHEN anonymous=1 THEN 'Анонимно' ELSE sender_name END,question,created_at FROM questions WHERE status='pending' AND is_test=0 AND tribune_id=(SELECT id FROM tribunes WHERE status='active' ORDER BY id DESC LIMIT 1) ORDER BY id")).fetchall()

    async def create_test_questions(self, user_id, questions):
        async with aiosqlite.connect(self.path) as db:
            t = await (await db.execute("SELECT id FROM tribunes WHERE status='active' ORDER BY id DESC LIMIT 1")).fetchone()
            if not t:
                return []
            tid = t[0]
            ids = []
            for index, question in enumerate(questions, 1):
                cur = await db.execute(
                    "INSERT INTO questions(user_id,sender_name,anonymous,question,status,created_at,tribune_id,is_test) VALUES(?,?,0,?,'pending',?,?,1)",
                    (user_id, f"test {index}", question, now(), tid)
                )
                ids.append(cur.lastrowid)
            await db.commit()
            return ids

    async def is_test_question(self, qid):
        async with aiosqlite.connect(self.path) as db:
            row = await (await db.execute("SELECT is_test FROM questions WHERE id=?", (qid,))).fetchone()
            return bool(row and row[0])

    async def get_question(self, qid):
        async with aiosqlite.connect(self.path) as db:
            return await (await db.execute("SELECT id,CASE WHEN anonymous=1 THEN 'Анонимный вопрос' ELSE sender_name END,question,created_at,status FROM questions WHERE id=?", (qid,))).fetchone()

    async def get_question_owner(self, qid):
        async with aiosqlite.connect(self.path) as db:
            return await (await db.execute("SELECT user_id,tribune_id FROM questions WHERE id=?", (qid,))).fetchone()

    async def reject(self, qid, reason):
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute("UPDATE questions SET status='rejected',rejection_reason=? WHERE id=? AND status='pending'", (reason,qid))
            await db.commit()
            return cur.rowcount > 0

    async def republish_read(self, qid):
        async with aiosqlite.connect(self.path) as db:
            await db.execute("BEGIN IMMEDIATE")
            site = await (await db.execute("SELECT current_question_id,mode FROM site_state WHERE id=1")).fetchone()
            if site and site[0] is not None and site[1] == "question":
                await db.rollback()
                return False
            cur = await db.execute("UPDATE questions SET status='published' WHERE id=? AND status='read' AND is_test=0", (qid,))
            if cur.rowcount:
                await db.execute("UPDATE site_state SET mode='question',headline=NULL,current_question_id=? WHERE id=1", (qid,))
            await db.commit()
            return cur.rowcount > 0

    async def export_questions(self):
        async with aiosqlite.connect(self.path) as db:
            return await (await db.execute(
                "SELECT id,tribune_id,created_at,sender_name,anonymous,question,status,rejection_reason "
                "FROM questions WHERE is_test=0 ORDER BY id"
            )).fetchall()

    async def publish(self, qid):
        async with aiosqlite.connect(self.path) as db:
            await db.execute("BEGIN IMMEDIATE")
            site = await (await db.execute("SELECT current_question_id,mode FROM site_state WHERE id=1")).fetchone()
            if site and site[0] is not None and site[1] == "question":
                await db.rollback()
                return False
            cur = await db.execute("UPDATE questions SET status='published' WHERE id=? AND status='pending'", (qid,))
            if cur.rowcount:
                await db.execute("UPDATE site_state SET mode='question',headline=NULL,current_question_id=? WHERE id=1", (qid,))
            await db.commit()
            return cur.rowcount > 0

    async def mark_read(self, qid):
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute("UPDATE questions SET status='read' WHERE id=? AND status='published'", (qid,))
            if cur.rowcount: await db.execute("UPDATE site_state SET mode='next',headline='Ждём следующий вопрос..',current_question_id=NULL WHERE id=1")
            await db.commit()
            return cur.rowcount > 0

    async def unpublish(self, qid):
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute("UPDATE questions SET status='pending' WHERE id=? AND status='published'", (qid,))
            if cur.rowcount:
                await db.execute("UPDATE site_state SET mode='next',headline='Ждём следующий вопрос..',current_question_id=NULL WHERE id=1")
            await db.commit()
            return cur.rowcount > 0

    async def set_site_mode(self, mode):
        headline = "Ожидаем открытие просмотра" if mode == "wait" else "Ждём следующий вопрос.."
        async with aiosqlite.connect(self.path) as db:
            await db.execute("UPDATE questions SET status='pending' WHERE status='published'")
            await db.execute("UPDATE site_state SET mode=?,headline=?,current_question_id=NULL WHERE id=1", (mode,headline))
            await db.commit()

    async def set_custom_headline(self, headline):
        async with aiosqlite.connect(self.path) as db:
            await db.execute("UPDATE site_state SET mode='custom',headline=?,current_question_id=NULL WHERE id=1", (headline,))
            await db.commit()

    async def clear_current(self):
        await self.set_site_mode("next")

    async def create_tribune(self, title):
        async with aiosqlite.connect(self.path) as db:
            await db.execute("UPDATE tribunes SET status='archived',intake_open=0,archived_at=? WHERE status='active'", (now(),))
            cur = await db.execute("INSERT INTO tribunes(title,status,intake_open,created_at) VALUES(?,'active',1,?)", (title,now()))
            await db.execute("UPDATE site_state SET mode='wait',headline='Ожидаем открытие просмотра',current_question_id=NULL WHERE id=1")
            await db.commit()
            return cur.lastrowid

    async def close_tribune(self):
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute("UPDATE tribunes SET status='closed',intake_open=0,closed_at=? WHERE status='active'", (now(),))
            await db.execute("UPDATE questions SET status='read' WHERE status='published'")
            await db.execute("UPDATE site_state SET mode='closed',headline='Приём вопросов закрыт',current_question_id=NULL WHERE id=1")
            await db.commit()
            return cur.rowcount > 0

    async def archive_tribune(self):
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute("UPDATE tribunes SET status='archived',intake_open=0,archived_at=? WHERE status IN ('active','closed')", (now(),))
            await db.execute("UPDATE site_state SET mode='closed',headline='Трибуна завершена',current_question_id=NULL WHERE id=1")
            await db.commit()
            return cur.rowcount > 0

    async def open_intake(self):
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute("UPDATE tribunes SET status='active',intake_open=1 WHERE id=(SELECT id FROM tribunes ORDER BY id DESC LIMIT 1)")
            if cur.rowcount:
                pass
            await db.execute("UPDATE site_state SET mode='wait',headline='Ожидаем открытие просмотра',current_question_id=NULL WHERE id=1")
            await db.commit()
            return cur.rowcount > 0

    async def block_user(self, user_id):
        t = await self.active_tribune()
        if not t: return False
        async with aiosqlite.connect(self.path) as db:
            await db.execute("INSERT OR REPLACE INTO user_blocks(user_id,tribune_id,created_at) VALUES(?,?,?)", (user_id,t[0],now()))
            await db.commit()
        return True

    async def get_tribunes(self):
        async with aiosqlite.connect(self.path) as db:
            return await (await db.execute(
                "SELECT id,title,status,intake_open,created_at FROM tribunes ORDER BY id DESC LIMIT 20"
            )).fetchall()

    async def get_site_theme(self):
        async with aiosqlite.connect(self.path) as db:
            row = await (await db.execute("SELECT theme FROM site_state WHERE id=1")).fetchone()
            return row[0] if row and row[0] in {"standard", "new_year", "colorful", "premium"} else "standard"

    async def set_site_theme(self, theme):
        if theme not in {"standard", "new_year", "colorful", "premium"}:
            raise ValueError("Unsupported site theme")
        async with aiosqlite.connect(self.path) as db:
            await db.execute("UPDATE site_state SET theme=? WHERE id=1", (theme,))
            await db.commit()

    async def get_site_state(self):
        async with aiosqlite.connect(self.path) as db:
            db.row_factory = aiosqlite.Row
            row = await (await db.execute("SELECT mode,headline,current_question_id,theme FROM site_state WHERE id=1")).fetchone()
            state = dict(row)
            state["theme"] = state.get("theme") if state.get("theme") in {"standard", "new_year", "colorful", "premium"} else "standard"
            t = await (await db.execute("SELECT id,title,intake_open FROM tribunes ORDER BY id DESC LIMIT 1")).fetchone()
            state["tribune_title"] = t[1] if t else None
            state["intake_open"] = bool(t and t[2])
            tid = t[0] if t else -1
            state["reviewed_count"] = (await (await db.execute("SELECT COUNT(*) FROM questions WHERE tribune_id=? AND is_test=0 AND status IN ('read','rejected','published')", (tid,))).fetchone())[0]
            state["pending_count"] = (await (await db.execute("SELECT COUNT(*) FROM questions WHERE tribune_id=? AND is_test=0 AND status='pending'", (tid,))).fetchone())[0]
            if state["current_question_id"]:
                q = await (await db.execute("SELECT CASE WHEN anonymous=1 THEN 'Анонимный вопрос' ELSE sender_name END,question FROM questions WHERE id=?", (state["current_question_id"],))).fetchone()
                state["sender"],state["question"] = q if q else (None,None)
            else:
                state["sender"],state["question"] = None,None
            return state

    async def get_submission_block_reason(self, user_id):
        async with aiosqlite.connect(self.path) as db:
            t = await (await db.execute(
                "SELECT id FROM tribunes WHERE status='active' AND intake_open=1 ORDER BY id DESC LIMIT 1"
            )).fetchone()
            if not t:
                return "intake_closed"
            tid = t[0]
            if await (await db.execute("SELECT 1 FROM user_blocks WHERE user_id=? AND tribune_id=?", (user_id, tid))).fetchone():
                return "user_blocked"
            if await (await db.execute("SELECT 1 FROM questions WHERE user_id=? AND tribune_id=? AND status='pending'", (user_id, tid))).fetchone():
                return "question_pending"
            return None

    async def save_moderator_message(self, qid, chat_id, message_id):
        async with aiosqlite.connect(self.path) as db:
            await db.execute("INSERT OR IGNORE INTO moderator_messages(question_id,chat_id,message_id) VALUES(?,?,?)", (qid, chat_id, message_id))
            await db.commit()

    async def get_moderator_messages(self, qid):
        async with aiosqlite.connect(self.path) as db:
            return await (await db.execute("SELECT chat_id,message_id FROM moderator_messages WHERE question_id=?", (qid,))).fetchall()

    async def log_action(self, qid, actor_id, action, details=None):
        async with aiosqlite.connect(self.path) as db:
            row = None
            if qid is not None:
                row = await (await db.execute("SELECT tribune_id FROM questions WHERE id=?", (qid,))).fetchone()
            tid = row[0] if row else None
            await db.execute("INSERT INTO action_logs(question_id,tribune_id,actor_id,action,details,created_at) VALUES(?,?,?,?,?,?)",
                             (qid, tid, actor_id, action, details, now()))
            await db.commit()

    async def get_recent_actions(self, limit=15):
        async with aiosqlite.connect(self.path) as db:
            return await (await db.execute("SELECT question_id,actor_id,action,details,created_at FROM action_logs ORDER BY id DESC LIMIT ?", (limit,))).fetchall()

    async def search_questions(self, query, limit=10):
        async with aiosqlite.connect(self.path) as db:
            if query.isdigit():
                return await (await db.execute("SELECT id,CASE WHEN anonymous=1 THEN 'Анонимно' ELSE sender_name END,question,status,created_at FROM questions WHERE id=? LIMIT ?", (int(query), limit))).fetchall()
            like = "%" + query + "%"
            return await (await db.execute("SELECT id,CASE WHEN anonymous=1 THEN 'Анонимно' ELSE sender_name END,question,status,created_at FROM questions WHERE question LIKE ? OR sender_name LIKE ? ORDER BY id DESC LIMIT ?", (like, like, limit))).fetchall()

    async def get_stats(self):
        async with aiosqlite.connect(self.path) as db:
            t = await (await db.execute("SELECT id,title,intake_open FROM tribunes ORDER BY id DESC LIMIT 1")).fetchone()
            if not t:
                return None
            counts = await (await db.execute("""SELECT COUNT(*),
                SUM(CASE WHEN status IN ('published','read','rejected') THEN 1 ELSE 0 END),
                SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END),
                SUM(CASE WHEN status='published' THEN 1 ELSE 0 END),
                SUM(CASE WHEN status='rejected' THEN 1 ELSE 0 END)
                FROM questions WHERE tribune_id=? AND is_test=0""", (t[0],))).fetchone()
            return {"id": t[0], "title": t[1], "intake_open": bool(t[2]),
                    "total": counts[0] or 0, "reviewed": counts[1] or 0, "pending": counts[2] or 0,
                    "published": counts[3] or 0, "rejected": counts[4] or 0}

    async def set_intake_open(self, opened):
        async with aiosqlite.connect(self.path) as db:
            row = await (await db.execute("SELECT id FROM tribunes ORDER BY id DESC LIMIT 1")).fetchone()
            if not row:
                return False
            tid = row[0]
            if opened:
                await db.execute("UPDATE tribunes SET status='active',intake_open=1,closed_at=NULL WHERE id=?", (tid,))
                await db.execute("UPDATE site_state SET mode='wait',headline='Ожидаем открытие просмотра',current_question_id=NULL WHERE id=1")
            else:
                await db.execute("UPDATE tribunes SET status='closed',intake_open=0,closed_at=? WHERE id=?", (now(), tid))
                await db.execute("UPDATE questions SET status='read' WHERE tribune_id=? AND status='published'", (tid,))
                await db.execute("UPDATE site_state SET mode='closed',headline='Приём вопросов закрыт',current_question_id=NULL WHERE id=1")
            await db.commit()
            return True

    async def block_question_author(self, qid):
        async with aiosqlite.connect(self.path) as db:
            await db.execute("BEGIN IMMEDIATE")
            row = await (await db.execute("SELECT user_id,tribune_id FROM questions WHERE id=? AND status='pending'", (qid,))).fetchone()
            if not row:
                await db.rollback()
                return None
            user_id, tribune_id = row
            active = await (await db.execute("SELECT 1 FROM tribunes WHERE id=? AND status='active'", (tribune_id,))).fetchone()
            if not active:
                await db.rollback()
                return None
            reason = "Доступ к вопросам ограничен до следующей трибуны."
            await db.execute("INSERT OR REPLACE INTO user_blocks(user_id,tribune_id,created_at) VALUES(?,?,?)", (user_id, tribune_id, now()))
            cur = await db.execute("UPDATE questions SET status='rejected',rejection_reason=? WHERE id=? AND status='pending'", (reason, qid))
            if not cur.rowcount:
                await db.rollback()
                return None
            await db.commit()
            return user_id, tribune_id


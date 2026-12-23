import asyncio
import logging
import os
import html
from contextlib import asynccontextmanager
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message, CallbackQuery, BufferedInputFile
from aiogram.utils.keyboard import InlineKeyboardBuilder
from dotenv import load_dotenv

from database import Database
from webapp import create_app

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS = {
    int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",")
    if x.strip().isdigit()
}
REVIEWER_IDS = {int(x.strip()) for x in os.getenv("REVIEWER_IDS", "").split(",") if x.strip().isdigit()}
WEB_HOST = "0.0.0.0"
WEB_PORT = int(os.getenv("PORT", os.getenv("WEB_PORT", "8000")))
DB_PATH = os.getenv("DB_PATH", "data/questions.db")

if not BOT_TOKEN:
    raise RuntimeError("Укажи BOT_TOKEN в .env")
if not ADMIN_IDS:
    logging.warning("ADMIN_IDS пуст: административные команды будут недоступны.")

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")

Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
db = Database(DB_PATH)
dp = Dispatcher()


class QuestionFlow(StatesGroup):
    nickname = State()
    question = State()
    confirm = State()
    moderation_comment = State()
    broadcast_message = State()


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS or user_id in REVIEWER_IDS


def main_menu():
    kb = InlineKeyboardBuilder()
    kb.button(text="✉️ Отправить вопрос", callback_data="ask")
    kb.adjust(1)
    return kb.as_markup()


def identity_menu():
    kb = InlineKeyboardBuilder()
    kb.button(text="🪪 Ввести ник", callback_data="identity:nick")
    kb.button(text="🕶 Анонимно", callback_data="identity:anon")
    kb.button(text="↩️ Назад", callback_data="back:menu")
    kb.adjust(1)
    return kb.as_markup()


def confirm_menu():
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Отправить", callback_data="submit")
    kb.button(text="✏️ Изменить вопрос", callback_data="edit")
    kb.button(text="❌ Отмена", callback_data="cancel")
    kb.adjust(1)
    return kb.as_markup()


def admin_question_menu(qid: int, test: bool = False):
    kb = InlineKeyboardBuilder()
    kb.button(text="👁 Рассмотреть", callback_data=f"review:{qid}")
    kb.button(text="🚫 Отклонить", callback_data=f"reject:{qid}")
    kb.button(text="💬 Комментарий", callback_data=f"comment:{qid}")
    if not test:
        kb.button(text="🔒 Блокировать", callback_data=f"block:{qid}")
    kb.adjust(2)
    return kb.as_markup()


def review_menu(qid: int):
    kb = InlineKeyboardBuilder()
    kb.button(text="📖 Прочитан", callback_data=f"read:{qid}")
    kb.button(text="↩️ Снять с сайта", callback_data=f"unpublish:{qid}")
    kb.adjust(1)
    return kb.as_markup()


def theme_label(theme: str) -> str:
    return {"standard": "Стандарт", "new_year": "Новый год", "colorful": "Красочный", "premium": "CHILLI PREMIUM"}.get(theme, "Стандарт")


def settings_menu(intake_open: bool, theme: str = "standard"):
    kb = InlineKeyboardBuilder()
    kb.button(text="📊 Статистика", callback_data="settings:stats")
    kb.button(text="🕘 История действий", callback_data="settings:history")
    kb.button(text=f"🎨 Стиль сайта: {theme_label(theme)}", callback_data="settings:style")
    kb.button(text=("🔒 Закрыть приём" if intake_open else "📨 Открыть приём"), callback_data="settings:toggle")
    kb.adjust(1)
    return kb.as_markup()


def site_theme_menu(current: str):
    kb = InlineKeyboardBuilder()
    for key, label in (("standard", "Стандарт"), ("new_year", "🎄 Новый год"), ("colorful", "🌈 Красочный"), ("premium", "💎 CHILLI PREMIUM")):
        kb.button(text=("✓ " if key == current else "") + label, callback_data=f"theme:{key}")
    kb.button(text="↩️ Назад к настройкам", callback_data="theme:back")
    kb.adjust(1)
    return kb.as_markup()


def denial_text(reason):
    return {
        "intake_closed": "На данный момент приём вопросов закрыт. Информацию о следующей трибуне вы можете посмотреть в официальных ресурсах сервера.",
        "user_blocked": "Вам ограничен доступ к вопросам на данной трибуне. Подумайте над своим поведением и вопросами в следующий раз.",
        "question_pending": "Ваш предыдущий вопрос ещё рассматривается. Дождитесь решения руководства."
    }.get(reason, "Сейчас невозможно отправить вопрос.")


def question_card(qid, sender, question, status, details=None):
    labels = {
        "pending": "🆕 <b>Ожидает рассмотрения</b>",
        "published": "✅ <b>Опубликован на демонстрационном сайте</b>",
        "rejected": "🚫 <b>Вопрос был отклонён</b>",
        "read": "📖 <b>Отмечен как прочитанный</b>"
    }
    text = f"<b>Вопрос #{qid}</b>\n{labels.get(status, status)}\n\n<b>Отправитель:</b> {html.escape(str(sender or 'Не указан'))}\n<b>Вопрос:</b>\n{html.escape(str(question or ''))}"
    if details:
        text += f"\n\n{details}"
    return text


async def sync_question_messages(bot: Bot, qid: int, text: str, reply_markup=None):
    """Edit every saved copy of a question in moderators' private chats."""
    for chat_id, message_id in await db.get_moderator_messages(qid):
        try:
            await bot.edit_message_text(
                chat_id=chat_id, message_id=message_id,
                text=text, reply_markup=reply_markup
            )
        except Exception as exc:
            if "message is not modified" not in str(exc).lower():
                logging.warning("Не удалось обновить карточку вопроса #%s у %s: %s", qid, chat_id, exc)


async def send_admin_notice(bot: Bot, text: str, reply_markup=None, qid=None):
    for admin_id in ADMIN_IDS | REVIEWER_IDS:
        try:
            sent = await bot.send_message(admin_id, text, reply_markup=reply_markup)
            if qid is not None:
                await db.save_moderator_message(qid, admin_id, sent.message_id)
        except Exception:
            logging.exception("Не удалось отправить уведомление модератору %s", admin_id)


async def reject_and_notify(bot: Bot, qid: int, reason: str, actor_id: int, action="rejected"):
    row = await db.get_question(qid)
    if not row or not await db.reject(qid, reason):
        return False
    await db.log_action(qid, actor_id, action, reason)
    owner = await db.get_question_owner(qid)
    if owner and not await db.is_test_question(qid):
        try:
            await bot.send_message(owner[0], f"Ваш вопрос был отклонён. Причина:\n\n{html.escape(reason)}", reply_markup=main_menu())
        except Exception:
            logging.exception("Не удалось уведомить автора вопроса")
    status_details = f"🚫 <b>Причина:</b> {html.escape(reason)}\n<b>Решение принял:</b> <code>{actor_id}</code>"
    await sync_question_messages(bot, qid, question_card(qid, row[1], row[2], "rejected", status_details))
    return True


@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    await db.register_user(message.from_user.id)
    await message.answer(
        "❄️ <b>Добро пожаловать в CHILLI QUESTIONS!</b>\n\n"
        "Здесь вы можете отправить вопрос руководству сервера CHILLI. "
        "Подходящие вопросы будут рассмотрены и могут появиться на демонстрационном экране.\n\n"
        "Пожалуйста, формулируйте вопросы корректно. Оскорбления, провокации "
        "и вопросы о внутренней работе администрации не принимаются.",
        reply_markup=main_menu()
    )


@dp.callback_query(F.data == "ask")
async def ask(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    reason = await db.get_submission_block_reason(callback.from_user.id)
    if reason:
        await callback.message.edit_text(denial_text(reason), reply_markup=main_menu())
        await callback.answer()
        return
    await callback.message.edit_text("Как вы хотите отправить вопрос?", reply_markup=identity_menu())
    await callback.answer()


@dp.callback_query(F.data == "back:menu")
async def back_menu(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text(
        "❄️ <b>CHILLI QUESTIONS</b>\nВы можете отправить вопрос руководству сервера.",
        reply_markup=main_menu()
    )
    await callback.answer()


@dp.callback_query(F.data == "identity:nick")
async def identity_nick(callback: CallbackQuery, state: FSMContext):
    await state.set_state(QuestionFlow.nickname)
    await callback.message.edit_text("🪪 Введите ваш игровой ник одним сообщением:")
    await callback.answer()


@dp.callback_query(F.data == "identity:anon")
async def identity_anon(callback: CallbackQuery, state: FSMContext):
    await state.update_data(sender_name=None, anonymous=True)
    await state.set_state(QuestionFlow.question)
    await callback.message.edit_text(
        "✍️ <b>Напишите ваш вопрос</b>\n\n"
        "Перед отправкой ознакомьтесь с правилами:\n"
        "• без оскорблений и провокаций;\n"
        "• без вопросов о внутренней работе администрации;\n"
        "• вопрос должен быть понятным и относиться к серверу.\n\n"
        "На панели будет показана подпись «Анонимный вопрос»."
    )
    await callback.answer()


@dp.message(QuestionFlow.nickname)
async def save_nickname(message: Message, state: FSMContext):
    nickname = (message.text or "").strip()
    if not nickname or len(nickname) > 40:
        await message.answer("Ник должен содержать от 1 до 40 символов. Попробуйте ещё раз.")
        return
    await state.update_data(sender_name=nickname, anonymous=False)
    await state.set_state(QuestionFlow.question)
    await message.answer(
        "✍️ <b>Напишите ваш вопрос</b>\n\n"
        "Правила:\n"
        "• без оскорблений и провокаций;\n"
        "• не задавайте вопросы о внутренней работе администрации;\n"
        "• формулируйте вопрос понятно и по существу."
    )


@dp.message(QuestionFlow.question)
async def get_question(message: Message, state: FSMContext):
    question = (message.text or "").strip()
    if len(question) < 5:
        await message.answer("Вопрос слишком короткий. Напишите его подробнее.")
        return
    if len(question) > 1500:
        await message.answer("Максимальная длина вопроса — 1500 символов. Сократите текст.")
        return
    await state.update_data(question=question)
    data = await state.get_data()
    sender = "Анонимный вопрос" if data.get("anonymous") else data.get("sender_name")
    await state.set_state(QuestionFlow.confirm)
    await message.answer(
        "Проверьте данные перед отправкой:\n\n"
        f"<b>Отправитель:</b> {html.escape(str(sender or 'Анонимный вопрос'))}\n"
        f"<b>Вопрос:</b>\n{html.escape(question)}",
        reply_markup=confirm_menu()
    )


@dp.callback_query(F.data == "edit")
async def edit_question(callback: CallbackQuery, state: FSMContext):
    await state.set_state(QuestionFlow.question)
    await callback.message.edit_text("✏️ Напишите новый текст вопроса:")
    await callback.answer()


@dp.callback_query(F.data == "cancel")
async def cancel_question(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text("Отправка отменена.", reply_markup=main_menu())
    await callback.answer()


@dp.callback_query(F.data == "submit")
async def submit_question(callback: CallbackQuery, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await db.register_user(callback.from_user.id)
    if not data.get("question"):
        await callback.answer("Не удалось найти текст вопроса. Начните заново.", show_alert=True)
        await state.clear()
        return
    try:
        qid = await db.add_question(
            user_id=callback.from_user.id,
            sender_name=data.get("sender_name"),
            anonymous=bool(data.get("anonymous")),
            question=data["question"]
        )
    except ValueError as exc:
        messages = {
            "intake_closed": "На данный момент прием вопросов закрыт, информацию о следующей трибуне вы можете посмотреть в официальных ресурсах сервера.",
            "user_blocked": "Вам ограничен доступ к вопросам на данной трибуне, подумайте над своим поведением и вопросами в следующий раз.",
            "question_pending": "Ваш предыдущий вопрос ещё рассматривается. Дождитесь решения руководства."
        }
        await state.clear()
        await callback.message.edit_text(messages.get(str(exc), "Не удалось отправить вопрос."), reply_markup=main_menu())
        await callback.answer()
        return
    await state.clear()
    await callback.message.edit_text(
        f"✅ Ваш вопрос принят!\nНомер заявки: <code>#{qid}</code>\n\n"
        "Руководство проверит его. Спасибо за участие!"
    )
    sender = "Анонимно" if data.get("anonymous") else data.get("sender_name")
    await send_admin_notice(
        bot,
        f"🆕 <b>Новый вопрос #{qid}</b>\n\n"
        f"<b>Отправитель:</b> {html.escape(str(sender))}\n"
        f"<b>Вопрос:</b>\n{html.escape(data['question'])}",
        admin_question_menu(qid),
        qid=qid
    )
    await callback.answer("Вопрос отправлен!")


@dp.message(Command("test"))
async def test_questions_command(message: Message):
    if not is_admin(message.from_user.id):
        return
    samples = [
        "Какие планы у руководства сервера на ближайшее обновление?",
        "Планируется ли расширение системы мероприятий для игроков?",
        "Какие изменения в работе администрации вы считаете наиболее важными?",
        "Будут ли проводиться дополнительные конкурсы для сообщества?",
        "Как игроки могут предложить идеи для развития сервера?",
        "Планируется ли обновление игровых механик в ближайшее время?",
        "Какие форматы взаимодействия с сообществом руководство хотело бы развивать?",
        "Будут ли чаще проходить общесерверные мероприятия?",
        "На какие аспекты развития CHILLI сейчас направлено основное внимание?",
        "Что бы вы хотели пожелать игрокам сервера?"
    ]
    ids = await db.create_test_questions(message.from_user.id, samples)
    if not ids:
        await message.answer("Сначала создайте трибуну командой /tribune_new.")
        return
    await message.answer(
        "🧪 <b>Тестовая очередь создана</b>\n"
        f"Добавлено вопросов: <b>{len(ids)}</b>. Они не учитываются в реальной статистике "
        "и отправлены только вам. После публикации каждый вопрос появится на сайте."
    )
    for index, (qid, question) in enumerate(zip(ids, samples), 1):
        sent = await message.answer(
            question_card(qid, f"test {index}", question, "pending"),
            reply_markup=admin_question_menu(qid, test=True)
        )
        await db.save_moderator_message(qid, message.chat.id, sent.message_id)


@dp.message(Command("bstat"))
async def bstat_command(message: Message):
    if not is_admin(message.from_user.id):
        return
    from datetime import datetime, timedelta, timezone
    active_since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    s = await db.get_bstat(active_since)
    last = s["last_tribune"]
    if last:
        try:
            dt = datetime.fromisoformat(last[2].replace("Z", "+00:00")).astimezone(timezone.utc)
            last_date = dt.strftime("%d.%m.%Y")
        except Exception:
            last_date = str(last[2])[:10]
        last_name = html.escape(last[1])
        last_info = f"#{last[0]} — {last_name}"
    else:
        last_date = "пока не проводилась"
        last_info = "нет данных"
    await message.answer(
        "📊 <b>CHILLI QUESTIONS — статистика системы</b>\n\n"
        f"👥 Всего пользователей: <b>{s['total_users']}</b>\n"
        f"🟢 Активны за 30 дней: <b>{s['active_users']}</b>\n"
        f"✍️ Пользователей, отправлявших вопросы: <b>{s['submitters']}</b>\n"
        f"🛡 Проверяющих: <b>{len(ADMIN_IDS | REVIEWER_IDS)}</b>\n\n"
        f"📨 Всего реальных вопросов: <b>{s['total_questions']}</b>\n"
        f"⏳ Сейчас ожидают: <b>{s['pending']}</b>\n\n"
        f"🏛 Последняя завершённая трибуна: <b>{last_info}</b>\n"
        f"📅 Дата: <b>{last_date}</b>\n"
        f"🗂 Вопросов на ней: <b>{s['last_count']}</b>\n"
        f"🏛 Всего проведено трибун: <b>{s['tribune_count']}</b>\n"
        f"📈 В среднем вопросов на трибуну: <b>{s['average_questions']}</b>"
    )


@dp.message(Command("zov"))
async def zov_command(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await message.answer("Эта команда доступна только кураторам.")
        return
    announcement = (message.text or "").partition(" ")[2].strip()
    if not announcement:
        await state.set_state(QuestionFlow.broadcast_message)
        await message.answer("📢 Введите текст сообщения для всех пользователей. Для отмены отправьте /cancel.")
        return
    if len(announcement) > 3500:
        await message.answer("Сообщение слишком длинное. Максимум — 3500 символов.")
        return
    await send_broadcast(message, announcement)


@dp.message(QuestionFlow.broadcast_message)
async def zov_message_input(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await state.clear()
        return
    if (message.text or "").strip() == "/cancel":
        await state.clear()
        await message.answer("Рассылка отменена.")
        return
    announcement = (message.text or "").strip()
    if not announcement:
        await message.answer("Отправьте текстовое сообщение или /cancel.")
        return
    if len(announcement) > 3500:
        await message.answer("Сообщение слишком длинное. Максимум — 3500 символов.")
        return
    await state.clear()
    await send_broadcast(message, announcement)


async def send_broadcast(message: Message, announcement: str):
    user_ids = await db.get_broadcast_user_ids()
    if not user_ids:
        await message.answer("Пока нет зарегистрированных пользователей для рассылки.")
        return
    text = "📢 <b>Объявление CHILLI QUESTIONS</b>\n\n" + html.escape(announcement)
    sent = 0
    failed = 0
    for user_id in user_ids:
        try:
            await message.bot.send_message(user_id, text)
            sent += 1
        except Exception as exc:
            failed += 1
            logging.info("Рассылка: не удалось отправить пользователю %s: %s", user_id, exc)
        await asyncio.sleep(0.04)
    await message.answer(
        "📨 <b>Рассылка завершена</b>\n\n"
        f"Получателей в базе: <b>{len(user_ids)}</b>\n"
        f"Успешно отправлено: <b>{sent}</b>\n"
        f"Не доставлено: <b>{failed}</b>"
    )


@dp.message(Command("cancel"))
async def cancel_broadcast(message: Message, state: FSMContext):
    if await state.get_state() == QuestionFlow.broadcast_message.state:
        await state.clear()
        await message.answer("Рассылка отменена.")


@dp.message(Command("questions"))
async def questions_command(message: Message):
    if not is_admin(message.from_user.id):
        return
    rows = await db.get_pending()
    if not rows:
        await message.answer("📭 Очередь вопросов пуста.")
        return
    await message.answer(f"📬 <b>Очередь вопросов: {len(rows)}</b>")
    for row in rows:
        qid, sender, question, created = row
        sent = await message.answer(
            question_card(qid, sender, question, "pending"),
            reply_markup=admin_question_menu(qid)
        )
        await db.save_moderator_message(qid, message.chat.id, sent.message_id)


@dp.callback_query(F.data.startswith("review:"))
async def review_question(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    qid = int(callback.data.split(":")[1])
    row = await db.get_question(qid)
    if not row or row[4] != "pending":
        await callback.answer("Этот вопрос уже обработан.", show_alert=True)
        return
    ok = await db.publish(qid)
    if not ok:
        await callback.answer("Не удалось опубликовать вопрос.", show_alert=True)
        return
    owner = await db.get_question_owner(qid)
    if owner and not await db.is_test_question(qid):
        try:
            await callback.bot.send_message(owner[0], "Ваш вопрос был рассмотрен руководством сервера! Вы можете задать новый.", reply_markup=main_menu())
        except Exception:
            logging.exception("Не удалось уведомить автора вопроса")
    await db.log_action(qid, callback.from_user.id, "published", "Опубликован на демонстрационном сайте")
    await sync_question_messages(
        callback.bot, qid,
        question_card(qid, row[1], row[2], "published", f"Решение принял: <code>{callback.from_user.id}</code>"),
        review_menu(qid)
    )
    await callback.answer("Вопрос появился на сайте.")


@dp.callback_query(F.data.startswith("reject:"))
async def reject_question(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    qid = int(callback.data.split(":")[1])
    reason = "Вопрос отклонён руководством без дополнительного комментария."
    if await reject_and_notify(callback.bot, qid, reason, callback.from_user.id):
        await callback.answer("Отклонено.")
    else:
        await callback.answer("Вопрос уже обработан.", show_alert=True)


@dp.callback_query(F.data.startswith("read:"))
async def read_question(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    qid = int(callback.data.split(":")[1])
    if await db.mark_read(qid):
        row = await db.get_question(qid)
        await db.log_action(qid, callback.from_user.id, "read", "Отмечен как прочитанный")
        if row:
            await sync_question_messages(callback.bot, qid, question_card(qid, row[1], row[2], "read", f"Отметил: <code>{callback.from_user.id}</code>"))
        await callback.answer("Сайт переключён на ожидание следующего вопроса.")
    else:
        await callback.answer("Не удалось обновить вопрос.", show_alert=True)


@dp.callback_query(F.data.startswith("unpublish:"))
async def unpublish_question(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    qid = int(callback.data.split(":")[1])
    if not await db.unpublish(qid):
        await callback.answer("Этот вопрос уже не опубликован.", show_alert=True)
        return
    row = await db.get_question(qid)
    await db.log_action(qid, callback.from_user.id, "unpublished", "Снят с демонстрационного сайта")
    if row:
        await sync_question_messages(callback.bot, qid, question_card(qid, row[1], row[2], "pending"), admin_question_menu(qid))
    await callback.answer("Вопрос снят с сайта.")


@dp.callback_query(F.data.startswith("comment:"))
async def comment_question(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    qid = int(callback.data.split(":")[1])
    kb = InlineKeyboardBuilder()
    kb.button(text="📌 Внутренняя работа администрации", callback_data=f"comment_reason:{qid}:1")
    kb.button(text="⚠️ Неподобающая форма", callback_data=f"comment_reason:{qid}:2")
    kb.button(text="✍️ Свой комментарий", callback_data=f"comment_custom:{qid}")
    kb.button(text="↩️ Назад", callback_data=f"comment_back:{qid}")
    kb.adjust(1)
    await callback.message.edit_reply_markup(reply_markup=kb.as_markup())
    await callback.answer()

@dp.callback_query(F.data.startswith("comment_reason:"))
async def comment_reason(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    _, qid, kind = callback.data.split(":")
    reasons = {
        "1": "Ваш вопрос содержит интерес к внутренней работе администрации, обсуждение которой запрещено. Просим вас больше не создавать похожие или аналогичные вопросы.",
        "2": "Ваш вопрос содержит нецензурную брань или написан в неподобающей форме. Просим вас не создавать аналогичных или похожих вопросов, иначе вам может быть ограничен доступ к данной системе."
    }
    await reject_with_comment(callback, int(qid), reasons[kind])

async def reject_with_comment(callback: CallbackQuery, qid: int, reason: str):
    if await reject_and_notify(callback.bot, qid, reason, callback.from_user.id, action="commented"):
        await callback.answer("Комментарий отправлен.")
    else:
        await callback.answer("Вопрос уже обработан.", show_alert=True)

@dp.callback_query(F.data.startswith("comment_custom:"))
async def comment_custom(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    await state.update_data(moderation_qid=int(callback.data.split(":")[1]))
    await state.set_state(QuestionFlow.moderation_comment)
    await callback.message.edit_text("✍️ Напишите комментарий автору вопроса. После отправки вопрос будет отклонён.")
    await callback.answer()

@dp.message(QuestionFlow.moderation_comment)
async def save_moderation_comment(message: Message, state: FSMContext):
    reason = (message.text or "").strip()
    data = await state.get_data()
    qid = data.get("moderation_qid")
    if not reason or len(reason) > 1000:
        await message.answer("Комментарий должен содержать от 1 до 1000 символов.")
        return
    if await reject_and_notify(message.bot, qid, reason, message.from_user.id, action="commented"):
        await message.answer(f"💬 Вопрос #{qid} отклонён. Комментарий отправлен.")
    else:
        await message.answer("Вопрос уже обработан.")
    await state.clear()

@dp.callback_query(F.data.startswith("comment_back:"))
async def comment_back(callback: CallbackQuery):
    qid = int(callback.data.split(":")[1])
    await callback.message.edit_reply_markup(reply_markup=admin_question_menu(qid))
    await callback.answer()

@dp.callback_query(F.data.startswith("block:"))
async def block_question_author(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    qid = int(callback.data.split(":")[1])
    result = await db.block_question_author(qid)
    if not result:
        await callback.answer("Вопрос уже обработан или трибуна завершена.", show_alert=True)
        return
    owner_id, tribune_id = result
    reason = "Доступ к вопросам ограничен до следующей трибуны."
    await db.log_action(qid, callback.from_user.id, "blocked", reason)
    try:
        await callback.bot.send_message(owner_id, "Вам ограничен доступ к вопросам на данной трибуне, подумайте над своим поведением и вопросами в следующий раз.")
    except Exception:
        logging.exception("Не удалось уведомить заблокированного пользователя")
    row = await db.get_question(qid)
    if row:
        details = f"🔒 <b>Автор заблокирован до следующей трибуны.</b>\n<b>Причина:</b> {html.escape(reason)}\n<b>Решение принял:</b> <code>{callback.from_user.id}</code>"
        await sync_question_messages(callback.bot, qid, question_card(qid, row[1], row[2], "rejected", details))
    await callback.answer("Доступ ограничен до следующей трибуны.")

@dp.message(Command("tribune_new"))
async def tribune_new(message: Message):
    if not is_admin(message.from_user.id): return
    title = (message.text or "").partition(" ")[2].strip()
    if not title:
        await message.answer("Использование: <code>/tribune_new Название трибуны</code>")
        return
    tid = await db.create_tribune(title[:100])
    await db.log_action(None, message.from_user.id, "tribune_created", f"#{tid} — {title[:100]}")
    await message.answer(f"🆕 Создана трибуна <b>{html.escape(title[:100])}</b> (ID: <code>{tid}</code>). Приём вопросов открыт.")

@dp.message(Command("tribune_close"))
async def tribune_close(message: Message):
    if not is_admin(message.from_user.id): return
    if await db.close_tribune():
        await db.log_action(None, message.from_user.id, "intake_closed", "Приём закрыт командой /tribune_close")
        await message.answer("🔒 Приём вопросов закрыт. Трибуна сохранена в истории.")
    else:
        await message.answer("Активной трибуны нет.")

@dp.message(Command("tribune_archive"))
async def tribune_archive(message: Message):
    if not is_admin(message.from_user.id): return
    if await db.archive_tribune():
        await db.log_action(None, message.from_user.id, "tribune_archived", "Трибуна отправлена в архив")
        await message.answer("📦 Трибуна отправлена в архив.")
    else:
        await message.answer("Нет трибуны для архивирования.")

@dp.message(Command("tribune_open"))
async def tribune_open(message: Message):
    if not is_admin(message.from_user.id): return
    if await db.open_intake():
        await db.log_action(None, message.from_user.id, "intake_opened", "Приём открыт командой /tribune_open")
        await message.answer("📨 Приём вопросов открыт для последней трибуны.")
    else:
        await message.answer("Сначала создайте трибуну командой /tribune_new.")


@dp.message(Command("tribunes"))
async def tribunes_list(message: Message):
    if not is_admin(message.from_user.id):
        return
    rows = await db.get_tribunes()
    if not rows:
        await message.answer("Архив трибун пока пуст.")
        return
    labels = {"active": "🟢 Активна", "closed": "🟡 Закрыта", "archived": "📦 В архиве"}
    lines = ["<b>История трибун CHILLI</b>"]
    for tid, title, status, opened, created in rows:
        intake = "приём открыт" if opened else "приём закрыт"
        lines.append(f"\n<b>#{tid} — {title}</b>\n{labels.get(status, status)} · {intake}")
    await message.answer("\n".join(lines))


@dp.message(Command("site"))
async def site_command(message: Message):
    if not is_admin(message.from_user.id):
        return
    status = await db.get_site_state()
    await message.answer(
        "🖥 <b>Управление демонстрационным сайтом</b>\n\n"
        f"Текущий режим: <b>{status['mode']}</b>\n"
        f"Текущая надпись: <b>{status['headline']}</b>\n\n"
        "Команды:\n"
        "/site_wait — «Ожидаем открытие просмотра»\n"
        "/site_next — «Ждём следующий вопрос..»\n"
        "/site_clear — убрать вопрос с сайта\n"
        "/site_text — изменить надпись (ответьте текстом на команду)"
    )


@dp.message(Command("site_wait"))
async def site_wait(message: Message):
    if not is_admin(message.from_user.id):
        return
    await db.set_site_mode("wait")
    await message.answer("❄️ Сайт переключён: «Ожидаем открытие просмотра».")


@dp.message(Command("site_next"))
async def site_next(message: Message):
    if not is_admin(message.from_user.id):
        return
    await db.set_site_mode("next")
    await message.answer("❄️ Сайт переключён: «Ждём следующий вопрос..».")


@dp.message(Command("site_clear"))
async def site_clear(message: Message):
    if not is_admin(message.from_user.id):
        return
    await db.clear_current()
    await message.answer("Текущий вопрос убран с сайта.")


@dp.message(Command("settings"))
async def settings_command(message: Message):
    if not is_admin(message.from_user.id):
        return
    stats = await db.get_stats()
    opened = bool(stats and stats["intake_open"])
    title = html.escape(stats["title"]) if stats else "Трибуна не создана"
    theme = await db.get_site_theme()
    await message.answer(
        "⚙️ <b>Настройки CHILLI QUESTIONS</b>\n\n"
        f"<b>Текущая трибуна:</b> {title}\n"
        f"<b>Приём вопросов:</b> {'открыт' if opened else 'закрыт'}\n"
        f"<b>Стиль сайта:</b> {theme_label(theme)}\n\n"
        "Выберите нужное действие:",
        reply_markup=settings_menu(opened, theme)
    )


@dp.callback_query(F.data.startswith("theme:"))
async def theme_callback(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    choice = callback.data.split(":", 1)[1]
    if choice == "back":
        stats = await db.get_stats()
        theme = await db.get_site_theme()
        await callback.message.edit_text(
            "⚙️ <b>Настройки CHILLI QUESTIONS</b>\n\nВыберите нужное действие:",
            reply_markup=settings_menu(bool(stats and stats["intake_open"]), theme)
        )
        await callback.answer()
        return
    if choice not in {"standard", "new_year", "colorful", "premium"}:
        await callback.answer("Неизвестный стиль.", show_alert=True)
        return
    await db.set_site_theme(choice)
    await callback.message.edit_text(
        f"🎨 Стиль сайта изменён: <b>{theme_label(choice)}</b>. Изменения применены.",
        reply_markup=site_theme_menu(choice)
    )
    await callback.answer("Оформление применено.")


@dp.callback_query(F.data.startswith("settings:"))
async def settings_callback(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    action = callback.data.split(":", 1)[1]
    if action == "style":
        theme = await db.get_site_theme()
        await callback.message.edit_text(
            "🎨 <b>Выбор оформления сайта</b>\n\nВыберите один из трёх вариантов:",
            reply_markup=site_theme_menu(theme)
        )
        await callback.answer()
        return
    if action == "stats":
        s = await db.get_stats()
        if not s:
            await callback.answer("Трибуна ещё не создана.", show_alert=True)
            return
        text = (f"<b>Статистика трибуны #{s['id']}</b> — {html.escape(s['title'])}\n\n"
                f"Всего поступило: <b>{s['total']}</b>\nРассмотрено: <b>{s['reviewed']}</b>\n"
                f"Опубликовано: <b>{s['published']}</b>\nОтклонено: <b>{s['rejected']}</b>\n"
                f"Ожидают: <b>{s['pending']}</b>")
        await callback.message.edit_text(text, reply_markup=settings_menu(s["intake_open"], await db.get_site_theme()))
    elif action == "history":
        rows = await db.get_recent_actions(12)
        if not rows:
            await callback.answer("История пока пуста.", show_alert=True)
            return
        labels = {"published":"опубликовал", "rejected":"отклонил", "commented":"прокомментировал и отклонил",
                  "blocked":"заблокировал автора", "read":"отметил прочитанным", "unpublished":"снял с сайта",
                  "tribune_created":"создал трибуну", "tribune_archived":"отправил трибуну в архив", "republished":"повторно опубликовал",
                  "intake_opened":"открыл приём", "intake_closed":"закрыл приём"}
        lines = ["<b>Последние действия проверяющих</b>"]
        for qid, actor, kind, details, created in rows:
            qlabel = f"вопрос #{qid}" if qid else "система"
            lines.append(f"\n• <b>{html.escape(labels.get(kind, kind))}</b> — {qlabel}\nПроверяющий: <code>{actor}</code>\n{html.escape((details or '')[:180])}")
        s = await db.get_stats()
        await callback.message.edit_text("\n".join(lines), reply_markup=settings_menu(bool(s and s["intake_open"]), await db.get_site_theme()))
    elif action == "toggle":
        s = await db.get_stats()
        if not s:
            await callback.answer("Сначала создайте трибуну: /tribune_new Название", show_alert=True)
            return
        opened = not s["intake_open"]
        if not await db.set_intake_open(opened):
            await callback.answer("Не удалось изменить состояние приёма.", show_alert=True)
            return
        await db.log_action(None, callback.from_user.id, "intake_opened" if opened else "intake_closed", s["title"])
        await callback.message.edit_text(
            f"⚙️ <b>Настройки CHILLI QUESTIONS</b>\n\nПриём вопросов {'открыт' if opened else 'закрыт'}.",
            reply_markup=settings_menu(opened, await db.get_site_theme())
        )
        await callback.answer("Настройки обновлены.")
        return
    await callback.answer()


@dp.message(Command("search"))
async def search_command(message: Message):
    if not is_admin(message.from_user.id):
        return
    query = (message.text or "").partition(" ")[2].strip()
    if not query:
        await message.answer("Использование: <code>/search текст или номер вопроса</code>")
        return
    rows = await db.search_questions(query, 10)
    if not rows:
        await message.answer("Ничего не найдено.")
        return
    lines = [f"<b>Результаты поиска: {len(rows)}</b>"]
    labels = {"pending":"ожидает", "published":"опубликован", "read":"прочитан", "rejected":"отклонён"}
    for qid, sender, question, status, created in rows:
        lines.append(f"\n<b>#{qid}</b> · {labels.get(status, status)} · {html.escape(sender or '')}\n{html.escape(question[:260])}")
    await message.answer("\n".join(lines))


@dp.message(Command("republish"))
async def republish_command(message: Message):
    if not is_admin(message.from_user.id):
        return
    raw = (message.text or "").partition(" ")[2].strip()
    if not raw.isdigit():
        await message.answer("Использование: <code>/republish ID</code> — вернуть ранее прочитанный вопрос на сайт.")
        return
    qid = int(raw)
    if not await db.republish_read(qid):
        await message.answer("Не удалось вернуть вопрос. Проверьте ID: вопрос должен иметь статус «прочитан», а на сайте не должно быть другого активного вопроса.")
        return
    row = await db.get_question(qid)
    await db.log_action(qid, message.from_user.id, "republished", "Повторно опубликован из истории")
    if row:
        await sync_question_messages(message.bot, qid, question_card(qid, row[1], row[2], "published"), review_menu(qid))
    await message.answer(f"✅ Вопрос #{qid} снова опубликован на сайте.")


@dp.message(Command("export"))
async def export_command(message: Message):
    if not is_admin(message.from_user.id):
        return
    import csv
    import io
    rows = await db.export_questions()
    if not rows:
        await message.answer("Пока нечего экспортировать.")
        return
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, delimiter=";")
    writer.writerow(["ID", "ID трибуны", "Дата", "Автор", "Анонимно", "Вопрос", "Статус", "Причина отклонения"])
    for qid, tid, created, sender, anonymous, question, status, reason in rows:
        writer.writerow([qid, tid, created, "Анонимно" if anonymous else sender, "Да" if anonymous else "Нет", question, status, reason or ""])
    file = BufferedInputFile(stream.getvalue().encode("utf-8-sig"), filename="chilli_questions_export.csv")
    await message.answer_document(file, caption=f"📦 Экспортировано вопросов: {len(rows)}")


@dp.message(Command("history"))
async def history_command(message: Message):
    if not is_admin(message.from_user.id):
        return
    rows = await db.get_recent_actions(15)
    if not rows:
        await message.answer("История действий пока пуста.")
        return
    labels = {"published":"опубликовал", "rejected":"отклонил", "commented":"прокомментировал и отклонил",
              "blocked":"заблокировал автора", "read":"отметил прочитанным", "unpublished":"снял с сайта",
              "intake_opened":"открыл приём", "intake_closed":"закрыл приём",
              "tribune_created":"создал трибуну", "tribune_archived":"отправил трибуну в архив"}
    lines = ["<b>История действий</b>"]
    for qid, actor, kind, details, created in rows:
        lines.append(f"\n• {html.escape(labels.get(kind, kind))} · {('вопрос #'+str(qid)) if qid else 'система'}\nПроверяющий: <code>{actor}</code>\n{html.escape(details or '')}")
    await message.answer("\n".join(lines))


@dp.message(Command("stats"))
async def stats_command(message: Message):
    if not is_admin(message.from_user.id):
        return
    s = await db.get_stats()
    if not s:
        await message.answer("Трибуна ещё не создана.")
        return
    await message.answer(
        f"<b>Статистика трибуны #{s['id']} — {html.escape(s['title'])}</b>\n\n"
        f"Всего поступило: <b>{s['total']}</b>\nРассмотрено: <b>{s['reviewed']}</b>\n"
        f"Опубликовано: <b>{s['published']}</b>\nОтклонено: <b>{s['rejected']}</b>\n"
        f"Ожидают: <b>{s['pending']}</b>"
    )


@dp.message(Command("site_text"))
async def site_text(message: Message):
    if not is_admin(message.from_user.id):
        return
    text = (message.text or "").partition(" ")[2].strip()
    if not text:
        await message.answer("Использование: <code>/site_text Ваш текст</code>")
        return
    await db.set_custom_headline(text[:100])
    await message.answer("Надпись сайта обновлена.")


async def main():
    await db.init()
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    app = create_app(db)
    import uvicorn
    config = uvicorn.Config(app, host=WEB_HOST, port=WEB_PORT, log_level="info")
    server = uvicorn.Server(config)
    try:
        await asyncio.gather(dp.start_polling(bot), server.serve())
    finally:
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())

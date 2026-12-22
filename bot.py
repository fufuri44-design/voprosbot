import asyncio
import html
import logging
import os
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message, CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder
from dotenv import load_dotenv

from database import Database
from webapp import create_app

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS = {int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()}
REVIEWER_IDS = {int(x.strip()) for x in os.getenv("REVIEWER_IDS", "").split(",") if x.strip().isdigit()}
STAFF_IDS = ADMIN_IDS | REVIEWER_IDS
WEB_HOST = "0.0.0.0"
WEB_PORT = int(os.getenv("PORT", os.getenv("WEB_PORT", "8000")))
DB_PATH = os.getenv("DB_PATH", "data/questions.db")

if not BOT_TOKEN:
    raise RuntimeError("Укажи BOT_TOKEN в .env")

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
db = Database(DB_PATH)
dp = Dispatcher()


class QuestionFlow(StatesGroup):
    nickname = State()
    question = State()
    confirm = State()
    comment = State()
    tribune_title = State()


def is_staff(user_id: int) -> bool:
    return user_id in STAFF_IDS


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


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


def admin_question_menu(qid: int):
    kb = InlineKeyboardBuilder()
    kb.button(text="👁 Рассмотреть", callback_data=f"review:{qid}")
    kb.button(text="🚫 Отклонить", callback_data=f"reject:{qid}")
    kb.button(text="💬 Комментарий", callback_data=f"comment:{qid}")
    kb.button(text="🔒 Блокировать", callback_data=f"block:{qid}")
    kb.adjust(2, 2)
    return kb.as_markup()


def review_menu(qid: int):
    kb = InlineKeyboardBuilder()
    kb.button(text="📖 Прочитан", callback_data=f"read:{qid}")
    kb.button(text="↩️ Снять с сайта", callback_data=f"unpublish:{qid}")
    kb.adjust(1)
    return kb.as_markup()


def comment_menu(qid: int):
    kb = InlineKeyboardBuilder()
    kb.button(text="1. Внутренняя работа администрации", callback_data=f"comment_tpl1:{qid}")
    kb.button(text="2. Неподобающая форма", callback_data=f"comment_tpl2:{qid}")
    kb.button(text="✍️ Свой комментарий", callback_data=f"comment_custom:{qid}")
    kb.button(text="↩️ Назад", callback_data=f"comment_back:{qid}")
    kb.adjust(1)
    return kb.as_markup()


async def send_admin_notice(bot: Bot, text: str, reply_markup=None):
    for staff_id in STAFF_IDS:
        try:
            await bot.send_message(staff_id, text, reply_markup=reply_markup)
        except Exception:
            logging.exception("Не удалось отправить уведомление сотруднику %s", staff_id)


async def notify_user(bot: Bot, user_id: int, text: str):
    kb = InlineKeyboardBuilder()
    kb.button(text="✉️ Задать новый вопрос", callback_data="ask")
    kb.adjust(1)
    try:
        await bot.send_message(user_id, text, reply_markup=kb.as_markup())
    except Exception:
        logging.info("Не удалось уведомить пользователя %s", user_id)


CLOSED_TEXT = (
    "На данный момент прием вопросов закрыт, информацию о следующей трибуне "
    "вы можете посмотреть в официальных ресурсах сервера."
)
BLOCK_TEXT = (
    "Вам ограничен доступ к вопросам на данной трибуне, подумайте над своим "
    "поведением и вопросами в следующий раз."
)
TPL1 = (
    "Ваш вопрос содержит интерес к внутренней работе администрации, обсуждение "
    "которой запрещено. Просим вас больше не создавать похожие или аналогичные вопросы."
)
TPL2 = (
    "Ваш вопрос содержит нецензурную брань или написан в неподобающей форме. "
    "Просим вас не создавать аналогичных или похожих вопросов, иначе вам может "
    "быть ограничен доступ к данной системе."
)


@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    active = await db.get_active_tribune()
    intro = (
        "❄️ <b>Добро пожаловать в CHILLI QUESTIONS!</b>\n\n"
        "Здесь вы можете отправить вопрос руководству сервера CHILLI. "
        "Подходящие вопросы будут рассмотрены и могут появиться на демонстрационном экране.\n\n"
        "Пожалуйста, формулируйте вопросы корректно. Оскорбления, провокации "
        "и вопросы о внутренней работе администрации не принимаются."
    )
    if not active:
        await message.answer(intro + "\n\n" + CLOSED_TEXT)
    else:
        await message.answer(intro, reply_markup=main_menu())


@dp.callback_query(F.data == "ask")
async def ask(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    active = await db.get_active_tribune()
    if not active:
        await callback.answer("Приём вопросов закрыт.", show_alert=True)
        await callback.message.answer(CLOSED_TEXT)
        return
    if await db.is_blocked(callback.from_user.id, active["id"]):
        await callback.answer(BLOCK_TEXT, show_alert=True)
        return
    if await db.has_unresolved_question(callback.from_user.id, active["id"]):
        await callback.answer("У вас уже есть вопрос на рассмотрении. Дождитесь решения.", show_alert=True)
        return
    await callback.message.edit_text("Как вы хотите отправить вопрос?", reply_markup=identity_menu())
    await callback.answer()


@dp.callback_query(F.data == "back:menu")
async def back_menu(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text("❄️ <b>CHILLI QUESTIONS</b>\nВы можете отправить вопрос руководству сервера.", reply_markup=main_menu())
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
        "Правила:\n• без оскорблений и провокаций;\n"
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
    await message.answer("✍️ <b>Напишите ваш вопрос</b>\n\nБез оскорблений, провокаций и вопросов о внутренней работе администрации.")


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
    sender = "Анонимный вопрос" if data.get("anonymous") else html.escape(data.get("sender_name") or "")
    await state.set_state(QuestionFlow.confirm)
    await message.answer(
        "Проверьте данные перед отправкой:\n\n"
        f"<b>Отправитель:</b> {sender}\n<b>Вопрос:</b>\n{html.escape(question)}",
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
    if not data.get("question"):
        await callback.answer("Не удалось найти текст вопроса. Начните заново.", show_alert=True)
        await state.clear()
        return
    try:
        qid = await db.add_question(
            callback.from_user.id, data.get("sender_name"),
            bool(data.get("anonymous")), data["question"]
        )
    except ValueError:
        await callback.message.edit_text(CLOSED_TEXT)
        await state.clear()
        await callback.answer()
        return
    except PermissionError:
        await callback.message.edit_text(BLOCK_TEXT)
        await state.clear()
        await callback.answer()
        return
    except RuntimeError:
        await callback.message.edit_text("У вас уже есть вопрос, который ожидает рассмотрения.")
        await state.clear()
        await callback.answer()
        return
    await state.clear()
    await callback.message.edit_text(f"✅ Ваш вопрос принят!\nНомер заявки: <code>#{qid}</code>\n\nРуководство рассмотрит его. Спасибо за участие!")
    sender = "Анонимно" if data.get("anonymous") else html.escape(data.get("sender_name") or "")
    await send_admin_notice(
        bot,
        f"🆕 <b>Новый вопрос #{qid}</b>\n\n<b>Отправитель:</b> {sender}\n<b>Вопрос:</b>\n{html.escape(data['question'])}",
        admin_question_menu(qid)
    )
    await callback.answer("Вопрос отправлен!")


@dp.message(Command("questions"))
async def questions_command(message: Message):
    if not is_staff(message.from_user.id):
        return
    rows = await db.get_pending()
    if not rows:
        await message.answer("📭 Очередь вопросов пуста.")
        return
    await message.answer(f"📬 <b>Очередь вопросов: {len(rows)}</b>")
    for row in rows:
        qid, sender, question, created = row
        await message.answer(
            f"🆕 <b>Вопрос #{qid}</b>\n\n<b>Отправитель:</b> {html.escape(sender or '')}\n<b>Вопрос:</b>\n{html.escape(question)}",
            reply_markup=admin_question_menu(qid)
        )


@dp.callback_query(F.data.startswith("review:"))
async def review_question(callback: CallbackQuery):
    if not is_staff(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    qid = int(callback.data.split(":")[1])
    row = await db.get_question(qid)
    if not row or row[5] != "pending":
        await callback.answer("Этот вопрос уже обработан.", show_alert=True)
        return
    ok = await db.publish(qid)
    if not ok:
        await callback.answer("Не удалось опубликовать вопрос: возможно, на сайте уже показывается другой.", show_alert=True)
        return
    await callback.message.edit_text(
        f"👁 <b>Вопрос #{qid} опубликован на панели.</b>\n\n"
        f"<b>Отправитель:</b> {html.escape(row[2] or '')}\n<b>Вопрос:</b>\n{html.escape(row[3])}",
        reply_markup=review_menu(qid)
    )
    await callback.answer("Вопрос появился на сайте.")


@dp.callback_query(F.data.startswith("reject:"))
async def reject_question(callback: CallbackQuery, bot: Bot):
    if not is_staff(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    qid = int(callback.data.split(":")[1])
    user_id = await db.reject(qid, callback.from_user.id, "Вопрос отклонён модератором.")
    if user_id:
        await callback.message.edit_text(f"🚫 Вопрос #{qid} отклонён.")
        await notify_user(bot, user_id, "Ваш вопрос был отклонён. Причина: вопрос не прошёл модерацию. Вы можете отправить новый вопрос, если приём открыт.")
        await callback.answer("Отклонено.")
    else:
        await callback.answer("Вопрос уже обработан.", show_alert=True)


@dp.callback_query(F.data.startswith("comment:"))
async def choose_comment(callback: CallbackQuery):
    if not is_staff(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    qid = int(callback.data.split(":")[1])
    await callback.message.edit_reply_markup(reply_markup=comment_menu(qid))
    await callback.answer()


async def send_comment_rejection(callback: CallbackQuery, bot: Bot, qid: int, reason: str):
    user_id = await db.reject(qid, callback.from_user.id, reason)
    if not user_id:
        await callback.answer("Вопрос уже обработан.", show_alert=True)
        return
    await callback.message.edit_text(f"💬 <b>Комментарий отправлен, вопрос #{qid} отклонён.</b>\n\n{html.escape(reason)}")
    await notify_user(bot, user_id, f"Ваш вопрос был отклонён. Причина: {html.escape(reason)}\n\nВы можете отправить новый вопрос, если приём открыт.")
    await callback.answer("Комментарий отправлен.")


@dp.callback_query(F.data.startswith("comment_tpl1:"))
async def comment_tpl1(callback: CallbackQuery, bot: Bot):
    if not is_staff(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True); return
    await send_comment_rejection(callback, bot, int(callback.data.split(":")[1]), TPL1)


@dp.callback_query(F.data.startswith("comment_tpl2:"))
async def comment_tpl2(callback: CallbackQuery, bot: Bot):
    if not is_staff(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True); return
    await send_comment_rejection(callback, bot, int(callback.data.split(":")[1]), TPL2)


@dp.callback_query(F.data.startswith("comment_custom:"))
async def comment_custom(callback: CallbackQuery, state: FSMContext):
    if not is_staff(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True); return
    qid = int(callback.data.split(":")[1])
    await state.set_state(QuestionFlow.comment)
    await state.update_data(comment_qid=qid)
    await callback.message.edit_text(f"✍️ Напишите комментарий для вопроса #{qid}. После отправки вопрос будет отклонён, а пользователь получит уведомление.")
    await callback.answer()


@dp.message(QuestionFlow.comment)
async def custom_comment(message: Message, state: FSMContext, bot: Bot):
    reason = (message.text or "").strip()
    if len(reason) < 3 or len(reason) > 1000:
        await message.answer("Комментарий должен содержать от 3 до 1000 символов.")
        return
    data = await state.get_data()
    qid = data.get("comment_qid")
    await state.clear()
    user_id = await db.reject(qid, message.from_user.id, reason)
    if not user_id:
        await message.answer("Вопрос уже обработан.")
        return
    await message.answer(f"💬 Комментарий отправлен, вопрос #{qid} отклонён.")
    await notify_user(bot, user_id, f"Ваш вопрос был отклонён. Причина: {reason}\n\nВы можете отправить новый вопрос, если приём открыт.")


@dp.callback_query(F.data.startswith("comment_back:"))
async def comment_back(callback: CallbackQuery):
    qid = int(callback.data.split(":")[1])
    row = await db.get_question(qid)
    if not row or row[5] != "pending":
        await callback.answer("Вопрос уже обработан.", show_alert=True); return
    await callback.message.edit_reply_markup(reply_markup=admin_question_menu(qid))
    await callback.answer()


@dp.callback_query(F.data.startswith("block:"))
async def block_question(callback: CallbackQuery, bot: Bot):
    if not is_staff(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True); return
    qid = int(callback.data.split(":")[1])
    user_id = await db.block_user(qid, callback.from_user.id)
    if not user_id:
        await callback.answer("Вопрос уже обработан.", show_alert=True); return
    await callback.message.edit_text(f"🔒 Пользователь заблокирован до конца текущей трибуны. Вопрос #{qid} отклонён.")
    await notify_user(bot, user_id, BLOCK_TEXT)
    await callback.answer("Доступ ограничен до следующей трибуны.")


@dp.callback_query(F.data.startswith("read:"))
async def read_question(callback: CallbackQuery, bot: Bot):
    if not is_staff(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True); return
    qid = int(callback.data.split(":")[1])
    user_id = await db.mark_read(qid, callback.from_user.id)
    if user_id is not None:
        await callback.message.edit_text(f"✅ Вопрос #{qid} отмечен как рассмотренный.")
        await notify_user(bot, user_id, "Ваш вопрос был рассмотрен руководством сервера! Вы можете задать новый.")
        await callback.answer("Сайт переключён на следующий вопрос.")
    else:
        await callback.answer("Не удалось обновить вопрос.", show_alert=True)


@dp.callback_query(F.data.startswith("unpublish:"))
async def unpublish_question(callback: CallbackQuery):
    if not is_staff(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True); return
    qid = int(callback.data.split(":")[1])
    if await db.unpublish(qid):
        await callback.message.edit_text(f"↩️ Вопрос #{qid} снят с сайта и возвращён в очередь.")
        await callback.answer("Вопрос снят.")
    else:
        await callback.answer("Вопрос уже не опубликован.", show_alert=True)


@dp.message(Command("tribune"))
async def tribune_command(message: Message):
    if not is_staff(message.from_user.id):
        return
    active = await db.get_active_tribune()
    rows = await db.list_tribunes()
    status = f"Открыта: <b>#{active['id']} — {html.escape(active['title'])}</b>" if active else "Сейчас нет открытой трибуны."
    kb = InlineKeyboardBuilder()
    if active:
        kb.button(text="🔒 Закрыть текущую", callback_data="tribune:close")
    else:
        kb.button(text="➕ Создать трибуну", callback_data="tribune:create")
        kb.button(text="🚀 Открыть последнюю созданную", callback_data="tribune:open")
    kb.adjust(1)
    history = "\n".join(f"#{r[0]} · {html.escape(r[1])} · {r[2]}" for r in rows) or "Архив пока пуст."
    await message.answer(f"🎙 <b>Управление трибунами</b>\n{status}\n\n<b>Последние трибуны:</b>\n{history}", reply_markup=kb.as_markup())


@dp.callback_query(F.data == "tribune:create")
async def tribune_create(callback: CallbackQuery, state: FSMContext):
    if not is_staff(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True); return
    if await db.get_active_tribune():
        await callback.answer("Сначала закройте текущую трибуну.", show_alert=True); return
    await state.set_state(QuestionFlow.tribune_title)
    await callback.message.edit_text("Введите название новой трибуны:")
    await callback.answer()


@dp.message(QuestionFlow.tribune_title)
async def tribune_title(message: Message, state: FSMContext):
    if not is_staff(message.from_user.id):
        await state.clear(); return
    title = (message.text or "").strip()
    if len(title) < 2 or len(title) > 100:
        await message.answer("Название должно содержать от 2 до 100 символов.")
        return
    tid = await db.create_tribune(title)
    await state.clear()
    kb = InlineKeyboardBuilder()
    kb.button(text="🚀 Открыть трибуну", callback_data="tribune:open")
    await message.answer(f"Трибуна #{tid} «{html.escape(title)}» создана и помещена в архив черновиков.", reply_markup=kb.as_markup())


@dp.callback_query(F.data == "tribune:open")
async def tribune_open(callback: CallbackQuery):
    if not is_staff(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True); return
    ok, result = await db.open_tribune()
    if not ok:
        await callback.answer(result, show_alert=True); return
    await callback.message.edit_text(f"🚀 Трибуна #{result} открыта! Приём вопросов включён.")
    await callback.answer("Трибуна открыта.")


@dp.callback_query(F.data == "tribune:close")
async def tribune_close(callback: CallbackQuery, bot: Bot):
    if not is_staff(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True); return
    unresolved = await db.close_tribune()
    if unresolved is not None:
        await callback.message.edit_text("🔒 Трибуна закрыта и сохранена в архиве. Приём вопросов остановлен.")
        for user_id, previous_status in unresolved:
            if previous_status == "published":
                await notify_user(bot, user_id, "Ваш вопрос был рассмотрен руководством сервера! Вы можете задать новый вопрос на следующей открытой трибуне.")
            else:
                await notify_user(bot, user_id, "Ваша заявка не успела попасть на рассмотрение: приём вопросов на этой трибуне завершён. Вы сможете отправить вопрос на следующей открытой трибуне.")
        await callback.answer("Трибуна закрыта.")
    else:
        await callback.answer("Нет открытой трибуны.", show_alert=True)


@dp.message(Command("site"))
async def site_command(message: Message):
    if not is_staff(message.from_user.id):
        return
    status = await db.get_site_state()
    stats = status.get("stats", {})
    await message.answer(
        "🖥 <b>Демонстрационный сайт</b>\n\n"
        f"Режим: <b>{html.escape(status['mode'])}</b>\n"
        f"Рассмотрено вопросов: <b>{stats.get('reviewed', 0)}</b>\n"
        f"Вопросы в ожидании: <b>{stats.get('pending', 0)}</b>\n\n"
        "/site_wait — экран ожидания\n/site_next — следующий вопрос\n"
        "/site_clear — убрать вопрос\n/site_text Текст — изменить заголовок"
    )


@dp.message(Command("site_wait"))
async def site_wait(message: Message):
    if is_staff(message.from_user.id):
        await db.set_site_mode("wait")
        await message.answer("Экран ожидания включён.")


@dp.message(Command("site_next"))
async def site_next(message: Message):
    if is_staff(message.from_user.id):
        await db.set_site_mode("next")
        await message.answer("Экран следующего вопроса включён.")


@dp.message(Command("site_clear"))
async def site_clear(message: Message):
    if is_staff(message.from_user.id):
        await db.clear_current()
        await message.answer("Текущий вопрос убран с сайта.")


@dp.message(Command("site_text"))
async def site_text(message: Message):
    if not is_staff(message.from_user.id):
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

import asyncio
import logging
import os
from contextlib import asynccontextmanager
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


def admin_question_menu(qid: int):
    kb = InlineKeyboardBuilder()
    kb.button(text="👁 Рассмотреть", callback_data=f"review:{qid}")
    kb.button(text="🚫 Отклонить", callback_data=f"reject:{qid}")
    kb.button(text="💬 Комментарий", callback_data=f"comment:{qid}")
    kb.button(text="🔒 Блокировать", callback_data=f"block:{qid}")
    kb.adjust(2)
    return kb.as_markup()


def review_menu(qid: int):
    kb = InlineKeyboardBuilder()
    kb.button(text="📖 Прочитан", callback_data=f"read:{qid}")
    kb.button(text="↩️ Снять с сайта", callback_data=f"unpublish:{qid}")
    kb.adjust(1)
    return kb.as_markup()


async def send_admin_notice(bot: Bot, text: str, reply_markup=None):
    for admin_id in ADMIN_IDS | REVIEWER_IDS:
        try:
            await bot.send_message(admin_id, text, reply_markup=reply_markup)
        except Exception:
            logging.exception("Не удалось отправить уведомление модератору %s", admin_id)


@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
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
    await callback.message.edit_text(
        "Как вы хотите отправить вопрос?",
        reply_markup=identity_menu()
    )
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
        f"<b>Отправитель:</b> {sender}\n"
        f"<b>Вопрос:</b>\n{question}",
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
        f"<b>Отправитель:</b> {sender}\n"
        f"<b>Вопрос:</b>\n{data['question']}",
        admin_question_menu(qid)
    )
    await callback.answer("Вопрос отправлен!")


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
        await message.answer(
            f"🆕 <b>Вопрос #{qid}</b>\n\n"
            f"<b>Отправитель:</b> {sender}\n"
            f"<b>Вопрос:</b>\n{question}",
            reply_markup=admin_question_menu(qid)
        )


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
    owner = await db.get_question_owner(qid)\n    if owner:\n        try:\n            await callback.bot.send_message(owner[0], "Ваш вопрос был рассмотрен руководством сервера! Вы можете задать новый.", reply_markup=main_menu())\n        except Exception:\n            logging.exception("Не удалось уведомить автора вопроса")\n    await callback.message.edit_text(
        f"👁 <b>Вопрос #{qid} опубликован на панели.</b>\n\n"
        f"<b>Отправитель:</b> {row[1]}\n"
        f"<b>Вопрос:</b>\n{row[2]}",
        reply_markup=review_menu(qid)
    )
    await callback.answer("Вопрос появился на сайте.")


@dp.callback_query(F.data.startswith("reject:"))
async def reject_question(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    qid = int(callback.data.split(":")[1])
    owner = await db.get_question_owner(qid)
    reason = "Вопрос отклонён руководством без дополнительного комментария."
    if await db.reject(qid, reason):
        if owner:
            try:
                await callback.bot.send_message(owner[0], f"Ваш вопрос был отклонён. Причина: {reason}", reply_markup=main_menu())
            except Exception:
                logging.exception("Не удалось уведомить автора вопроса")
        await callback.message.edit_text(f"🚫 Вопрос #{qid} отклонён. На сайте он не появится.")
        await callback.answer("Отклонено.")
    else:
        await callback.answer("Вопрос уже обработан.", show_alert=True)


@dp.callback_query(F.data.startswith("read:"))
async def read_question(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    qid = int(callback.data.split(":")[1])
    owner = await db.get_question_owner(qid)
    if await db.mark_read(qid):
        if owner:
            try:
                await callback.bot.send_message(owner[0], "Ваш вопрос был рассмотрен руководством сервера! Вы можете задать новый.", reply_markup=main_menu())
            except Exception:
                logging.exception("Не удалось уведомить автора вопроса")
        await callback.message.edit_text(f"✅ Вопрос #{qid} отмечен как прочитанный.")
        await callback.answer("Сайт переключён на ожидание следующего вопроса.")
    else:
        await callback.answer("Не удалось обновить вопрос.", show_alert=True)


@dp.callback_query(F.data.startswith("unpublish:"))
async def unpublish_question(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    qid = int(callback.data.split(":")[1])
    await db.unpublish(qid)
    await callback.message.edit_text(f"↩️ Вопрос #{qid} снят с сайта.")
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
    owner = await db.get_question_owner(qid)
    if not await db.reject(qid, reason):
        await callback.answer("Вопрос уже обработан.", show_alert=True)
        return
    if owner:
        try:
            await callback.bot.send_message(owner[0], f"Ваш вопрос был отклонён. Причина:\n\n{reason}", reply_markup=main_menu())
        except Exception:
            logging.exception("Не удалось отправить комментарий автору")
    await callback.message.edit_text(f"💬 Комментарий отправлен, вопрос #{qid} отклонён.\n\n{reason}")
    await callback.answer("Комментарий отправлен.")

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
    owner = await db.get_question_owner(qid)
    if not await db.reject(qid, reason):
        await message.answer("Вопрос уже обработан.")
    else:
        if owner:
            try:
                await message.bot.send_message(owner[0], f"Ваш вопрос был отклонён. Причина:\n\n{reason}", reply_markup=main_menu())
            except Exception:
                logging.exception("Не удалось уведомить автора")
        await message.answer(f"💬 Комментарий отправлен, вопрос #{qid} отклонён.")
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
    owner = await db.get_question_owner(qid)
    if not owner or not await db.block_user(owner[0]):
        await callback.answer("Нет активной трибуны.", show_alert=True)
        return
    await db.reject(qid, "Доступ к вопросам ограничен до следующей трибуны.")
    try:
        await callback.bot.send_message(owner[0], "Вам ограничен доступ к вопросам на данной трибуне, подумайте над своим поведением и вопросами в следующий раз.")
    except Exception:
        logging.exception("Не удалось уведомить заблокированного пользователя")
    await callback.message.edit_text(f"🔒 Автор вопроса #{qid} ограничен в отправке вопросов до следующей трибуны. Текущий вопрос отклонён.")
    await callback.answer("Доступ ограничен до следующей трибуны.")

@dp.message(Command("tribune_new"))
async def tribune_new(message: Message):
    if not is_admin(message.from_user.id): return
    title = (message.text or "").partition(" ")[2].strip()
    if not title:
        await message.answer("Использование: <code>/tribune_new Название трибуны</code>")
        return
    tid = await db.create_tribune(title[:100])
    await message.answer(f"🆕 Создана трибуна <b>{title[:100]}</b> (ID: <code>{tid}</code>). Приём вопросов открыт.")

@dp.message(Command("tribune_close"))
async def tribune_close(message: Message):
    if not is_admin(message.from_user.id): return
    if await db.close_tribune(): await message.answer("🔒 Приём вопросов закрыт. Трибуна сохранена в истории.")
    else: await message.answer("Активной трибуны нет.")

@dp.message(Command("tribune_archive"))
async def tribune_archive(message: Message):
    if not is_admin(message.from_user.id): return
    if await db.archive_tribune(): await message.answer("📦 Трибуна отправлена в архив.")
    else: await message.answer("Нет трибуны для архивирования.")

@dp.message(Command("tribune_open"))
async def tribune_open(message: Message):
    if not is_admin(message.from_user.id): return
    if await db.open_intake(): await message.answer("📨 Приём вопросов открыт для последней трибуны.")
    else: await message.answer("Сначала создайте трибуну командой /tribune_new.")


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

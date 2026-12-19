"""Telegram-бот пациента."""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import date, datetime
from urllib.parse import quote

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app import texts
from app.config import settings
from app.db import SessionLocal
from app.models import AppointmentRequest, Patient, Promotion, Referral, Service, SupportMessage, Transaction
from app.notify import send_notices
from app.services import loyalty as L
from app.services.card import render_card
from app.timeutil import fmt_date, today

log = logging.getLogger(__name__)
router = Router()
PAGE = 20


class Reg(StatesGroup):
    name = State()
    phone = State()
    birthday = State()
    source = State()


class Flow(StatesGroup):
    ref_code = State()
    book_time = State()
    question = State()


# ---------------------------------------------------------------- клавиатуры


def main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=t) for t in row] for row in texts.MAIN_MENU],
        resize_keyboard=True,
    )


def inline(*rows: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    """Кнопка: (текст, callback) или (текст, 'url:https://...')."""
    kb = []
    for row in rows:
        btns = []
        for text, data in row:
            if data.startswith("url:"):
                btns.append(InlineKeyboardButton(text=text, url=data[4:]))
            else:
                btns.append(InlineKeyboardButton(text=text, callback_data=data))
        kb.append(btns)
    return InlineKeyboardMarkup(inline_keyboard=kb)


async def get_patient(s, telegram_id: int) -> Patient | None:
    p = await L.find_by_telegram(s, telegram_id)
    return p if p and p.is_registered else None


async def bot_username(bot: Bot) -> str:
    if settings.bot_username:
        return settings.bot_username.lstrip("@")
    return (await bot.me()).username


# ---------------------------------------------------------------- регистрация


@router.message(CommandStart())
async def start(message: Message, command: CommandObject, state: FSMContext):
    await state.clear()
    async with SessionLocal() as s:
        p = await get_patient(s, message.from_user.id)
        if p:
            bal = await L.balance(s, p.id)
            await message.answer(
                f"С возвращением, {p.first_name}! Баланс: <b>{bal}</b> бонусов.",
                reply_markup=main_menu(),
            )
            return
    ref = (command.args or "").strip().upper()
    if ref and re.fullmatch(r"[A-Z0-9]{3,20}", ref):
        await state.update_data(ref=ref)
    await message.answer(texts.WELCOME, reply_markup=inline([(texts.BTN_REGISTER, "reg:start")]))


@router.callback_query(F.data == "reg:start")
async def reg_start(cb: CallbackQuery):
    await cb.message.answer(
        texts.consent_text(),
        reply_markup=inline([(texts.BTN_AGREE, "reg:agree"), (texts.BTN_DISAGREE, "reg:disagree")]),
        disable_web_page_preview=True,
    )
    await cb.answer()


@router.callback_query(F.data == "reg:disagree")
async def reg_disagree(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.message.answer(texts.CONSENT_DECLINED)
    await cb.answer()


@router.callback_query(F.data == "reg:agree")
async def reg_agree(cb: CallbackQuery, state: FSMContext):
    await cb.message.edit_reply_markup(reply_markup=None)
    await state.update_data(consent=True)
    await state.set_state(Reg.name)
    await cb.message.answer(texts.ASK_NAME)
    await cb.answer()


NAME_RE = re.compile(r"^[A-Za-zА-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі\- ]{2,60}$")


@router.message(Reg.name, F.text)
async def reg_name(message: Message, state: FSMContext):
    text = " ".join(message.text.split())
    if not NAME_RE.match(text):
        await message.answer(texts.BAD_NAME)
        return
    parts = text.split(" ", 1)
    first = parts[0].capitalize()
    last = " ".join(w.capitalize() for w in parts[1].split()) if len(parts) > 1 else ""
    await state.update_data(first=first, last=last)
    await state.set_state(Reg.phone)
    kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=texts.BTN_SHARE_PHONE, request_contact=True)]],
        resize_keyboard=True, one_time_keyboard=True,
    )
    await message.answer(texts.ASK_PHONE, reply_markup=kb)


@router.message(Reg.phone, F.contact)
async def reg_phone(message: Message, state: FSMContext):
    if message.contact.user_id != message.from_user.id:
        await message.answer(texts.BAD_PHONE)
        return
    try:
        phone = L.normalize_phone(message.contact.phone_number)
    except L.LoyaltyError:
        await message.answer(texts.BAD_PHONE)
        return
    await state.update_data(phone=phone)
    await state.set_state(Reg.birthday)
    await message.answer(texts.ASK_BIRTHDAY, reply_markup=ReplyKeyboardRemove())


@router.message(Reg.phone)
async def reg_phone_text(message: Message):
    await message.answer(texts.BAD_PHONE)


def parse_birthday(text: str) -> date | None:
    m = re.fullmatch(r"\s*(\d{1,2})[./\-\s](\d{1,2})[./\-\s](\d{4})\s*", text or "")
    if not m:
        return None
    try:
        d = date(int(m[3]), int(m[2]), int(m[1]))
    except ValueError:
        return None
    age = (today() - d).days / 365.25
    return d if 0 <= age <= 110 else None


@router.message(Reg.birthday, F.text)
async def reg_birthday(message: Message, state: FSMContext):
    d = parse_birthday(message.text)
    if not d:
        await message.answer(texts.BAD_BIRTHDAY)
        return
    await state.update_data(birthday=d.isoformat())
    data = await state.get_data()
    if data.get("ref"):
        await finish_registration(message, state, "Друг посоветовал")
        return
    await state.set_state(Reg.source)
    rows = [
        [(texts.SOURCES[j], f"src:{j}") for j in range(i, min(i + 2, len(texts.SOURCES)))]
        for i in range(0, len(texts.SOURCES), 2)
    ]
    await message.answer(texts.ASK_SOURCE, reply_markup=inline(*rows))


@router.callback_query(Reg.source, F.data.startswith("src:"))
async def reg_source(cb: CallbackQuery, state: FSMContext):
    idx = int(cb.data.split(":")[1])
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.answer()
    await finish_registration(cb.message, state, texts.SOURCES[idx], user_id=cb.from_user.id)


async def finish_registration(message: Message, state: FSMContext, source: str, user_id: int | None = None):
    data = await state.get_data()
    user_id = user_id or message.from_user.id
    async with SessionLocal() as s:
        try:
            p, notices = await L.register_patient(
                s,
                telegram_id=user_id,
                first_name=data["first"],
                last_name=data["last"],
                phone=data["phone"],
                birth_date=date.fromisoformat(data["birthday"]),
                source=source,
                consent_version=texts.CONSENT_VERSION,
                referral_code=data.get("ref"),
            )
            await s.commit()
        except L.LoyaltyError as e:
            await state.clear()
            await message.answer(str(e), reply_markup=ReplyKeyboardRemove())
            return
    await state.clear()
    await message.answer(texts.registered(p.first_name, p.referral_code), reply_markup=main_menu())
    await send_notices(notices)


# ---------------------------------------------------------------- меню


async def require_patient(message: Message) -> Patient | None:
    async with SessionLocal() as s:
        p = await get_patient(s, message.chat.id)
    if not p:
        await message.answer(texts.NOT_REGISTERED, reply_markup=ReplyKeyboardRemove())
    return p


@router.message(Command("menu"))
async def menu_cmd(message: Message, state: FSMContext):
    await state.clear()
    if await require_patient(message):
        await message.answer(texts.UNKNOWN, reply_markup=main_menu())


@router.message(F.text == texts.BTN_BALANCE)
async def show_balance(message: Message):
    async with SessionLocal() as s:
        p = await get_patient(s, message.from_user.id)
        if not p:
            return await message.answer(texts.NOT_REGISTERED)
        cfg = await L.get_settings(s)
        text = texts.balance_screen(
            p, await L.balance(s, p.id), await L.points_to_next_level(s, p, cfg),
            await L.nearest_expiry(s, p.id),
        )
    await message.answer(text)


async def _send_qr(chat_id: int, bot: Bot, edit: CallbackQuery | None = None):
    async with SessionLocal() as s:
        p = await get_patient(s, chat_id)
        if not p:
            return await bot.send_message(chat_id, texts.NOT_REGISTERED)
        qr = await L.issue_qr(s, p)
        bal = await L.balance(s, p.id)
        next_level = await L.points_to_next_level(s, p, await L.get_settings(s))
        await s.commit()
    await bot.send_chat_action(chat_id, "upload_photo")
    png = await asyncio.to_thread(
        render_card, name=p.full_name, level=p.level, balance=bal, token=qr.token,
        short_code=qr.short_code, next_level=next_level,
    )
    await bot.send_photo(
        chat_id,
        BufferedInputFile(png, filename="adilov-bonus-card.png"),
        caption=texts.qr_caption(qr.short_code),
        reply_markup=inline([(texts.BTN_REFRESH_QR, "qr:refresh")]),
    )


@router.message(F.text == texts.BTN_QR)
async def show_qr(message: Message, bot: Bot):
    await _send_qr(message.chat.id, bot)


@router.callback_query(F.data == "qr:refresh")
async def refresh_qr(cb: CallbackQuery, bot: Bot):
    await cb.answer()
    try:
        await cb.message.delete()
    except Exception:  # noqa: BLE001
        pass
    await _send_qr(cb.message.chat.id, bot)


async def _history_text(telegram_id: int, offset: int) -> tuple[str, bool]:
    async with SessionLocal() as s:
        p = await get_patient(s, telegram_id)
        if not p:
            return texts.NOT_REGISTERED, False
        rows = (
            await s.scalars(
                select(Transaction)
                .where(Transaction.patient_id == p.id)
                .order_by(Transaction.created_at.desc(), Transaction.id.desc())
                .offset(offset).limit(PAGE + 1)
            )
        ).all()
    if not rows and offset == 0:
        return texts.HISTORY_EMPTY, False
    more = len(rows) > PAGE
    return "\n".join(texts.history_line(t) for t in rows[:PAGE]), more


@router.message(F.text == texts.BTN_HISTORY)
async def show_history(message: Message):
    text, more = await _history_text(message.from_user.id, 0)
    await message.answer(text, reply_markup=inline([(texts.BTN_MORE, f"hist:{PAGE}")]) if more else None)


@router.callback_query(F.data.startswith("hist:"))
async def more_history(cb: CallbackQuery):
    offset = int(cb.data.split(":")[1])
    text, more = await _history_text(cb.from_user.id, offset)
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.message.answer(
        text, reply_markup=inline([(texts.BTN_MORE, f"hist:{offset + PAGE}")]) if more else None
    )
    await cb.answer()


@router.message(F.text == texts.BTN_INVITE)
async def show_invite(message: Message, bot: Bot):
    async with SessionLocal() as s:
        p = await get_patient(s, message.from_user.id)
        if not p:
            return await message.answer(texts.NOT_REGISTERED)
        cfg = await L.get_settings(s)
        invited = (
            await s.scalars(
                select(Referral)
                .options(selectinload(Referral.invited))
                .where(Referral.inviter_id == p.id)
                .order_by(Referral.created_at)
            )
        ).all()
        has_ref = await s.scalar(select(Referral.id).where(Referral.invited_id == p.id))
        can_enter = not has_ref and not p.is_existing and not p.last_visit_at
    link = f"https://t.me/{await bot_username(bot)}?start={p.referral_code}"
    share = f"https://t.me/share/url?url={quote(link)}&text={quote(texts.share_text(p.referral_code, link))}"
    rows = [[(texts.BTN_SHARE, "url:" + share)]]
    if can_enter:
        rows.append([(texts.BTN_ENTER_CODE, "ref:enter")])
    await message.answer(
        texts.invite_screen(p.referral_code, link, cfg, invited),
        reply_markup=inline(*rows), disable_web_page_preview=True,
    )


@router.callback_query(F.data == "ref:enter")
async def ref_enter(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Flow.ref_code)
    await cb.message.answer(texts.ASK_REF_CODE)
    await cb.answer()


@router.message(Flow.ref_code, F.text)
async def ref_code(message: Message, state: FSMContext):
    await state.clear()
    async with SessionLocal() as s:
        p = await get_patient(s, message.from_user.id)
        if not p:
            return await message.answer(texts.NOT_REGISTERED)
        try:
            notices = await L.apply_referral_code(s, p, message.text)
            await s.commit()
        except L.LoyaltyError as e:
            return await message.answer(str(e), reply_markup=main_menu())
    await message.answer(texts.REF_CODE_OK, reply_markup=main_menu())
    await send_notices(notices)


# ---- запись на приём


@router.message(F.text == texts.BTN_BOOK)
@router.callback_query(F.data == "menu:book")
async def book_start(event: Message | CallbackQuery):
    message = event.message if isinstance(event, CallbackQuery) else event
    if isinstance(event, CallbackQuery):
        await event.answer()
    async with SessionLocal() as s:
        if not await get_patient(s, event.from_user.id):
            return await message.answer(texts.NOT_REGISTERED)
        services = (
            await s.scalars(select(Service).where(Service.active.is_(True)).order_by(Service.sort, Service.id))
        ).all()
    rows = [[(svc.name, f"book:{svc.id}")] for svc in services]
    rows.append([(texts.BOOK_OTHER, "book:0")])
    await message.answer(texts.BOOK_ASK_SERVICE, reply_markup=inline(*rows))


@router.callback_query(F.data.startswith("book:"))
async def book_service(cb: CallbackQuery, state: FSMContext):
    sid = int(cb.data.split(":")[1])
    name = texts.BOOK_OTHER
    if sid:
        async with SessionLocal() as s:
            svc = await s.get(Service, sid)
            name = svc.name if svc else name
    await state.set_state(Flow.book_time)
    await state.update_data(book_service=name)
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.message.answer(f"Услуга: <b>{name}</b>\n\n{texts.BOOK_ASK_TIME}")
    await cb.answer()


@router.message(Flow.book_time, F.text)
async def book_time(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    async with SessionLocal() as s:
        p = await get_patient(s, message.from_user.id)
        if not p:
            return await message.answer(texts.NOT_REGISTERED)
        req = AppointmentRequest(
            patient_id=p.id, service=data.get("book_service", ""), preferred_time=message.text[:120]
        )
        s.add(req)
        await s.commit()
        level = p.level
    await message.answer(texts.BOOK_DONE, reply_markup=main_menu())
    if settings.admin_chat_id:
        prio = " ⭐ приоритет (Gold)" if level == "gold" else ""
        await bot.send_message(
            settings.admin_chat_id,
            f"📅 <b>Заявка на запись</b>{prio}\n{p.full_name}, {p.phone}\n"
            f"Услуга: {req.service}\nКогда удобно: {req.preferred_time}",
        )


# ---- акции, день рождения, контакты


@router.message(F.text == texts.BTN_PROMO)
async def show_promos(message: Message):
    async with SessionLocal() as s:
        promos = (
            await s.scalars(
                select(Promotion).where(Promotion.active.is_(True)).order_by(Promotion.created_at.desc())
            )
        ).all()
    promos = [pr for pr in promos if not pr.valid_until or pr.valid_until >= today()]
    if not promos:
        return await message.answer(texts.PROMO_EMPTY)
    for pr in promos[:10]:
        until = f"\n<i>До {fmt_date(pr.valid_until)}</i>" if pr.valid_until else ""
        await message.answer(f"🔥 <b>{pr.title}</b>\n{pr.text}{until}")


@router.message(F.text == texts.BTN_BIRTHDAY)
async def show_birthday(message: Message):
    async with SessionLocal() as s:
        p = await get_patient(s, message.from_user.id)
        if not p:
            return await message.answer(texts.NOT_REGISTERED)
        cfg = await L.get_settings(s)
    await message.answer(texts.birthday_screen(p, cfg))


@router.message(F.text == texts.BTN_CONTACT)
async def show_contact(message: Message):
    rows = [[(texts.BTN_WRITE, "ask:start")]] if settings.admin_chat_id else []
    await message.answer(
        texts.contact_screen(), reply_markup=inline(*rows) if rows else None,
        disable_web_page_preview=True,
    )


@router.callback_query(F.data == "ask:start")
async def ask_start(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Flow.question)
    await cb.message.answer(texts.ASK_QUESTION)
    await cb.answer()


@router.message(Flow.question, F.text)
async def ask_send(message: Message, state: FSMContext, bot: Bot):
    await state.clear()
    async with SessionLocal() as s:
        p = await get_patient(s, message.from_user.id)
        if not p:
            return await message.answer(texts.NOT_REGISTERED)
        sent = await bot.send_message(
            settings.admin_chat_id,
            f"💬 <b>Вопрос от пациента</b>\n{p.full_name}, {p.phone}\n\n{message.html_text}\n\n"
            "<i>Ответьте на это сообщение (Reply) — ответ уйдёт пациенту.</i>",
        )
        s.add(SupportMessage(admin_message_id=sent.message_id, patient_id=p.id))
        await s.commit()
    await message.answer(texts.QUESTION_SENT, reply_markup=main_menu())


@router.message(F.chat.id == settings.admin_chat_id, F.reply_to_message, F.text)
async def admin_reply(message: Message, bot: Bot):
    """Администратор отвечает (Reply) на вопрос пациента в рабочем чате."""
    async with SessionLocal() as s:
        link = await s.scalar(
            select(SupportMessage).where(
                SupportMessage.admin_message_id == message.reply_to_message.message_id
            )
        )
        if not link:
            return
        p = await s.get(Patient, link.patient_id)
        if p and p.telegram_id:
            sent = await bot.send_message(p.telegram_id, texts.ADMIN_REPLY_PREFIX + message.html_text)
            await message.reply("✅ Отправлено пациенту" if sent else "Не отправлено")


# ---- подтверждение списания


@router.callback_query(F.data.startswith("spend:"))
async def spend_answer(cb: CallbackQuery):
    _, action, rid = cb.data.split(":")
    async with SessionLocal() as s:
        try:
            req, notices = await L.resolve_spend_request(s, int(rid), cb.from_user.id, action == "ok")
            await s.commit()
        except L.LoyaltyError as e:
            await s.commit()  # сохраняем статус «истёк»/«ошибка»
            await cb.message.edit_reply_markup(reply_markup=None)
            await cb.answer(str(e), show_alert=True)
            return
    await cb.message.edit_reply_markup(reply_markup=None)
    if action != "ok":
        await cb.message.answer(texts.SPEND_DECLINED)
    await send_notices(notices)
    await cb.answer()


# ---- настройки пациента


@router.message(Command("settings"))
async def patient_settings(message: Message):
    async with SessionLocal() as s:
        p = await get_patient(s, message.from_user.id)
    if not p:
        return await message.answer(texts.NOT_REGISTERED)
    sub = (texts.BTN_SUBSCRIBE, "set:sub") if p.marketing_opt_out else (texts.BTN_UNSUBSCRIBE, "set:unsub")
    await message.answer(texts.SETTINGS_TEXT, reply_markup=inline([sub], [(texts.BTN_REVOKE, "set:revoke")]))


@router.callback_query(F.data.in_({"set:sub", "set:unsub"}))
async def toggle_sub(cb: CallbackQuery):
    async with SessionLocal() as s:
        p = await get_patient(s, cb.from_user.id)
        if p:
            p.marketing_opt_out = cb.data == "set:unsub"
            await s.commit()
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.answer("Сохранено", show_alert=False)


@router.callback_query(F.data == "set:revoke")
async def revoke_ask(cb: CallbackQuery):
    await cb.message.answer(
        texts.REVOKE_CONFIRM,
        reply_markup=inline([("Да, удалить", "set:revoke_yes"), ("Отмена", "set:revoke_no")]),
    )
    await cb.answer()


@router.callback_query(F.data.in_({"set:revoke_yes", "set:revoke_no"}))
async def revoke_do(cb: CallbackQuery):
    await cb.message.edit_reply_markup(reply_markup=None)
    if cb.data == "set:revoke_yes":
        async with SessionLocal() as s:
            p = await get_patient(s, cb.from_user.id)
            if p:
                await L.revoke_consent(s, p)
                await s.commit()
        await cb.message.answer(texts.REVOKED, reply_markup=ReplyKeyboardRemove())
    await cb.answer()


@router.message(F.chat.type == "private")
async def fallback(message: Message):
    async with SessionLocal() as s:
        p = await get_patient(s, message.from_user.id)
    if p:
        await message.answer(texts.UNKNOWN, reply_markup=main_menu())
    else:
        await message.answer(texts.NOT_REGISTERED)

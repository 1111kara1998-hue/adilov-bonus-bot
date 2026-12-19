"""Сквозной тест бота без Telegram: запросы бота перехватываются фейковой сессией."""
from datetime import date, datetime
from itertools import count

import pytest
import pytest_asyncio
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.methods import GetMe, SendMessage, SendPhoto
from aiogram.types import CallbackQuery, Chat, Contact, Message, Update, User
from sqlalchemy import select

from app import texts
from app.bot.handlers import router
from app.config import settings
from app.db import SessionLocal, init_db
from app.models import AppointmentRequest, Patient, Referral, SupportMessage
from app.notify import send_notices, set_bot
from app.services import loyalty as L

pytestmark = pytest.mark.asyncio
ids = count(1000)
BOT_USER = User(id=1, is_bot=True, first_name="Bot", username="adilov_test_bot")


class FakeSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.sent: list = []

    async def make_request(self, bot, method, timeout=None):
        self.sent.append(method)
        if isinstance(method, GetMe):
            return BOT_USER
        if isinstance(method, (SendMessage, SendPhoto)):
            chat_type = "private" if method.chat_id > 0 else "supergroup"
            return Message(
                message_id=next(ids), date=datetime.now(),
                chat=Chat(id=method.chat_id, type=chat_type), from_user=BOT_USER,
                text=getattr(method, "text", None) or getattr(method, "caption", None),
            )
        return True

    async def close(self):
        pass

    async def stream_content(self, *a, **k):  # pragma: no cover
        yield b""

    def texts_to(self, chat_id):
        out = []
        for m in self.sent:
            if isinstance(m, SendMessage) and m.chat_id == chat_id:
                out.append(m.text)
            if isinstance(m, SendPhoto) and m.chat_id == chat_id:
                out.append(m.caption)
        return out


@pytest_asyncio.fixture
async def env():
    await init_db()
    fake = FakeSession()
    bot = Bot("42:TEST", session=fake, default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher()
    dp.include_router(router)
    set_bot(bot)
    yield bot, dp, fake
    set_bot(None)
    dp.sub_routers.remove(router)
    router._parent_router = None


def user(uid):
    return User(id=uid, is_bot=False, first_name="T")


async def say(bot, dp, uid, text=None, contact=None, chat_id=None, reply_to=None):
    chat = Chat(id=chat_id or uid, type="private" if not chat_id else "supergroup")
    msg = Message(
        message_id=next(ids), date=datetime.now(), chat=chat, from_user=user(uid), text=text,
        contact=contact, reply_to_message=reply_to,
    )
    await dp.feed_update(bot, Update(update_id=next(ids), message=msg))


async def press(bot, dp, uid, data):
    msg = Message(message_id=next(ids), date=datetime.now(), chat=Chat(id=uid, type="private"),
                  from_user=BOT_USER, text="x")
    cb = CallbackQuery(id=str(next(ids)), from_user=user(uid), chat_instance="c", data=data, message=msg)
    await dp.feed_update(bot, Update(update_id=next(ids), callback_query=cb))


async def test_full_patient_journey(env):
    bot, dp, fake = env
    async with SessionLocal() as s:
        inviter, _ = await L.register_patient(
            s, telegram_id=9001, first_name="Алмас", last_name="Ахметов", phone="+77010001111",
            birth_date=date(1990, 1, 1), source="Instagram", consent_version="t",
        )
        await s.commit()

    uid = 9002
    await say(bot, dp, uid, f"/start {inviter.referral_code}")
    assert texts.WELCOME in fake.texts_to(uid)[-1]
    await press(bot, dp, uid, "reg:start")
    await press(bot, dp, uid, "reg:agree")
    assert fake.texts_to(uid)[-1] == texts.ASK_NAME
    await say(bot, dp, uid, "123")
    assert fake.texts_to(uid)[-1] == texts.BAD_NAME
    await say(bot, dp, uid, "дана  сейтова")
    # чужой контакт не принимаем
    await say(bot, dp, uid, contact=Contact(phone_number="+77015550000", first_name="X", user_id=1234))
    assert fake.texts_to(uid)[-1] == texts.BAD_PHONE
    await say(bot, dp, uid, contact=Contact(phone_number="77015550000", first_name="Д", user_id=uid))
    await say(bot, dp, uid, "31.02.1995")
    assert fake.texts_to(uid)[-1] == texts.BAD_BIRTHDAY
    await say(bot, dp, uid, "01.02.1995")
    assert "Готово, Дана!" in fake.texts_to(uid)[-1]
    assert "зарегистрировался друг" in fake.texts_to(9001)[-1]

    async with SessionLocal() as s:
        p = await L.find_by_telegram(s, uid)
        assert (p.first_name, p.last_name, p.phone) == ("Дана", "Сейтова", "+77015550000")
        assert p.source == "Друг посоветовал"
        assert await s.scalar(select(Referral).where(Referral.invited_id == p.id))
        await L.add_lot(s, p, "manual", 5000, 365)
        await s.commit()

    await say(bot, dp, uid, texts.BTN_BALANCE)
    assert "Баланс: <b>5 000</b>" in fake.texts_to(uid)[-1]
    await say(bot, dp, uid, texts.BTN_QR)
    assert isinstance(fake.sent[-1], SendPhoto) and "Код действует 10 минут" in fake.sent[-1].caption
    await say(bot, dp, uid, texts.BTN_HISTORY)
    assert "+5 000" in fake.texts_to(uid)[-1]
    await say(bot, dp, uid, texts.BTN_INVITE)
    assert f"https://t.me/adilov_test_bot?start={p.referral_code}" in fake.texts_to(uid)[-1]
    await say(bot, dp, uid, texts.BTN_PROMO)
    await say(bot, dp, uid, texts.BTN_BIRTHDAY)
    assert "01.02.1995" in fake.texts_to(uid)[-1]

    # запись на приём → заявка в чат администраторов
    await say(bot, dp, uid, texts.BTN_BOOK)
    await press(bot, dp, uid, "book:2")
    await say(bot, dp, uid, "завтра после 15:00")
    assert fake.texts_to(uid)[-1] == texts.BOOK_DONE
    assert "Заявка на запись" in fake.texts_to(settings.admin_chat_id)[-1]
    async with SessionLocal() as s:
        assert await s.scalar(select(AppointmentRequest).where(AppointmentRequest.patient_id == p.id))

    # вопрос администратору и ответ через Reply в рабочем чате
    await say(bot, dp, uid, texts.BTN_CONTACT)
    await press(bot, dp, uid, "ask:start")
    await say(bot, dp, uid, "Можно ли прийти с ребёнком?")
    assert "Можно ли прийти с ребёнком?" in fake.texts_to(settings.admin_chat_id)[-1]
    async with SessionLocal() as s:
        link = await s.scalar(select(SupportMessage).order_by(SupportMessage.id.desc()))
    original = Message(message_id=link.admin_message_id, date=datetime.now(),
                       chat=Chat(id=settings.admin_chat_id, type="supergroup"), from_user=BOT_USER, text="q")
    await say(bot, dp, 7, "Да, конечно!", chat_id=settings.admin_chat_id, reply_to=original)
    assert fake.texts_to(uid)[-1] == texts.ADMIN_REPLY_PREFIX + "Да, конечно!"

    # подтверждение списания
    async with SessionLocal() as s:
        p = await L.find_by_telegram(s, uid)
        req, notices = await L.create_spend_request(s, p, 1000, 10000, None)
        await s.commit()
    await send_notices(notices)
    assert "Списать <b>1 000</b>" in fake.texts_to(uid)[-1]
    await press(bot, dp, 9999, f"spend:ok:{req.id}")  # чужой пользователь — отказ
    async with SessionLocal() as s:
        assert await L.balance(s, p.id) == 5000
    await press(bot, dp, uid, f"spend:ok:{req.id}")
    assert "Списано 1 000" in fake.texts_to(uid)[-1]
    async with SessionLocal() as s:
        assert await L.balance(s, p.id) == 4000


async def test_unregistered_and_existing_user(env):
    bot, dp, fake = env
    await say(bot, dp, 9100, texts.BTN_BALANCE)
    assert fake.texts_to(9100)[-1] == texts.NOT_REGISTERED
    async with SessionLocal() as s:
        await L.register_patient(
            s, telegram_id=9101, first_name="Ерлан", last_name="Б", phone="+77010002222",
            birth_date=None, source="Google", consent_version="t",
        )
        await s.commit()
    await say(bot, dp, 9101, "/start")
    assert "С возвращением, Ерлан" in fake.texts_to(9101)[-1]
    # чужой номер, уже привязанный к другому telegram
    await say(bot, dp, 9102, "/start")
    await press(bot, dp, 9102, "reg:agree")
    await say(bot, dp, 9102, "Ерлан Б")
    await say(bot, dp, 9102, contact=Contact(phone_number="+77010002222", first_name="Е", user_id=9102))
    await say(bot, dp, 9102, "05.05.1985")
    await press(bot, dp, 9102, "src:2")
    assert fake.texts_to(9102)[-1] == texts.PHONE_TAKEN

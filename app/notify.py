"""Отправка уведомлений пациентам через бота."""
import asyncio
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import update

from app.db import SessionLocal
from app.models import Patient
from app.services.loyalty import Notice

log = logging.getLogger(__name__)

_bot: Bot | None = None


def set_bot(bot: Bot | None) -> None:
    global _bot
    _bot = bot


def get_bot() -> Bot | None:
    return _bot


def _markup(buttons: list[tuple[str, str]]) -> InlineKeyboardMarkup | None:
    if not buttons:
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=d) for t, d in buttons]]
    )


async def send_notices(notices: list[Notice]) -> None:
    """Отправляет не быстрее ~25 сообщений в секунду (лимит Telegram)."""
    if _bot is None:
        for n in notices:
            log.info("[без бота] %s: %s", n.telegram_id, n.text)
        return
    for n in notices:
        for attempt in range(3):
            try:
                await _bot.send_message(n.telegram_id, n.text, reply_markup=_markup(n.buttons))
                break
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
            except TelegramForbiddenError:
                await _mark_blocked(n.telegram_id)
                break
            except Exception:  # noqa: BLE001 — уведомление не должно ронять операцию
                log.exception("Не удалось отправить сообщение %s", n.telegram_id)
                break
        await asyncio.sleep(0.04)


async def _mark_blocked(telegram_id: int) -> None:
    async with SessionLocal() as s:
        await s.execute(
            update(Patient).where(Patient.telegram_id == telegram_id).values(bot_blocked=True)
        )
        await s.commit()

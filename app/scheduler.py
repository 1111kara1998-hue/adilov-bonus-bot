"""Регулярные задачи: сгорание бонусов, напоминания, дни рождения.

Каждые 15 минут, но только с 10:00 до 21:00 по времени клиники — чтобы не
писать пациентам ночью. Все задачи идемпотентны: повторный запуск не
отправит сообщение второй раз.
"""
import asyncio
import logging

from app.db import SessionLocal
from app.notify import send_notices
from app.services import loyalty as L
from app.timeutil import now

log = logging.getLogger(__name__)
JOBS = [
    L.expire_bonuses,
    L.expiry_warnings,
    L.birthday_greetings,
    L.next_stage_reminders,
    L.inactive_reminders,
]


async def run_once() -> int:
    sent = 0
    for job in JOBS:
        try:
            async with SessionLocal() as s:
                notices = await job(s)
                await s.commit()
            await send_notices(notices)
            sent += len(notices)
        except Exception:  # noqa: BLE001
            log.exception("Ошибка задачи %s", job.__name__)
    return sent


async def scheduler_loop(interval: int = 900) -> None:
    while True:
        if 10 <= now().hour < 21:
            n = await run_once()
            if n:
                log.info("Планировщик: отправлено %s уведомлений", n)
        await asyncio.sleep(interval)

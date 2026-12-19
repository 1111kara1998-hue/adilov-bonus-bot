"""Служебные команды.

  python -m app.cli create-owner     — создать владельца (первый вход в панель)
  python -m app.cli run-jobs         — вручную запустить регулярные задачи
"""
import asyncio
import getpass
import sys

from sqlalchemy import select

from app.db import SessionLocal, init_db
from app.models import Staff
from app.web.auth import hash_password


async def create_owner() -> None:
    await init_db()
    name = input("Имя: ").strip() or "Владелец"
    login = input("Логин: ").strip().lower()
    password = getpass.getpass("Пароль (мин. 8 символов): ")
    if len(password) < 8 or not login:
        print("Логин обязателен, пароль — минимум 8 символов")
        sys.exit(1)
    async with SessionLocal() as s:
        if await s.scalar(select(Staff.id).where(Staff.login == login)):
            print("Такой логин уже есть")
            sys.exit(1)
        s.add(Staff(name=name, login=login, password_hash=hash_password(password), role="owner"))
        await s.commit()
    print(f"Готово. Войдите в панель под логином {login}")


async def run_jobs() -> None:
    from app.scheduler import run_once

    await init_db()
    print("Отправлено уведомлений:", await run_once())


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "create-owner":
        asyncio.run(create_owner())
    elif cmd == "run-jobs":
        asyncio.run(run_jobs())
    else:
        print(__doc__)
